/*
 * samestop-drive - the receiving end of the safety path and the robot's drive model.
 *
 * Runs under SLM at FIFO 30 on CPU0 (runmask 0x1); it takes its scheduling from
 * SLM and reports it. While it serves a SAFETY or CMD it runs at the sender's
 * priority (message-driven priority inheritance); as soon as the reply is sent it
 * returns to the priority it started with, so its own work never runs at a
 * sender's priority. It takes no arguments.
 *
 * The main thread attaches the name "samestop-drive" (/dev/name/local/samestop-drive),
 * arms the tick, starts the publish thread and runs one MsgReceive loop:
 *
 *   SS_MSG_SAFETY  from samestop-stoplogic: applied to the model, replied at once
 *   SS_MSG_CMD     from samestop-limiter:   applied to the model, replied at once
 *   _IO_CONNECT    replied EOK (kept as a safety net; the senders use name_open)
 *   tick pulse     a 50 Hz CLOCK_MONOTONIC timer with absolute due times, delivered
 *                  on a side channel at the drive's own priority: one model step
 *   _PULSE_CODE_DISCONNECT  a sender's connection is gone: logged and detached;
 *                  the stop logic's connection going away puts the drive in HOLD
 *   anything else  MsgError ENOSYS
 *
 * Every SAFETY and CMD gets an ss_reply_t {drive state, newest SAFETY seq} by
 * MsgReply before anything else is done (the senders bound each send), never an
 * error and never a deferred reply. The senders' connections are learned from
 * their messages, not from a connect message.
 *
 * Drive model (drive_model.h), precedence STOPPED > HOLD > IDLE > DRIVE:
 *   IDLE     no SAFETY or no CMD yet, or SS_IDLE_TICKS ticks without a CMD
 *   DRIVE    a fresh SAFETY RUN and a fresh CMD: the speed ramps toward the command
 *   STOPPED  a SAFETY STOP arrived, or a SAFETY whose state is neither RUN nor STOP;
 *            kept until the drive is restarted (operator reset)
 *   HOLD     the stop logic's connection went away, or SS_DEADMAN_TICKS ticks passed
 *            without a SAFETY; the next SAFETY decides (RUN leaves HOLD, STOP stops)
 * Outside DRIVE the speed ramps down to 0.
 *
 * The publish thread (SCHED_RR 9, CPU0, no thread name of its own, SIGTERM and
 * SIGINT blocked) reads {state, speed, distance} through a seqlock that only the
 * tick writes, and mirrors them as Robot/Model/{Distance,Speed,State}, each leaf
 * only when its text changes. Its first round runs as soon as it starts; once that
 * round has mirrored the model it publishes the drive's pid as
 * Robot/Services/Drive/Pid, so a published pid (what wait-ready checks) means the
 * Model leaves are current.
 *
 * stdout (SLM appends it to /tmp/samestop/logs/drive.log). No clock, tick or cycle
 * value on any line but END, no periodic lines, and no seq on a line that enters or
 * leaves HOLD:
 *   START pid=<p> name=/dev/name/local/samestop-drive policy=<FIFO> prio=<30> runmask=<0x1> inherit=<0x1>
 *   PUBLISH policy=<RR> prio=<9> runmask=<0x1> inherit=<0x1>       (publish thread, about itself, once)
 *   CLIENT role=stoplogic scoid=<s> pid=<p> gen=<n>                 (a new stop logic connection)
 *   CLIENT role=limiter scoid=<s> pid=<p>                           (a new limiter connection)
 *   STATE from=<S> to=<S> seq=<last SAFETY seq> cause=<safety_run|safety_stop|cmd|idle>  (neither side HOLD)
 *   STATE from=<S> to=HOLD cause=<disconnect|deadman>
 *   STATE from=HOLD to=<S> cause=<safety_run|safety_stop> gen=<n>
 *   DISCONNECT scoid=<s>
 *   END pid=<p> state=<S> last_seq=<n> cycles=<n> late_ticks=<n>    (on SIGTERM)
 * cycles counts the ticks handled, late_ticks those handled more than half a tick
 * after their due time. Errors go to stderr (drive.err).
 */
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/dispatch.h>
#include <sys/iomsg.h>
#include <sys/neutrino.h>

