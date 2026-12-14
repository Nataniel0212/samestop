/*
 * samestopctl - operator and runner tool for the SameStop target stack.
 *
 *   samestopctl [-d base_dir] [-m qpp_mount] [-n slm_path] <command> ...
 *     defaults: /tmp/samestop, /dev/signal, /dev/slm-samestop
 *
 *   kill-at <seq> [timeout_s]
 *       Sets its own scheduling to SCHED_RR priority 20 (it refuses to arm if it
 *       cannot), maps the stop logic's state block /samestop-state read-only
 *       (PROT_READ, never created; it waits while the block is absent) and sends
 *       SIGKILL to the stop logic at the first observed last_seq >= seq, looking
 *       every KILL_POLL_NS. It never opens QPP, so it adds no requests to the
 *       Signal Service. The runner places it on CPU1 (on -C 1 samestopctl kill-at N).
 *       last_seq is the newest frame the stop logic has evaluated and persisted, so
 *       KILL actual=M is the stop logic's own last frame when the kill was sent; it
 *       may still evaluate M+1 before the kill lands, nothing later.
 *       The target is the one process running <base>/bin/samestop-stoplogic (exact
 *       path) and, when SLM can be asked, it must be the pid SLM reports for its
 *       component "stoplogic". The target is resolved when armed and again while
 *       last_seq is quiet (unchanged for RESOLVE_QUIET_NS); at the kill the cached pid
 *       is re-checked by path, and resolved again if it no longer runs that program.
 *       Appends to <base>/logs/killat.log:
 *         ARM requested=<N> policy=RR prio=20 runmask=<0xM> target_pid=<p|none|ambiguous>
 *         KILL requested=<N> actual=<M> pid=<P>                               (exit 0)
 *         NOKILL requested=<N> last=<M|none> reason=<why>                     (exit 1)
 *           why: sched, timeout, signal, no_process, ambiguous, kill_failed
 *       timeout_s defaults to 600; 0 waits without limit.
 *
 *   status
 *       Prints the stop logic's shm block /samestop-state as one line of JSON.
 *       Exit 0, or 1 (with {"shm":"absent",...}) when there is no valid block.
 *
 *   wait-ready <run_id> [timeout_s] [rule]
 *       Waits (timeout_s, default 10) until the stack is fresh and ready for run <run_id>:
 *         - every component of the SLM instance is ACTIVE (qpp, connector, drive,
 *           limiter and stoplogic among them);
 *         - /dev/signal/Robot/Replay/Seq and /dev/name/local/samestop-drive exist;
 *         - <base>/conf/rule is readable and holds exactly v1 or v2 (and exactly
 *           <rule> when it is given);
 *         - the shm block holds run_id=<run_id>, generation 1, no latch and that rule;
 *         - QPP is fresh: Robot/Replay/Seq reads 0 (or has no value yet), and the stop
 *           logic has published Generation 1, the pid SLM reports for it, and that
 *           rule as Robot/Services/StopLogic/Variant, and the drive has published the
 *           pid SLM reports for it as Robot/Services/Drive/Pid.
 *       Prints "READY ..." and exits 0, or prints "NOT READY ..." on stderr and exits 1.
 *
 *   get <Robot/Path>
 *       Prints the current value of one QPP signal as text on one line (exit 0);
 *       exit 1 with a message on stderr when the signal does not exist or has no value.
 */
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/stat.h>

#include "../common/ss_log.h"
#include "../common/ss_msg.h"
#include "../common/ss_qpp.h"
#include "../common/ss_state.h"
#include "../common/ss_util.h"

