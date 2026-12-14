/*
 * G1d gate (throwaway): does a 50 Hz timer_create(CLOCK_MONOTONIC, SIGEV_PULSE)
 * deliver its ticks into a MsgReceive loop on a name_attach() channel (the drive's
 * pattern) without late ticks while the system is idle?
 *
 * Runs under SLM at the drive's priority. The timer is armed with absolute due
 * times (first tick one period after arming, then every period). For a window of
 * WINDOW_TICKS periods after arming it counts its own ticks:
 *   cycles      ticks received;
 *   late_ticks  ticks handled more than half a period after they were due.
 * No I/O inside the tick. Prints one RESULT line, then idles until it is stopped:
 *
 *   START pid=<p> policy=FIFO prio=30 hz=50 window_ticks=500
 *   RESULT cycles=<n> late_ticks=<n> other=<n>
 */
#include <errno.h>
#include <sched.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>

#define GATE_TICK_NAME "samestop-gate-tick"
#define TICK_HZ 50
#define TICK_NS (1000000000LL / TICK_HZ)
#define WINDOW_TICKS 500 /* 10 s */
#define PULSE_CODE_TICK (_PULSE_CODE_MINAVAIL + 1)

static int64_t now_ns(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000000000LL + t.tv_nsec;
}

static struct timespec to_ts(int64_t ns)
{
    struct timespec t = { (time_t)(ns / 1000000000LL), (long)(ns % 1000000000LL) };
    return t;
}

int main(void)
{
    setvbuf(stdout, NULL, _IOLBF, 0);

    name_attach_t *att = name_attach(NULL, GATE_TICK_NAME, 0);
    if (att == NULL) {
        printf("ERROR name_attach: %s\n", strerror(errno));
        return 1;
    }
    int coid = ConnectAttach(0, 0, att->chid, _NTO_SIDE_CHANNEL, 0);
    if (coid == -1) {
        printf("ERROR ConnectAttach: %s\n", strerror(errno));
        return 1;
    }
    int policy = sched_getscheduler(0);
    struct sched_param sp;
    if (policy == -1 || sched_getparam(0, &sp) == -1) {
        printf("ERROR sched_getparam: %s\n", strerror(errno));
        return 1;
    }

    /* Pulse at our own priority, so receiving a tick never lowers the loop's priority. */
    struct sigevent ev;
    SIGEV_PULSE_INIT(&ev, coid, sp.sched_priority, PULSE_CODE_TICK, 0);
    timer_t timer;
    if (timer_create(CLOCK_MONOTONIC, &ev, &timer) == -1) {
        printf("ERROR timer_create: %s\n", strerror(errno));
        return 1;
    }

    printf("START pid=%d policy=%s prio=%d hz=%d window_ticks=%d\n", (int)getpid(),
           policy == SCHED_FIFO ? "FIFO" : policy == SCHED_RR ? "RR" : "OTHER", sp.sched_priority, TICK_HZ,
           WINDOW_TICKS);

    int64_t armed = now_ns();
    int64_t first_due = armed + TICK_NS;
    int64_t window_end = armed + (int64_t)WINDOW_TICKS * TICK_NS;
    struct itimerspec its = { .it_value = to_ts(first_due), .it_interval = to_ts(TICK_NS) };
    if (timer_settime(timer, TIMER_ABSTIME, &its, NULL) == -1) {
        printf("ERROR timer_settime: %s\n", strerror(errno));
        return 1;
    }

    long cycles = 0, late_ticks = 0, other = 0;
    for (;;) {
        struct _pulse pulse;
        rcvid_t rcvid = MsgReceive(att->chid, &pulse, sizeof pulse, NULL);
        if (rcvid == -1) {
            if (errno == EINTR) continue;
            printf("ERROR MsgReceive: %s\n", strerror(errno));
            return 1;
        }
        if (rcvid > 0) { /* nobody is expected to connect; refuse messages */
            MsgError(rcvid, ENOSYS);
            other++;
            continue;
        }
        if (pulse.code != PULSE_CODE_TICK) {
            if (pulse.code == _PULSE_CODE_DISCONNECT) ConnectDetach(pulse.scoid);
            other++;
            continue;
        }
        int64_t t = now_ns();
        int64_t due = first_due + (int64_t)cycles * TICK_NS;
        cycles++;
        if (t - due > TICK_NS / 2) late_ticks++;
        if (t >= window_end) break;
    }
    timer_delete(timer);
    printf("RESULT cycles=%ld late_ticks=%ld other=%ld\n", cycles, late_ticks, other);

    for (;;) pause();
}