#include "../common/ss_log.h"
#include "../common/ss_msg.h"
#include "../common/ss_qpp.h"
#include "../common/ss_util.h"
#include "drive_model.h"

#define SS_PULSE_TICK (_PULSE_CODE_MINAVAIL + 1)
#define PUB_PERIOD_NS (50 * 1000000L) /* Model mirrors */
#define PUB_PRIO      9               /* SCHED_RR */
#define DRIVE_PID_REL "Robot/Services/Drive/Pid"

typedef union {
    uint16_t type;
    struct _pulse pulse;
    ss_safety_t safety;
    ss_cmd_t cmd;
} rx_t;

struct drive {
    ss_drive_t m;        /* the drive model; only the main thread touches it */
    int stop_scoid;      /* the stop logic's connection, -1 if none */
    int cmd_scoid;       /* the limiter's connection, -1 if none */
    uint32_t gen;        /* stop logic generation of the newest SAFETY */
    int base_prio;       /* the priority SLM started the drive with */
    int prio_err;        /* first pthread_setschedprio failure, 0 if none */
    int prio_err_logged;
    uint64_t first_due;  /* CLOCK_MONOTONIC due time of the first tick */
    unsigned long long cycles, late_ticks;
};

/* Written by the tick, read by the publish thread. Static, so it outlives main() while the process exits. */
static ss_drive_pub_t pub;

static int fail(const char *what, int err)
{
    fprintf(stderr, "samestop-drive: %s: %s\n", what, strerror(err));
    return 1;
}

static struct timespec ts_of(uint64_t ns)
{
    struct timespec t = { (time_t)(ns / 1000000000ull), (long)(ns % 1000000000ull) };
    return t;
}

/* "0x<runmask>" (rm, rmn bytes) and "0x<inherit mask>" (im, imn bytes) of the calling thread, or "unknown". */
static void masks_text(char *rm, size_t rmn, char *im, size_t imn)
{
    unsigned runmask = 0, inherit = 0;
    if (ss_self_masks(&runmask, &inherit) == -1) {
        snprintf(rm, rmn, "unknown");
        snprintf(im, imn, "unknown");
        return;
    }
    snprintf(rm, rmn, "0x%x", runmask);
    snprintf(im, imn, "0x%x", inherit);
}

/* Back to the drive's own priority after a reply or pulse (a receive runs at the sender's priority). */
static void own_priority(struct drive *d)
{
    int err = pthread_setschedprio(pthread_self(), d->base_prio);
    if (err != 0 && d->prio_err == 0) d->prio_err = err;
}

/* The first own_priority failure, reported after the work it came with (no I/O inside a tick). */
static void report_prio(struct drive *d)
{
    if (d->prio_err == 0 || d->prio_err_logged) return;
    d->prio_err_logged = 1;
    fprintf(stderr, "samestop-drive: pthread_setschedprio %d: %s\n", d->base_prio, strerror(d->prio_err));
}

static void state_line(int32_t from, int32_t to, const char *cause, uint32_t seq, uint32_t gen)
{
    char buf[128];
    if (drive_state_line(buf, sizeof buf, from, to, cause, seq, gen) > 0) printf("%s\n", buf);
}

