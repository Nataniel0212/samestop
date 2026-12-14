/*
 * samestop-stoplogic - the robot's stop logic, the function under test.
 *
 * Runs under SLM at FIFO 40 on CPU0 (runmask 0x1); it never sets its own
 * scheduling, it reports what it got. For every frame the replay writes into the
 * QPP Signal Service it reads the frame's inputs, applies the stop rule (v1 or v2,
 * rules.c), keeps the latch and the v2 window in the shm block /samestop-state
 * (which survives a kill), tells samestop-drive by native message passing
 * (SAFETY) and mirrors its decision into QPP for observers.
 *
 *   samestop-stoplogic [-d base_dir] [-m qpp_mount]     defaults: /tmp/samestop, /dev/signal
 *
 * Configuration: <base>/conf/rule (v1 | v2; missing -> v1) and <base>/conf/run_id
 * (missing -> none), written by the operator's reset.
 *
 * Frames: the replay writes Replay.SeqBegin=k first, then the changed signals,
 * Replay.Seq=k last. A frame is evaluated only when Replay.Seq has moved past the
 * value this process last saw (the value present when it opened its inputs - the
 * snapshot - is never evaluated), never for Seq 0, and only if Replay.SeqBegin
 * still equals Seq after the inputs were read; otherwise the next frame had
 * already started and the inputs may be mixed (INCONSISTENT, not evaluated).
 * Order per frame: read, rule, persist to shm, SAFETY to the drive, log, mirror.
 * The decision never waits on the drive: it is in the shm block before the send.
 * Frame protocol: ../common/ss_frame.c; drive connection: ../common/ss_drive_client.c.
 *
 * stdout (fixed format, parsed by the host runner):
 *   START run=<id> gen=<n> pid=<p> rule=<v1|v2> policy=<FIFO> prio=<40> runmask=<0x1> restored_latched=<0|1> stop_seq=<n> low_since=<n>
 *   STOP run=<id> gen=<n> seq=<n> t_rec_ms=<seq x FramePeriodMs> reason=<REASON> v=<volts>
 *   END run=<id> gen=<n>                                                    (on SIGTERM)
 * <base>/logs/stoplogic.diag (internal diagnostics, never published):
 *   GEN gen=<n> pid=<p> run=<id> rule=<r> fresh=<0|1> restored_last=<n>
 *                                                          (first line of every process; gen=0: no shm block;
 *                                                           restored_last: the block's last_seq it restores)
 *   NOEVAL from=<a> to=<b> gen=<n> cause=<c>               (frames a..b were not evaluated)
 *       start|restart  before this generation handled its first frame (gen 1 | gen > 1)
 *       gap            not handled, between two handled frames
 *       tail           after the last handled frame, reported at a poll timeout and at END
 *       reopen         passed while the inputs were reopened
 *       read|period    this frame's inputs could not be read / FramePeriodMs was 0
 *   INCONSISTENT seq=<k> begin=<b> gen=<n>                 (frame k was not evaluated)
 *   NODRIVE gen=<n> name=samestop-drive err=<text>         (first failed name_open only)
 *   DRIVELOST gen=<n> seq=<k> STOP not acknowledged by the drive   (the STOP's SAFETY got no reply)
 *   plus CONF, ERROR, STALE, TORN, WAIT, REOPEN, REWIND, DRIVELOST and MIRROR notes.
 * Every Seq after the last one the previous generation persisted is accounted
 * for: evaluated, or inside exactly one NOEVAL / INCONSISTENT line of the diag file.
 */
#include <errno.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "../common/ss_drive_client.h"
#include "../common/ss_frame.h"
#include "../common/ss_log.h"
#include "../common/ss_msg.h"
#include "../common/ss_qpp.h"
#include "../common/ss_state.h"
#include "../common/ss_util.h"
#include "rules.h"

/* The frame's inputs, in read order (Replay.Seq and Replay.SeqBegin are the reader's own). */
enum { IN_VOLT, IN_ESTOP, IN_FIELD, IN_PERIOD, IN_COUNT };
static const ss_input_t inputs[IN_COUNT] = {
    {"Robot/Battery/Voltage", SS_IN_FLOAT}, {"Robot/Safety/EStopPressed", SS_IN_BOOL},
    {"Robot/Safety/ProtectiveFieldViolated", SS_IN_BOOL}, {"Robot/Replay/FramePeriodMs", SS_IN_U16} };

typedef int (*rule_fn)(ss_rule_state_t *, const ss_frame_t *, uint32_t);