#define SLM_DEFAULT      "/dev/slm-samestop"
#define STOPLOGIC_NAME   "samestop-stoplogic"
#define STOPLOGIC_COMP   "stoplogic"
#define DRIVE_COMP       "drive"
#define POLL_TIMEOUT_MS  100
#define KILL_POLL_NS     1000000L                /* how often kill-at looks at last_seq */
#define RESOLVE_QUIET_NS (100ull * 1000000ull)   /* re-resolve the target when last_seq stays unchanged this long */
#define KILL_TIMEOUT_S   600
#define KILL_PRIO        20 /* SCHED_RR */
#define READY_TIMEOUT_S  10
#define SEQ_REL          "Robot/Replay/Seq"
#define VARIANT_REL      "Robot/Services/StopLogic/Variant"

/* Components the stack must have; wait-ready also requires every other listed one to be ACTIVE. */
static const char *const required_components[] = { "qpp", "connector", "drive", "limiter", "stoplogic" };
#define N_REQUIRED (sizeof required_components / sizeof required_components[0])

struct opts {
    const char *base, *mnt, *slm;
};

/* The stop logic's last persisted frame. The writer stores last_seq last, after a release fence (ss_state.h). */
static uint32_t state_last_seq(const struct ss_state *st)
{
    uint32_t v = *(const volatile uint32_t *)&st->last_seq;
    atomic_thread_fence(memory_order_acquire);
    return v;
}

/* Decimal unsigned 32-bit value, whole string. 0, or -1. */
static int parse_u32(const char *s, uint32_t *out)
{
    if (s == NULL || *s == '\0' || !isdigit((unsigned char)*s)) return -1;
    char *end;
    errno = 0;
    unsigned long long v = strtoull(s, &end, 10);
    if (errno != 0 || *end != '\0' || v > UINT32_MAX) return -1;
    *out = (uint32_t)v;
    return 0;
}

static int is_rule(const char *s)
{
    return strcmp(s, "v1") == 0 || strcmp(s, "v2") == 0;
}

/* ---------------------------------------------------------------------- SLM */

struct slm_comp {
    char name[64];
    char active[16];
    char state[16];
    long pid;
};

/*
 * Runs the query "listall -v" on the SLM instance (write the command, read the
 * answer from the same descriptor) and parses one component per record:
 *   <name> <command> ACTIVE|INACTIVE <state> [pid]
 * The end of each read(), a newline and a NUL all end a record. Number of
 * components, or -1 with a reason in why.
 */
static int slm_listall(const char *slm, struct slm_comp *comps, int max, char *why, size_t whyn)
{
    int fd = open(slm, O_RDWR);
    if (fd == -1) {
        snprintf(why, whyn, "SLM %s: %s", slm, strerror(errno));
        return -1;
    }
    static const char q[] = "listall -v";
    if (write(fd, q, sizeof q - 1) != (ssize_t)(sizeof q - 1)) {
        snprintf(why, whyn, "SLM %s: write: %s", slm, strerror(errno));
        close(fd);
        return -1;
    }
    char buf[4096];
    size_t len = 0;
    while (len < sizeof buf - 2) {
        ssize_t r = read(fd, buf + len, sizeof buf - 2 - len);
        if (r <= 0) break;
        len += (size_t)r;
        buf[len++] = '\n'; /* end of this record */
    }
    close(fd);
    buf[len] = '\0';
    for (size_t i = 0; i < len; i++)
        if (buf[i] == '\0') buf[i] = '\n';

    int n = 0;
    for (char *line = strtok(buf, "\n"); line != NULL && n < max; line = strtok(NULL, "\n")) {
        struct slm_comp c;
        char cmd[256];
        c.pid = 0;
        int got = sscanf(line, "%63s %255s %15s %15s %ld", c.name, cmd, c.active, c.state, &c.pid);
        if (got < 4) continue;
        comps[n++] = c;
    }
    if (n == 0) snprintf(why, whyn, "SLM %s: no components listed", slm);
    return n == 0 ? -1 : n;
}