static void on_safety(struct drive *d, rcvid_t rcvid, const struct _msg_info *info, const ss_safety_t *s)
{
    int32_t from = d->m.state;
    drive_on_safety(&d->m, s->state, s->seq);
    ss_reply_t reply = { d->m.state, d->m.last_seq };
    int rc = MsgReply(rcvid, EOK, &reply, sizeof reply); /* first: the sender bounds its send */
    int err = errno;
    own_priority(d);
    if (rc == -1) fprintf(stderr, "samestop-drive: MsgReply SAFETY: %s\n", strerror(err));

    if (info->scoid != d->stop_scoid) {
        d->stop_scoid = info->scoid;
        printf("CLIENT role=stoplogic scoid=%d pid=%d gen=%u\n", (int)info->scoid, (int)info->pid, s->gen);
    }
    d->gen = s->gen;
    state_line(from, d->m.state, s->state == SS_SAFETY_RUN ? "safety_run" : "safety_stop", d->m.last_seq, s->gen);
}

static void on_cmd(struct drive *d, rcvid_t rcvid, const struct _msg_info *info, const ss_cmd_t *c)
{
    int32_t from = d->m.state;
    drive_on_cmd(&d->m, c->target_mm_s);
    ss_reply_t reply = { d->m.state, d->m.last_seq };
    int rc = MsgReply(rcvid, EOK, &reply, sizeof reply); /* first: the sender bounds its send */
    int err = errno;
    own_priority(d);
    if (rc == -1) fprintf(stderr, "samestop-drive: MsgReply CMD: %s\n", strerror(err));

    if (info->scoid != d->cmd_scoid) {
        d->cmd_scoid = info->scoid;
        printf("CLIENT role=limiter scoid=%d pid=%d\n", (int)info->scoid, (int)info->pid);
    }
    state_line(from, d->m.state, "cmd", d->m.last_seq, d->gen);
}

/* One model step. No I/O until the step is computed and published. */
static void on_tick(struct drive *d)
{
    uint64_t now = ss_now_ns();
    uint64_t due = d->first_due + (uint64_t)d->cycles * (uint64_t)SS_TICK_NS;
    d->cycles++;
    if (now > due && now - due > (uint64_t)(SS_TICK_NS / 2)) d->late_ticks++;
    int32_t from = d->m.state;
    drive_step(&d->m);
    drive_pub_write(&pub, &d->m);

    state_line(from, d->m.state, d->m.state == SS_DRIVE_HOLD ? "deadman" : "idle", d->m.last_seq, d->gen);
}

static void on_disconnect(struct drive *d, int scoid)
{
    printf("DISCONNECT scoid=%d\n", scoid);
    if (scoid == d->stop_scoid) {
        int32_t from = d->m.state;
        d->stop_scoid = -1;
        drive_on_disconnect(&d->m);
        state_line(from, d->m.state, "disconnect", d->m.last_seq, d->gen);
    }
    if (scoid == d->cmd_scoid) d->cmd_scoid = -1;
    if (ConnectDetach(scoid) == -1)
        fprintf(stderr, "samestop-drive: ConnectDetach scoid=%d: %s\n", scoid, strerror(errno));
}

/*
 * The publish thread: mirrors the model to Robot/Model/{Distance,Speed,State}, first at once and then every
 * PUB_PERIOD_NS; after the first round that read the model it publishes the drive's pid. Runs until the process exits.
 */