struct ctx {
    const char *base, *mnt;
    char run_id[32], rule[4];
    rule_fn rule_fn;
    FILE *diag;
    struct ss_state *st;
    uint32_t gen;
    ss_rule_state_t rs;
    ss_frame_reader_t fr; /* the replay's frames (ss_frame.h) */
    ss_drive_client_t dc; /* connection to samestop-drive (ss_drive_client.h) */
    uint32_t covered;   /* every frame up to here was evaluated or reported in the diag file */
    int seen_frame;     /* a frame has been handled since start */
    char conf_note[2][320]; /* CONF lines, written after GEN */
    int conf_notes;
};

static int rule_v1(ss_rule_state_t *s, const ss_frame_t *f, uint32_t period_ms)
{
    (void)period_ms;
    return rule_v1_first_sample(s, f);
}

static int rule_v2(ss_rule_state_t *s, const ss_frame_t *f, uint32_t period_ms)
{
    return rule_v2_sustained_2s(s, f, period_ms);
}

#define CONF_NOTE(c, ...) snprintf((c)->conf_note[(c)->conf_notes++], sizeof (c)->conf_note[0], __VA_ARGS__)

/* Reads conf/rule and conf/run_id; the CONF lines wait in conf_note until GEN is written. 0, or -1 if unusable. */
static int load_conf(struct ctx *c)
{
    char why[128];
    int bad = 0;
    int r = ss_conf_read(c->base, "rule", c->rule, sizeof c->rule, why, sizeof why);
    if (r == 0) {
        strcpy(c->rule, "v1");
        CONF_NOTE(c, "CONF %s/conf/rule missing, using v1", c->base);
    } else if (r == -1) {
        CONF_NOTE(c, "CONF ERROR %s/conf/rule: %s", c->base, why);
        bad = 1;
    } else if (strcmp(c->rule, "v1") != 0 && strcmp(c->rule, "v2") != 0) {
        CONF_NOTE(c, "CONF ERROR %s/conf/rule: '%s' is not v1 or v2", c->base, c->rule);
        bad = 1;
    }
    if (bad) strcpy(c->rule, "?");
    else c->rule_fn = strcmp(c->rule, "v1") == 0 ? rule_v1 : rule_v2;

    r = ss_conf_read(c->base, "run_id", c->run_id, sizeof c->run_id, why, sizeof why);
    if (r == 0) {
        strcpy(c->run_id, "none");
        CONF_NOTE(c, "CONF %s/conf/run_id missing, using none", c->base);
    } else if (r == -1) {
        CONF_NOTE(c, "CONF ERROR %s/conf/run_id: %s", c->base, why);
        strcpy(c->run_id, "?");
        bad = 1;
    }
    return bad ? -1 : 0;
}

/* Counts this process as the next generation in the shm block. */
static void count_generation(struct ctx *c)
{
    c->gen = c->st->generation + 1;
    atomic_thread_fence(memory_order_release);
    c->st->generation = c->gen;
}

/* Restores latch and window from the shm block; sets where this generation's frame accounting starts. */
static void restore(struct ctx *c, int created)
{
    struct ss_state *st = c->st;
    uint32_t latched = atomic_load_explicit(&st->latched, memory_order_acquire);
    c->rs.latched = latched;
    c->rs.stop_seq = latched ? st->stop_seq : 0;
    c->rs.reason = latched ? st->reason : SS_REASON_NONE;
    c->rs.low_since_seq = st->low_since_seq;
    c->rs.last_seq = st->last_seq;
    if (!latched && (st->stop_seq != 0 || st->reason != SS_REASON_NONE)) {
        /* killed between stop_seq and latched: that stop never latched */
        ss_diag(c->diag, "TORN stop_seq=%u reason=%u latched=0 (cleared)", st->stop_seq, st->reason);
        st->stop_seq = 0;
        st->reason = SS_REASON_NONE;
    }
    if (created) {
        snprintf(st->run_id, sizeof st->run_id, "%s", c->run_id);
        snprintf(st->rule, sizeof st->rule, "%s", c->rule);
    } else if (strncmp(st->run_id, c->run_id, sizeof st->run_id) != 0 ||
               strncmp(st->rule, c->rule, sizeof st->rule) != 0) {
        ss_diag(c->diag, "STALE block run=%.*s rule=%.*s conf run=%s rule=%s", (int)sizeof st->run_id, st->run_id,
                (int)sizeof st->rule, st->rule, c->run_id, c->rule);
    }
    c->covered = ss_account_start(&c->rs, created);
}

/* Writes this frame's decision into the shm block; last_seq goes last (see ss_state.h). */
static void persist(struct ss_state *st, const ss_rule_state_t *rs)
{
    st->low_since_seq = rs->low_since_seq;
    if (rs->latched && !atomic_load_explicit(&st->latched, memory_order_relaxed)) {
        st->stop_seq = rs->stop_seq;
        st->reason = rs->reason;
        atomic_store_explicit(&st->latched, 1, memory_order_release);
    }
    atomic_thread_fence(memory_order_release);
    st->last_seq = rs->last_seq;
}

