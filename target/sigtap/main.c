/*
 * samestop-sigtap - read-only observer of the SameStop signals for the live view.
 *
 *   on -C 1 -p 8r /tmp/samestop/bin/samestop-sigtap [-m qpp_mount] [rel...]    default mount: /dev/signal
 *
 * Started only as "on -C 1 -p 8r ..." (round robin, priority 8, CPU1), normally by
 * host/live/bridge.py over one ssh session. It checks that it got exactly that and
 * otherwise exits. Read-only: it opens value files O_RDONLY and never writes QPP.
 *
 * Without rel arguments it watches the built-in list below (the index of a path is
 * its number on the wire); rel arguments (up to 32, e.g. Robot/Replay/Seq) replace it.
 * Each path is opened as <mount>/<rel>?text once and read once at start. Then the
 * program waits in poll() on all of them and on stdin (timeout 1000 ms per round); a
 * value file reported readable is read once (no rewind), and its text is printed only
 * when it differs from the last text printed for that path. After a round that ends
 * by timeout it fstat()s every value file and stops if one fails.
 *
 * stdout (fully buffered; flushed after the start lines, once per poll round that
 * printed something, and before every exit):
 *   H <name0> <name1> ...      names = rel minus a leading "Robot/", '/' -> '.'
 *   S policy=RR prio=8 runmask=0x2
 *   V <idx> <text>             the first value of every path, then only changes
 *   E <word> <detail>          open | poll | read | stale | sched: the program exits 1
 * stdin is only watched for EOF (the ssh session ended): exit 0. Nothing else: no
 * clock reads, no timestamps, no counters, no ping lines.
 *
 * Exit status: 0 stdin closed, 1 an E line, 2 usage.
 */
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/stat.h>

#include "../common/ss_log.h"
#include "../common/ss_qpp.h"
#include "tap.h"

#define MAX_PATHS 32
#define NAME_MAX_LEN 128
#define POLL_ROUND_MS 1000

/* The wire table: index order is fixed (Pid before Generation, StopSeq before StopActive). */
static const char *const builtin[] = {
    "Robot/Replay/Seq",
    "Robot/Replay/FrameCount",
    "Robot/Replay/RecordingId",
    "Robot/Replay/Synthetic",
    "Robot/Battery/Voltage",
    "Robot/Safety/LowSinceSeq",
    "Robot/Safety/StopSeq",
    "Robot/Safety/StopReason",
    "Robot/Safety/StopActive",
    "Robot/Safety/FieldSet",
    "Robot/Safety/WarningFieldViolated",
    "Robot/Mission/Phase",
    "Robot/Drive/CmdSpeed",
    "Robot/Drive/SpeedLimit",
    "Robot/Drive/TargetSpeed",
    "Robot/Model/Distance",
    "Robot/Model/Speed",
    "Robot/Model/State",
    "Robot/Services/StopLogic/Pid",
    "Robot/Services/StopLogic/Generation",
    "Robot/Services/StopLogic/Variant",
    "Robot/Services/Drive/Pid",
};
#define N_BUILTIN ((int)(sizeof builtin / sizeof builtin[0]))

static int n_paths;
static const char *rels[MAX_PATHS];
static char names[MAX_PATHS][NAME_MAX_LEN];
static char paths[MAX_PATHS][SS_QPP_PATH_MAX + 8];
static int fds[MAX_PATHS];
static tap_slot_t slots[MAX_PATHS];

static int usage(void)
{
    fprintf(stderr, "usage: on -C 1 -p 8r samestop-sigtap [-m qpp_mount] [rel...]   (at most %d paths)\n", MAX_PATHS);
    return 2;
}

/* Prints an E line and ends the program with exit status 1. */
static void die(const char *fmt, ...) __attribute__((format(printf, 1, 2), noreturn));
static void die(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    fputs("E ", stdout);
    vprintf(fmt, ap);
    va_end(ap);
    fputc('\n', stdout);
    fflush(stdout);
    exit(1);
}

