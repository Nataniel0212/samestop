/*
 * samestop-limiter - turns each replayed frame into a speed command for samestop-drive.
 *
 * Runs under SLM at FIFO 35 on CPU0 (runmask 0x1) and reports what it got; it never
 * sets its own scheduling and starts no threads. For every frame the replay writes
 * into the QPP Signal Service it reads the frame's inputs (Robot/Drive/CmdSpeed,
 * Robot/Safety/FieldSet, Robot/Safety/WarningFieldViolated), takes the speed limit of
 * the field set (a violated warning field wins, limits.h), clamps the recorded speed
 * command to it, sends the result to samestop-drive as a CMD by native message
 * passing and mirrors limit and target into QPP for observers: Robot/Drive/SpeedLimit
 * and Robot/Drive/TargetSpeed, in m/s as "%.3f", each written only when its text
 * changes.
 *
 * It has no stop authority: it sends only CMD messages, writes no Robot/Safety signal
 * and keeps no stop of its own. A target of 0 is a command, not a stop; stopping
 * belongs to samestop-stoplogic alone. It sends nothing while no new frame arrives,
 * so the drive falls back to IDLE after the last frame.
 *
 *   samestop-limiter [-d base_dir] [-m qpp_mount]     defaults: /tmp/samestop, /dev/signal
 *
 * Frames are followed as the stop logic follows them (../common/ss_frame.c): a frame
 * is handled only when Replay.Seq has moved past the value this process last saw
 * (the value present when it opened its inputs is never handled), never for Seq 0,
 * and only if Replay.SeqBegin still equals Seq after the inputs were read. Drive
 * connection: ../common/ss_drive_client.c.
 *
 * stdout (<base>/logs/limiter.log as samestop.xml configures it; published with a run):
 *   START pid=<p> policy=<FIFO> prio=<35> runmask=<0x1> inherit=<0x1>    (before the inputs are opened)
 *   END pid=<p>                                                          (on SIGTERM)
 * Nothing else: no counts.
 * <base>/logs/limiter.diag (internal diagnostics, never published): the frame reader's
 * WAIT, REOPEN, REWIND, NOEVAL and INCONSISTENT notes, the drive connection's NODRIVE,
 * ERROR and DRIVELOST notes (all with gen=0), and
 *   MIRROR path=<rel> err=<text>      (a mirror write failed; once per path until one succeeds)
 */
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#include "../common/ss_drive_client.h"
#include "../common/ss_frame.h"
#include "../common/ss_log.h"
#include "../common/ss_msg.h"
#include "../common/ss_qpp.h"
#include "../common/ss_util.h"
#include "limits.h"

/* The frame's inputs, in read order (Replay.Seq and Replay.SeqBegin are the reader's own). */
static const ss_input_t in[] = {{"Robot/Drive/CmdSpeed", SS_IN_FLOAT}, {"Robot/Safety/FieldSet", SS_IN_U8}, {"Robot/Safety/WarningFieldViolated", SS_IN_BOOL}};
enum { IN_CMD, IN_FIELDSET, IN_WARNING };
#define N_IN ((int)(sizeof in / sizeof in[0]))

/* The frame reader calls nothing back: frames it does not deliver are not the limiter's to account for. */
static const ss_fr_hooks_t no_hooks = { NULL, NULL, NULL };

/* One QPP mirror: the last text written to it successfully. */
struct mirror_out {
    char last[24];
    int written;    /* last holds a text QPP accepted */
    int err_noted;  /* a MIRROR line was written since the last successful write */
};

struct lim {
    const char *mnt;
    FILE *diag;
    ss_drive_client_t dc;           /* connection to samestop-drive (ss_drive_client.h) */
    struct mirror_out limit, target;
};

static int usage(void)
{
    fprintf(stderr, "usage: samestop-limiter [-d base_dir] [-m qpp_mount]\n");
    return 2;
}