static void *publish_main(void *arg)
{
    ss_drive_pub_t *p = arg;
    int policy = -1, prio = -1;
    if (ss_self_sched(&policy, &prio) == -1) policy = prio = -1;
    char rm[16], im[16];
    masks_text(rm, sizeof rm, im, sizeof im);
    printf("PUBLISH policy=%s prio=%d runmask=%s inherit=%s\n", ss_policy_name(policy), prio, rm, im);

    static const char *const rel[3] = { "Robot/Model/Distance", "Robot/Model/Speed", "Robot/Model/State" };
    char last[3][32];
    int written[3] = { 0, 0, 0 }, write_err_logged[3] = { 0, 0, 0 }, sleep_err_logged = 0, pid_published = 0;
    uint64_t next = ss_now_ns();
    for (;;) {
        ss_drive_snap_t s;
        if (drive_pub_read(p, &s) == 0) { /* torn every try: nothing this round */
            char text[3][32];
            snprintf(text[0], sizeof text[0], "%.3f", s.distance_m);
            snprintf(text[1], sizeof text[1], "%.3f", s.speed_m_s);
            snprintf(text[2], sizeof text[2], "%s", ss_drive_state_name(s.state));
            for (int i = 0; i < 3; i++) {
                if (written[i] && strcmp(text[i], last[i]) == 0) continue;
                if (ss_qpp_write_text(SS_QPP_MOUNT, rel[i], text[i]) == 0) {
                    memcpy(last[i], text[i], sizeof last[i]);
                    written[i] = 1;
                } else if (!write_err_logged[i]) {
                    write_err_logged[i] = 1;
                    fprintf(stderr, "samestop-drive: write %s: %s\n", rel[i], strerror(errno));
                }
            }
            if (!pid_published) { /* the Model leaves first: wait-ready takes the pid as "drive up, Model current" */
                pid_published = 1;
                if (ss_qpp_write_textf(SS_QPP_MOUNT, DRIVE_PID_REL, "%d", (int)getpid()) == -1)
                    fprintf(stderr, "samestop-drive: write %s: %s\n", DRIVE_PID_REL, strerror(errno));
            }
        }

        next += (uint64_t)PUB_PERIOD_NS;
        struct timespec ts = ts_of(next);
        int rc;
        while ((rc = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL)) == EINTR) {
        }
        if (rc != 0) { /* never spin: one relative period instead, and the schedule starts again from now */
            if (!sleep_err_logged) {
                sleep_err_logged = 1;
                fprintf(stderr, "samestop-drive: clock_nanosleep: %s\n", strerror(rc));
            }
            ss_sleep_ns(PUB_PERIOD_NS);
            next = ss_now_ns();
        }
    }
    return NULL; /* not reached */
}

/* Starts the publish thread at SCHED_RR PUB_PRIO with SIGTERM and SIGINT blocked (only main gets them). 0, or 1. */
static int start_publisher(void)
{
    sigset_t block, old;
    sigemptyset(&block);
    sigaddset(&block, SIGTERM);
    sigaddset(&block, SIGINT);
    int err = pthread_sigmask(SIG_BLOCK, &block, &old);
    if (err != 0) return fail("pthread_sigmask", err);

    const char *what = NULL;
    pthread_attr_t attr;
    struct sched_param sp = { .sched_priority = PUB_PRIO };
    pthread_t th;
    if ((err = pthread_attr_init(&attr)) != 0) {
        what = "pthread_attr_init";
    } else {
        if ((err = pthread_attr_setinheritsched(&attr, PTHREAD_EXPLICIT_SCHED)) != 0)
            what = "pthread_attr_setinheritsched";
        else if ((err = pthread_attr_setschedpolicy(&attr, SCHED_RR)) != 0)
            what = "pthread_attr_setschedpolicy";
        else if ((err = pthread_attr_setschedparam(&attr, &sp)) != 0)
            what = "pthread_attr_setschedparam";
        else if ((err = pthread_create(&th, &attr, publish_main, &pub)) != 0)
            what = "pthread_create";
        int e = pthread_attr_destroy(&attr);
        if (what == NULL && e != 0) {
            what = "pthread_attr_destroy";
            err = e;
        }
    }
    int e = pthread_sigmask(SIG_SETMASK, &old, NULL);
    if (what == NULL && e != 0) {
        what = "pthread_sigmask";
        err = e;
    }
    return what == NULL ? 0 : fail(what, err);
}