/* RR, priority 8, runmask 0x2, as "on -C 1 -p 8r" sets them; otherwise an E sched line. */
static void check_sched(void)
{
    int policy = -1, prio = -1;
    unsigned runmask = 0;
    if (ss_self_sched(&policy, &prio) == -1 || ss_self_runmask(&runmask) == -1) die("sched err=%s", strerror(errno));
    if (policy != SCHED_RR || prio != 8 || runmask != 0x2u)
        die("sched policy=%s prio=%d runmask=0x%x", ss_policy_name(policy), prio, runmask);
}

/* One read of path i; prints a V line when its text changed. 1 if a line was printed. */
static int take(int i)
{
    char buf[SS_TAP_TEXT_MAX];
    ssize_t r = read(fds[i], buf, sizeof buf - 1);
    if (r == -1) {
        if (errno == ENODATA) return 0; /* no value yet */
        die("read %d %s", i, strerror(errno));
    }
    if (r == 0) return 0;
    if (!tap_take(&slots[i], buf, (size_t)r)) return 0;
    printf("V %d %s\n", i, slots[i].last);
    return 1;
}

int main(int argc, char **argv)
{
    const char *mnt = SS_QPP_MOUNT;
    int opt;
    while ((opt = getopt(argc, argv, "m:")) != -1) {
        switch (opt) {
        case 'm': mnt = optarg; break;
        default: return usage();
        }
    }
    if (optind < argc) {
        n_paths = argc - optind;
        if (n_paths > MAX_PATHS) return usage();
        for (int i = 0; i < n_paths; i++) rels[i] = argv[optind + i];
    } else {
        n_paths = N_BUILTIN;
        for (int i = 0; i < n_paths; i++) rels[i] = builtin[i];
    }
    for (int i = 0; i < n_paths; i++) {
        if (tap_name(rels[i], names[i], sizeof names[i]) == -1) return usage();
        int len = snprintf(paths[i], sizeof paths[i], "%s/%s?text", mnt, rels[i]);
        if (len < 0 || (size_t)len >= sizeof paths[i]) return usage();
    }

    setvbuf(stdout, NULL, _IOFBF, 8192);
    fputs("H", stdout);
    for (int i = 0; i < n_paths; i++) printf(" %s", names[i]);
    fputc('\n', stdout);
    check_sched();
    puts("S policy=RR prio=8 runmask=0x2");
    fflush(stdout);

    for (int i = 0; i < n_paths; i++) {
        fds[i] = open(paths[i], O_RDONLY);
        if (fds[i] == -1) die("open %d %s", i, strerror(errno));
    }
    int out = 0;
    for (int i = 0; i < n_paths; i++) out |= take(i);
    if (out) fflush(stdout);

    struct pollfd pfd[MAX_PATHS + 1];
    char scratch[256];
    for (;;) {
        for (int i = 0; i < n_paths; i++) {
            pfd[i].fd = fds[i];
            pfd[i].events = POLLIN;
            pfd[i].revents = 0;
        }
        pfd[n_paths].fd = 0;
        pfd[n_paths].events = POLLIN;
        pfd[n_paths].revents = 0;
        int rv = poll(pfd, (nfds_t)n_paths + 1, POLL_ROUND_MS);
        if (rv < 0) {
            if (errno == EINTR) continue;
            die("poll %s", strerror(errno));
        }
        if (rv == 0) {
            struct stat st;
            for (int i = 0; i < n_paths; i++)
                if (fstat(fds[i], &st) == -1) die("stale %d %s", i, strerror(errno));
            continue;
        }
        out = 0;
        for (int i = 0; i < n_paths; i++) {
            if (pfd[i].revents & (POLLERR | POLLHUP | POLLNVAL)) die("poll %d revents=0x%x", i, (unsigned)pfd[i].revents);
            if (pfd[i].revents & POLLIN) out |= take(i);
        }
        if (pfd[n_paths].revents & (POLLIN | POLLHUP | POLLERR | POLLNVAL)) {
            if (read(0, scratch, sizeof scratch) <= 0) { /* stdin closed: the session ended */
                fflush(stdout);
                return 0;
            }
            /* anything sent on stdin is discarded */
        }
        if (out) fflush(stdout);
    }
}