/* Pid SLM reports for an ACTIVE component; -1 when SLM cannot be asked or the component has no running process. */
static long slm_component_pid(const char *slm, const char *name)
{
    struct slm_comp comps[16];
    char why[160];
    int n = slm_listall(slm, comps, 16, why, sizeof why);
    for (int i = 0; i < n; i++)
        if (strcmp(comps[i].name, name) == 0)
            return strcmp(comps[i].active, "ACTIVE") == 0 && comps[i].pid > 0 ? comps[i].pid : -1;
    return -1;
}

/* ---------------------------------------------------------------- processes */

/* 1 if /proc/<pid>/exefile is exactly `exe`, else 0. */
static int pid_runs(pid_t pid, const char *exe)
{
    char path[64], buf[PATH_MAX];
    snprintf(path, sizeof path, "/proc/%d/exefile", (int)pid);
    int fd = open(path, O_RDONLY);
    if (fd == -1) return 0;
    ssize_t r = read(fd, buf, sizeof buf - 1);
    close(fd);
    if (r <= 0) return 0;
    buf[r] = '\0';
    return strcmp(buf, exe) == 0;
}

/* Number of processes (other than this one) running exactly `exe`; the first is stored in *first. */
static int scan_exe(const char *exe, pid_t *first)
{
    DIR *dir = opendir("/proc");
    int n = 0;
    *first = -1;
    if (dir == NULL) return 0;
    struct dirent *e;
    while ((e = readdir(dir)) != NULL) {
        if (!isdigit((unsigned char)e->d_name[0])) continue;
        pid_t pid = (pid_t)strtol(e->d_name, NULL, 10);
        if (pid <= 0 || pid == getpid() || !pid_runs(pid, exe)) continue;
        if (*first == -1) *first = pid;
        n++;
    }
    closedir(dir);
    return n;
}

enum { TGT_OK, TGT_NONE, TGT_AMBIGUOUS };

/*
 * The stop logic to kill: the only process running `exe`, which must also be the
 * pid SLM reports for its stoplogic component when SLM can say. TGT_OK (pid in
 * *out), TGT_NONE or TGT_AMBIGUOUS (several copies, or SLM manages another one).
 */
static int resolve_target(const struct opts *o, const char *exe, pid_t *out)
{
    pid_t cand;
    int n = scan_exe(exe, &cand);
    *out = -1;
    if (n == 0) return TGT_NONE;
    if (n > 1) return TGT_AMBIGUOUS;
    long slm_pid = slm_component_pid(o->slm, STOPLOGIC_COMP);
    if (slm_pid > 0 && (pid_t)slm_pid != cand) return TGT_AMBIGUOUS;
    *out = cand;
    return TGT_OK;
}

/* ------------------------------------------------------------------ kill-at */