/* Frames nobody evaluated before this generation handled its first frame belong to its (re)start. */
static const char *noeval_cause(const struct ctx *c, const char *otherwise)
{
    if (c->seen_frame) return otherwise;
    return c->gen == 1 ? "start" : "restart";
}

static void report_span(struct ctx *c, const ss_span_t *g, const char *cause)
{
    ss_diag(c->diag, "NOEVAL from=%u to=%u gen=%u cause=%s", g->from, g->to, c->gen, cause);
}

/* Frames up to `seen` will not be handled by this generation: report those not yet accounted for. */
static void report_tail(struct ctx *c, uint32_t seen, const char *why)
{
    ss_span_t g;
    if (ss_account_tail(&c->covered, seen, &g)) report_span(c, &g, noeval_cause(c, why));
}

/* Frame reader hook: a new frame, before its inputs are read. Seqs between the last handled one and it are a gap. */
static void hook_new_frame(void *ctx, uint32_t seq)
{
    struct ctx *c = ctx;
    ss_span_t g;
    if (ss_account_frame(&c->covered, seq, &g)) report_span(c, &g, noeval_cause(c, "gap"));
    c->seen_frame = 1;
}

/* Frame reader hook: frames up to `seen` will not be handled (cause "tail" or "reopen"). */
static void hook_tail(void *ctx, uint32_t seen, const char *cause)
{
    report_tail(ctx, seen, cause);
}

/* SAFETY with the current state; the drive's reply is the acknowledgement. 1 acknowledged, 0 not. */
static int send_safety(struct ctx *c)
{
    ss_safety_t m = { SS_MSG_SAFETY, c->rs.latched ? SS_SAFETY_STOP : SS_SAFETY_RUN, (uint16_t)c->rs.reason, 0,
                      c->rs.last_seq, c->gen };
    ss_reply_t reply;
    return ss_dc_send(&c->dc, "SAFETY", &m, sizeof m, &reply);
}

#define MIRROR(c, rel, ...)                                                                                            \
    do {                                                                                                               \
        if (ss_qpp_write_textf((c)->mnt, (rel), __VA_ARGS__) == -1)                                                    \
            ss_diag((c)->diag, "MIRROR gen=%u path=%s err=%s", (c)->gen, (rel), strerror(errno));                    \
    } while (0)

/* StopSeq is written before StopActive: observers read StopSeq, never infer it from Replay.Seq. */
static void mirror_stop(struct ctx *c)
{
    MIRROR(c, "Robot/Safety/StopSeq", "%u", c->rs.stop_seq);
    MIRROR(c, "Robot/Safety/StopReason", "%s", ss_reason_name(c->rs.reason));
    MIRROR(c, "Robot/Safety/StopActive", "%s", "true");
}

/* A frame the reader passed on (read and guarded, ss_frame.c): rule, persist, SAFETY, STOP line, mirrors. */
static void on_frame(struct ctx *c, const ss_fr_frame_t *in)
{
    uint32_t seq = in->seq;
    float volt = in->v[IN_VOLT].f;
    int estop = in->v[IN_ESTOP].b, field = in->v[IN_FIELD].b;
    uint16_t period = in->v[IN_PERIOD].u16;
    if (period == 0) {
        ss_diag(c->diag, "NOEVAL from=%u to=%u gen=%u cause=period", seq, seq, c->gen);
        send_safety(c);
        return;
    }

    ss_frame_t f = { seq, volt, estop, field };
    uint32_t low_before = c->rs.low_since_seq;
    int stop = c->rule_fn(&c->rs, &f, period);
    persist(c->st, &c->rs);
    int ack = send_safety(c);
    if (stop) {
        printf("STOP run=%s gen=%u seq=%u t_rec_ms=%llu reason=%s v=%.3f\n", c->run_id, c->gen, seq,
               (unsigned long long)seq * period, ss_reason_name(c->rs.reason), (double)volt);
        /* whether the drive replied is internal: a published line must not show that a send hit its bound (R31) */
        if (!ack) ss_diag(c->diag, "DRIVELOST gen=%u seq=%u STOP not acknowledged by the drive", c->gen, seq);
        mirror_stop(c);
    }
    if (c->rs.low_since_seq != low_before) MIRROR(c, "Robot/Safety/LowSinceSeq", "%u", c->rs.low_since_seq);
}