int main(int argc, char **argv)
{
    (void)argv;
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (argc != 1) {
        fprintf(stderr, "usage: samestop-drive\n");
        return 2;
    }
    if (ss_term_install(0) == -1) return fail("sigaction", errno);

    name_attach_t *att = name_attach(NULL, SS_DRIVE_NAME, 0);
    if (att == NULL) return fail("name_attach " SS_DRIVE_NAME, errno);

    struct drive d;
    memset(&d, 0, sizeof d);
    d.stop_scoid = d.cmd_scoid = -1;
    int policy = -1, sched_err = 0;
    if (ss_self_sched(&policy, &d.base_prio) == -1) {
        sched_err = errno;
        policy = d.base_prio = -1;
    }
    char rm[16], im[16];
    masks_text(rm, sizeof rm, im, sizeof im);
    printf("START pid=%d name=/dev/name/local/%s policy=%s prio=%d runmask=%s inherit=%s\n", (int)getpid(),
           SS_DRIVE_NAME, ss_policy_name(policy), d.base_prio, rm, im);
    if (d.base_prio == -1) return fail("pthread_getschedparam", sched_err);

    drive_init(&d.m);
    drive_pub_init(&pub);

    /* The tick: a pulse at the drive's own priority, so receiving it never changes the loop's priority. */
    int coid = ConnectAttach(0, 0, att->chid, _NTO_SIDE_CHANNEL, 0);
    if (coid == -1) return fail("ConnectAttach", errno);
    struct sigevent ev;
    SIGEV_PULSE_INIT(&ev, coid, d.base_prio, SS_PULSE_TICK, 0);
    timer_t timer;
    if (timer_create(CLOCK_MONOTONIC, &ev, &timer) == -1) return fail("timer_create", errno);
    d.first_due = ss_now_ns() + (uint64_t)SS_TICK_NS;
    struct itimerspec its = { .it_value = ts_of(d.first_due), .it_interval = ts_of((uint64_t)SS_TICK_NS) };
    if (timer_settime(timer, TIMER_ABSTIME, &its, NULL) == -1) return fail("timer_settime", errno);

    /* the publish thread exists only now, with the tick running: it publishes the pid after its first round */
    if (start_publisher() != 0) return 1;

    while (!ss_term_requested()) {
        rx_t msg;
        struct _msg_info info;
        rcvid_t rcvid = MsgReceive(att->chid, &msg, sizeof msg, &info);
        if (rcvid == -1) {
            if (errno == EINTR) continue;
            return fail("MsgReceive", errno);
        }
        if (rcvid == 0) {
            own_priority(&d);
            if (msg.pulse.code == SS_PULSE_TICK) on_tick(&d);
            else if (msg.pulse.code == _PULSE_CODE_DISCONNECT) on_disconnect(&d, (int)msg.pulse.scoid);
            report_prio(&d);
            continue; /* other pulse codes: nothing to do */
        }
        if (msg.type == SS_MSG_SAFETY && info.srcmsglen >= (ssize_t)sizeof msg.safety) {
            on_safety(&d, rcvid, &info, &msg.safety);
        } else if (msg.type == SS_MSG_CMD && info.srcmsglen >= (ssize_t)sizeof msg.cmd) {
            on_cmd(&d, rcvid, &info, &msg.cmd);
        } else if (msg.type == _IO_CONNECT) {
            int rc = MsgReply(rcvid, EOK, NULL, 0);
            int err = errno;
            own_priority(&d);
            if (rc == -1) fprintf(stderr, "samestop-drive: MsgReply _IO_CONNECT: %s\n", strerror(err));
        } else {
            int rc = MsgError(rcvid, ENOSYS); /* not a drive message */
            int err = errno;
            own_priority(&d);
            if (rc == -1) fprintf(stderr, "samestop-drive: MsgError: %s\n", strerror(err));
        }
        report_prio(&d);
    }

    printf("END pid=%d state=%s last_seq=%u cycles=%llu late_ticks=%llu\n", (int)getpid(),
           ss_drive_state_name(d.m.state), d.m.last_seq, d.cycles, d.late_ticks);
    if (timer_delete(timer) == -1) fprintf(stderr, "samestop-drive: timer_delete: %s\n", strerror(errno));
    if (name_detach(att, 0) == -1) fprintf(stderr, "samestop-drive: name_detach: %s\n", strerror(errno));
    return 0;
}