static int cmd_kill_at(const struct opts *o, int argc, char **argv)
{
    uint32_t want, timeout_s = KILL_TIMEOUT_S;
    if (argc < 1 || argc > 2 || parse_u32(argv[0], &want) == -1 || want == 0 ||
        (argc == 2 && parse_u32(argv[1], &timeout_s) == -1)) {
        fprintf(stderr, "usage: samestopctl kill-at <seq> [timeout_s]   (seq >= 1)\n");
        return 2;
    }
    char exe[PATH_MAX];
    if (snprintf(exe, sizeof exe, "%s/bin/%s", o->base, STOPLOGIC_NAME) >= (int)sizeof exe) {
        fprintf(stderr, "samestopctl: base directory too long\n");
        return 2;
    }
    FILE *log = ss_diag_open(o->base, "killat.log");
    if (log == NULL) {
        fprintf(stderr, "samestopctl: cannot open %s/logs/killat.log: %s\n", o->base, strerror(errno));
        return 1;
    }

    /* Own scheduling: RR 20, or no kill at all. */
    struct sched_param sp;
    memset(&sp, 0, sizeof sp);
    sp.sched_priority = KILL_PRIO;
    int policy = -1, prio = -1;
    int err = pthread_setschedparam(pthread_self(), SCHED_RR, &sp);
    if (err == 0 && ss_self_sched(&policy, &prio) == -1) err = errno;
    if (err == 0 && (policy != SCHED_RR || prio != KILL_PRIO)) err = EPERM;
    if (err != 0) {
        ss_diag(log, "NOKILL requested=%u last=none reason=sched policy=%s prio=%d err=%s", want,
                ss_policy_name(policy), prio, strerror(err));
        fprintf(stderr, "samestopctl: cannot run at RR %d: %s\n", KILL_PRIO, strerror(err));
        return 1;
    }

    (void)ss_term_install(1);

    uint64_t deadline = timeout_s ? ss_now_ns() + (uint64_t)timeout_s * 1000000000ull : 0;
    const char *why = NULL;

    /* The stop logic's state block, read-only; never created here. Wait while it is absent or not yet valid. */
    const struct ss_state *st;
    while ((st = ss_state_open_readonly()) == NULL) {
        int e = errno;
        if (ss_term_requested()) why = "signal";
        else if (deadline && ss_now_ns() >= deadline) why = "timeout";
        if (why) {
            ss_diag(log, "NOKILL requested=%u last=none reason=%s (shm %s: %s)", want, why, SS_STATE_SHM,
                    e == EINVAL ? "not a valid block" : strerror(e));
            return 1;
        }
        ss_sleep_ms(POLL_TIMEOUT_MS);
    }

    pid_t target;
    int res = resolve_target(o, exe, &target);
    {
        unsigned runmask = 0;
        if (ss_self_runmask(&runmask) == -1) runmask = 0;
        char tp[16];
        if (res == TGT_OK) snprintf(tp, sizeof tp, "%d", (int)target);
        else snprintf(tp, sizeof tp, "%s", res == TGT_NONE ? "none" : "ambiguous");
        ss_diag(log, "ARM requested=%u policy=%s prio=%d runmask=0x%x target_pid=%s", want, ss_policy_name(policy),
                prio, runmask, tp);
    }

    uint32_t cur = state_last_seq(st);
    uint32_t quiet_val = cur;
    uint64_t quiet_since = ss_now_ns();
    while (cur < want) {
        if (ss_term_requested()) why = "signal";
        else if (deadline && ss_now_ns() >= deadline) why = "timeout";
        if (why) {
            ss_diag(log, "NOKILL requested=%u last=%u reason=%s", want, cur, why);
            ss_state_close(st);
            return 1;
        }
        ss_sleep_ns(KILL_POLL_NS);
        cur = state_last_seq(st);
        uint64_t now = ss_now_ns();
        if (cur != quiet_val) {
            quiet_val = cur;
            quiet_since = now;
        } else if (now - quiet_since >= RESOLVE_QUIET_NS) { /* no new frame: resolve the target again */
            res = resolve_target(o, exe, &target);
            quiet_since = ss_now_ns();
        }
    }
    ss_state_close(st);

    /* The kill first, the log line after it. */
    if (res != TGT_OK || !pid_runs(target, exe)) res = resolve_target(o, exe, &target);
    int rc = -1;
    err = 0;
    if (res == TGT_OK && (rc = kill(target, SIGKILL)) == -1) err = errno;
    if (res == TGT_OK && rc == -1 && err == ESRCH) { /* gone since it was resolved */
        res = resolve_target(o, exe, &target);
        if (res == TGT_OK && (rc = kill(target, SIGKILL)) == -1) err = errno;
    }
    if (res == TGT_NONE) {
        ss_diag(log, "NOKILL requested=%u last=%u reason=no_process exe=%s", want, cur, exe);
        return 1;
    }
    if (res == TGT_AMBIGUOUS) {
        pid_t first;
        int n = scan_exe(exe, &first);
        ss_diag(log, "NOKILL requested=%u last=%u reason=ambiguous exe=%s copies=%d slm_pid=%ld", want, cur, exe, n,
                slm_component_pid(o->slm, STOPLOGIC_COMP));
        return 1;
    }
    if (rc == -1) {
        ss_diag(log, "NOKILL requested=%u last=%u reason=kill_failed pid=%d err=%s", want, cur, (int)target,
                strerror(err));
        return 1;
    }
    ss_diag(log, "KILL requested=%u actual=%u pid=%d", want, cur, (int)target);
    fclose(log);
    return 0;
}