static void print_start(const struct ctx *c)
{
    int policy = -1, prio = -1;
    unsigned runmask = 0;
    char rm[16];
    if (ss_self_sched(&policy, &prio) == -1) policy = prio = -1;
    if (ss_self_runmask(&runmask) == -1) snprintf(rm, sizeof rm, "unknown");
    else snprintf(rm, sizeof rm, "0x%x", runmask);
    printf("START run=%s gen=%u pid=%d rule=%s policy=%s prio=%d runmask=%s restored_latched=%u stop_seq=%u "
           "low_since=%u\n",
           c->run_id, c->gen, (int)getpid(), c->rule, ss_policy_name(policy), prio, rm, c->rs.latched, c->rs.stop_seq,
           c->rs.low_since_seq);
}

int main(int argc, char **argv)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    struct ctx c;
    memset(&c, 0, sizeof c);
    c.base = SS_BASE_DIR;
    c.mnt = SS_QPP_MOUNT;

    int opt;
    while ((opt = getopt(argc, argv, "d:m:")) != -1) {
        switch (opt) {
        case 'd': c.base = optarg; break;
        case 'm': c.mnt = optarg; break;
        default: fprintf(stderr, "usage: %s [-d base_dir] [-m qpp_mount]\n", argv[0]); return 2;
        }
    }

    int sig_err = ss_term_install(0) == -1 ? errno : 0;

    c.diag = ss_diag_open(c.base, "stoplogic.diag");
    if (c.diag == NULL) {
        fprintf(stderr, "samestop-stoplogic: cannot open %s/logs/stoplogic.diag: %s\n", c.base, strerror(errno));
        return 1;
    }
    int conf_ok = load_conf(&c) == 0;

    /* GEN is the first diag line of every process: slicing the file by GEN attributes every line to its generation */
    int created = 0;
    c.st = ss_state_open(&created);
    if (c.st == NULL) {
        int err = errno;
        ss_diag(c.diag, "GEN gen=0 pid=%d run=%s rule=%s fresh=0 restored_last=0", (int)getpid(), c.run_id, c.rule);
        ss_diag(c.diag, "ERROR shm %s: %s", SS_STATE_SHM, strerror(err));
        fprintf(stderr, "samestop-stoplogic: shm %s: %s\n", SS_STATE_SHM, strerror(err));
        return 1;
    }
    count_generation(&c);
    /* restored_last: the last frame the previous generation persisted (0 fresh); kill-at's KILL actual= is read
       from the same field, so the verdict can tell how far past the kill sample the killed generation went */
    ss_diag(c.diag, "GEN gen=%u pid=%d run=%s rule=%s fresh=%d restored_last=%u", c.gen, (int)getpid(), c.run_id,
            c.rule, created, c.st->last_seq);
    for (int i = 0; i < c.conf_notes; i++) ss_diag(c.diag, "%s", c.conf_note[i]);
    if (sig_err != 0) {
        ss_diag(c.diag, "ERROR gen=%u sigaction: %s", c.gen, strerror(sig_err));
        fprintf(stderr, "samestop-stoplogic: sigaction: %s\n", strerror(sig_err));
        return 1;
    }
    if (!conf_ok) {
        fprintf(stderr, "samestop-stoplogic: unusable %s/conf (see %s/logs/stoplogic.diag)\n", c.base, c.base);
        return 2;
    }
    restore(&c, created);
    ss_fr_hooks_t hooks = { &c, hook_new_frame, hook_tail };
    ss_fr_init(&c.fr, c.mnt, inputs, IN_COUNT, c.diag, c.gen, &hooks);
    ss_dc_init(&c.dc, c.diag, c.gen);

    if (ss_fr_open(&c.fr) == 0) {
        ss_dc_connect(&c.dc);

        MIRROR(&c, "Robot/Services/StopLogic/Pid", "%d", (int)getpid());
        MIRROR(&c, "Robot/Services/StopLogic/Generation", "%u", c.gen);
        MIRROR(&c, "Robot/Services/StopLogic/Variant", "%s", c.rule);
        if (c.rs.latched) mirror_stop(&c);
        if (c.rs.low_since_seq != 0) MIRROR(&c, "Robot/Safety/LowSinceSeq", "%u", c.rs.low_since_seq);

        print_start(&c);
        send_safety(&c); /* the drive learns this connection from the first SAFETY */
    }

    ss_fr_frame_t f;
    for (;;) {
        int k = ss_fr_next(&c.fr, &f);
        if (k == SS_FR_TERM) break;
        if (k == SS_FR_FRAME) on_frame(&c, &f);
        else send_safety(&c); /* IDLE (no new frame) or SKIP (not evaluated): heartbeat to the drive */
    }

    ss_fr_finish(&c.fr);
    printf("END run=%s gen=%u\n", c.run_id, c.gen);
    ss_fr_close(&c.fr);
    return 0;
}