/* mm/s as m/s text to <mnt>/<rel>, only when it differs from the last text written there successfully. */
static void mirror(struct lim *c, const char *rel, struct mirror_out *m, int32_t mm_s)
{
    char text[sizeof m->last];
    snprintf(text, sizeof text, "%.3f", mm_s / 1000.0);
    if (m->written && strcmp(text, m->last) == 0) return;
    if (ss_qpp_write_text(c->mnt, rel, text) == 0) {
        memcpy(m->last, text, sizeof m->last);
        m->written = 1;
        m->err_noted = 0;
    } else if (!m->err_noted) { /* last stays as it was: the next frame tries again */
        int err = errno;
        ss_diag(c->diag, "MIRROR path=%s err=%s", rel, strerror(err));
        m->err_noted = 1;
    }
}

/* A frame the reader passed on (read and guarded, ss_frame.c): limit, target, CMD to the drive, mirrors. */
static void on_frame(struct lim *c, const ss_fr_frame_t *f)
{
    int32_t limit = limit_for(f->v[IN_FIELDSET].u8, f->v[IN_WARNING].b);
    int32_t target = target_for(f->v[IN_CMD].f, limit);
    ss_cmd_t m = { SS_MSG_CMD, 0, f->seq, target };
    ss_reply_t reply;
    (void)ss_dc_send(&c->dc, "CMD", &m, sizeof m, &reply); /* return and reply are not logged: no counts */
    mirror(c, "Robot/Drive/SpeedLimit", &c->limit, limit);
    mirror(c, "Robot/Drive/TargetSpeed", &c->target, target);
}

static void print_start(void)
{
    int policy = -1, prio = -1;
    unsigned runmask = 0, inherit = 0;
    char rm[16], im[16];
    if (ss_self_sched(&policy, &prio) == -1) policy = prio = -1;
    if (ss_self_masks(&runmask, &inherit) == -1) {
        snprintf(rm, sizeof rm, "unknown");
        snprintf(im, sizeof im, "unknown");
    } else {
        snprintf(rm, sizeof rm, "0x%x", runmask);
        snprintf(im, sizeof im, "0x%x", inherit);
    }
    printf("START pid=%d policy=%s prio=%d runmask=%s inherit=%s\n", (int)getpid(), ss_policy_name(policy), prio, rm,
           im);
}

int main(int argc, char **argv)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    const char *base = SS_BASE_DIR, *mnt = SS_QPP_MOUNT;
    int opt;
    while ((opt = getopt(argc, argv, "d:m:")) != -1) {
        switch (opt) {
        case 'd': base = optarg; break;
        case 'm': mnt = optarg; break;
        default: return usage();
        }
    }
    if (optind != argc) return usage();

    if (ss_term_install(0) == -1) {
        fprintf(stderr, "samestop-limiter: sigaction: %s\n", strerror(errno));
        return 1;
    }
    struct lim c;
    memset(&c, 0, sizeof c);
    c.mnt = mnt;
    c.diag = ss_diag_open(base, "limiter.diag");
    if (c.diag == NULL) {
        fprintf(stderr, "samestop-limiter: cannot open %s/logs/limiter.diag: %s\n", base, strerror(errno));
        return 1;
    }
    print_start();
    ss_dc_init(&c.dc, c.diag, 0);

    ss_frame_reader_t r;
    ss_fr_init(&r, mnt, in, N_IN, c.diag, 0, &no_hooks);
    int opened = ss_fr_open(&r) == 0;
    while (opened) {
        ss_fr_frame_t f;
        int k = ss_fr_next(&r, &f);
        if (k == SS_FR_TERM) break;
        if (k == SS_FR_FRAME) on_frame(&c, &f);
        /* IDLE (no new frame) and SKIP (not handled): nothing is sent, so the drive can reach IDLE */
    }
    if (opened) ss_fr_finish(&r);
    ss_fr_close(&r);
    printf("END pid=%d\n", (int)getpid());
    return 0;
}