/* ------------------------------------------------------------------- status */

/* Writes s (at most n bytes, stops at NUL) as a JSON string. */
static void json_str(const char *s, size_t n)
{
    putchar('"');
    for (size_t i = 0; i < n && s[i] != '\0'; i++) {
        unsigned char c = (unsigned char)s[i];
        if (c == '"' || c == '\\') printf("\\%c", c);
        else if (c < 0x20 || c >= 0x7f) printf("\\u%04x", c);
        else putchar(c);
    }
    putchar('"');
}

static int cmd_status(const struct opts *o, int argc, char **argv)
{
    (void)o;
    (void)argv;
    if (argc != 0) {
        fprintf(stderr, "usage: samestopctl status\n");
        return 2;
    }
    const struct ss_state *st = ss_state_open_readonly();
    if (st == NULL) {
        int err = errno;
        printf("{\"shm\":\"absent\",\"path\":\"/dev/shmem%s\",\"error\":", SS_STATE_SHM);
        json_str(err == EINVAL ? "not a valid block" : strerror(err), 64);
        printf("}\n");
        return 1;
    }
    /* latched first (acquire), then the fields written before it */
    uint32_t latched = atomic_load_explicit(&st->latched, memory_order_acquire);
    uint32_t stop_seq = st->stop_seq, reason = st->reason, low_since = st->low_since_seq, last_seq = st->last_seq,
             gen = st->generation;
    printf("{\"shm\":\"present\",\"run_id\":");
    json_str(st->run_id, sizeof st->run_id);
    printf(",\"rule\":");
    json_str(st->rule, sizeof st->rule);
    printf(",\"generation\":%u,\"latched\":%u,\"stop_seq\":%u,\"reason\":\"%s\",\"low_since_seq\":%u,"
           "\"last_seq\":%u}\n",
           gen, latched, stop_seq, ss_reason_name(reason), low_since, last_seq);
    ss_state_close(st);
    return 0;
}

/* ---------------------------------------------------------------------- get */

static int cmd_get(const struct opts *o, int argc, char **argv)
{
    char val[512];
    if (argc != 1 || argv[0][0] == '\0' || strlen(argv[0]) >= SS_QPP_PATH_MAX) {
        fprintf(stderr, "usage: samestopctl get <Robot/Path>\n");
        return 2;
    }
    const char *rel = argv[0];
    if (ss_qpp_read_text(o->mnt, rel, val, sizeof val) == -1) {
        int err = errno;
        if (err == ENOENT) fprintf(stderr, "samestopctl: no such signal: %s/%s\n", o->mnt, rel);
        else if (err == ENODATA) fprintf(stderr, "samestopctl: %s/%s has no value\n", o->mnt, rel);
        else fprintf(stderr, "samestopctl: %s/%s: %s\n", o->mnt, rel, strerror(err));
        return 1;
    }
    printf("%s\n", val);
    return 0;
}

/* --------------------------------------------------------------- wait-ready */

/* One readiness check. 1 ready (summary in ok), 0 not yet (reason in why). want_rule may be NULL. */
static int check_ready(const struct opts *o, const char *run_id, const char *want_rule, char *why, size_t whyn,
                       char *ok, size_t okn)
{
    struct slm_comp comps[16];
    int n = slm_listall(o->slm, comps, 16, why, whyn);
    if (n == -1) return 0;
    long stoplogic_pid = 0, drive_pid = 0;
    for (size_t r = 0; r < N_REQUIRED; r++) {
        int found = 0;
        for (int i = 0; i < n; i++)
            if (strcmp(comps[i].name, required_components[r]) == 0) found = 1;
        if (!found) {
            snprintf(why, whyn, "SLM component %s not configured", required_components[r]);
            return 0;
        }
    }
    for (int i = 0; i < n; i++) {
        if (strcmp(comps[i].active, "ACTIVE") != 0 || comps[i].pid <= 0) {
            snprintf(why, whyn, "SLM component %s is %s %s", comps[i].name, comps[i].active, comps[i].state);
            return 0;
        }
        if (strcmp(comps[i].name, STOPLOGIC_COMP) == 0) stoplogic_pid = comps[i].pid;
        if (strcmp(comps[i].name, DRIVE_COMP) == 0) drive_pid = comps[i].pid;
    }

    char path[SS_QPP_PATH_MAX];
    struct stat sb;
    snprintf(path, sizeof path, "%s/%s", o->mnt, SEQ_REL);
    if (stat(path, &sb) == -1) {
        snprintf(why, whyn, "%s: %s", path, strerror(errno));
        return 0;
    }
    snprintf(path, sizeof path, "/dev/name/local/%s", SS_DRIVE_NAME);
    if (stat(path, &sb) == -1) {
        snprintf(why, whyn, "%s: %s", path, strerror(errno));
        return 0;
    }

    char rule[16], cwhy[128];
    if (ss_conf_read(o->base, "rule", rule, sizeof rule, cwhy, sizeof cwhy) != 1 || !is_rule(rule)) {
        snprintf(why, whyn, "%s/conf/rule is not readable as exactly v1 or v2", o->base);
        return 0;
    }
    if (want_rule != NULL && strcmp(rule, want_rule) != 0) {
        snprintf(why, whyn, "%s/conf/rule=%s (want %s)", o->base, rule, want_rule);
        return 0;
    }

    const struct ss_state *st = ss_state_open_readonly();
    if (st == NULL) {
        snprintf(why, whyn, "shm %s: %s", SS_STATE_SHM, errno == EINVAL ? "not a valid block" : strerror(errno));
        return 0;
    }
    uint32_t latched = atomic_load_explicit(&st->latched, memory_order_acquire);
    uint32_t gen = st->generation;
    char st_run[sizeof st->run_id + 1], st_rule[sizeof st->rule + 1];
    snprintf(st_run, sizeof st_run, "%.*s", (int)sizeof st->run_id, st->run_id);
    snprintf(st_rule, sizeof st_rule, "%.*s", (int)sizeof st->rule, st->rule);
    ss_state_close(st);
    if (strcmp(st_run, run_id) != 0 || gen != 1 || latched != 0 || strcmp(st_rule, rule) != 0) {
        snprintf(why, whyn, "shm run_id=%s rule=%s generation=%u latched=%u (want run_id=%s rule=%s generation=1 latched=0)",
                 st_run, st_rule, gen, latched, run_id, rule);
        return 0;
    }

    char v[64];
    if (ss_qpp_read_text(o->mnt, SEQ_REL, v, sizeof v) == 0) {
        if (strcmp(v, "0") != 0) {
            snprintf(why, whyn, "QPP not fresh: %s=%s (want 0)", SEQ_REL, v);
            return 0;
        }
    } else if (errno != ENODATA) {
        snprintf(why, whyn, "cannot read %s: %s", SEQ_REL, strerror(errno));
        return 0;
    }
    if (ss_qpp_read_text(o->mnt, "Robot/Services/StopLogic/Generation", v, sizeof v) == -1 || strcmp(v, "1") != 0) {
        snprintf(why, whyn, "stop logic has not published Generation 1 yet");
        return 0;
    }
    char want_pid[24];
    snprintf(want_pid, sizeof want_pid, "%ld", stoplogic_pid);
    if (ss_qpp_read_text(o->mnt, "Robot/Services/StopLogic/Pid", v, sizeof v) == -1 || strcmp(v, want_pid) != 0) {
        snprintf(why, whyn, "stop logic pid %s not published yet", want_pid);
        return 0;
    }
    snprintf(want_pid, sizeof want_pid, "%ld", drive_pid);
    if (ss_qpp_read_text(o->mnt, "Robot/Services/Drive/Pid", v, sizeof v) == -1 || strcmp(v, want_pid) != 0) {
        snprintf(why, whyn, "drive pid %s not published yet", want_pid);
        return 0;
    }
    if (ss_qpp_read_text(o->mnt, VARIANT_REL, v, sizeof v) == -1 || strcmp(v, rule) != 0) {
        snprintf(why, whyn, "stop logic has not published Variant %s", rule);
        return 0;
    }
    int len = snprintf(ok, okn, "READY run=%s rule=%s gen=1 components=", run_id, rule);
    for (int i = 0; i < n && len > 0 && (size_t)len < okn; i++)
        len += snprintf(ok + len, okn - (size_t)len, "%s%s", i ? "," : "", comps[i].name);
    return 1;
}

static int cmd_wait_ready(const struct opts *o, int argc, char **argv)
{
    uint32_t timeout_s = READY_TIMEOUT_S;
    const char *rule = argc == 3 ? argv[2] : NULL;
    if (argc < 1 || argc > 3 || argv[0][0] == '\0' || strlen(argv[0]) >= sizeof(((struct ss_state *)0)->run_id) ||
        (argc >= 2 && parse_u32(argv[1], &timeout_s) == -1) || (rule != NULL && !is_rule(rule))) {
        fprintf(stderr, "usage: samestopctl wait-ready <run_id> [timeout_s] [v1|v2]\n");
        return 2;
    }
    uint64_t deadline = ss_now_ns() + (uint64_t)timeout_s * 1000000000ull;
    char why[512] = "", ok[256] = "";
    for (;;) {
        if (check_ready(o, argv[0], rule, why, sizeof why, ok, sizeof ok)) {
            printf("%s\n", ok);
            return 0;
        }
        if (ss_now_ns() >= deadline) break;
        ss_sleep_ms(POLL_TIMEOUT_MS);
    }
    fprintf(stderr, "NOT READY run=%s: %s\n", argv[0], why);
    return 1;
}

/* --------------------------------------------------------------------- main */

static void usage(void)
{
    fprintf(stderr, "usage: samestopctl [-d base_dir] [-m qpp_mount] [-n slm_path] <command>\n"
                    "  kill-at <seq> [timeout_s]   SIGKILL %s at the first state block last_seq >= seq (runs RR %d)\n"
                    "  status                      shm block %s as one line of JSON\n"
                    "  wait-ready <run_id> [timeout_s] [v1|v2]\n"
                    "  get <Robot/Path>            current value of one signal, as text\n",
            STOPLOGIC_NAME, KILL_PRIO, SS_STATE_SHM);
}

int main(int argc, char **argv)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    struct opts o = { SS_BASE_DIR, SS_QPP_MOUNT, SLM_DEFAULT };
    int opt;
    while ((opt = getopt(argc, argv, "d:m:n:")) != -1) { /* stops at the command word */
        switch (opt) {
        case 'd': o.base = optarg; break;
        case 'm': o.mnt = optarg; break;
        case 'n': o.slm = optarg; break;
        default: usage(); return 2;
        }
    }
    if (optind >= argc) {
        usage();
        return 2;
    }
    const char *cmd = argv[optind];
    int sub_argc = argc - optind - 1;
    char **sub_argv = argv + optind + 1;
    if (strcmp(cmd, "kill-at") == 0) return cmd_kill_at(&o, sub_argc, sub_argv);
    if (strcmp(cmd, "status") == 0) return cmd_status(&o, sub_argc, sub_argv);
    if (strcmp(cmd, "wait-ready") == 0) return cmd_wait_ready(&o, sub_argc, sub_argv);
    if (strcmp(cmd, "get") == 0) return cmd_get(&o, sub_argc, sub_argv);
    usage();
    return 2;
}
