/*
 * Logging helpers for the SameStop services (QNX only, header-only).
 *
 * stdout carries the fixed-format lines the host runner parses and publishes
 * (START / STOP / END, line-buffered). Everything else a service wants to note
 * - frames it did not evaluate, consistency trips, a missing drive - goes to its
 * diagnostics file under <base>/logs/, which is collected but never published.
 *
 * Scheduling facts in START lines are read from the process itself, so a
 * restarted generation that lost its priority or runmask is visible in the log.
 */
#ifndef SS_LOG_H
#define SS_LOG_H

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <sched.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/neutrino.h>
#include <sys/stat.h>
#include <sys/syspage.h>

#define SS_BASE_DIR "/tmp/samestop"

static inline const char *ss_policy_name(int policy)
{
    switch (policy) {
    case SCHED_FIFO: return "FIFO";
    case SCHED_RR: return "RR";
    case SCHED_OTHER: return "OTHER";
    case SCHED_SPORADIC: return "SPORADIC";
    default: return "UNKNOWN";
    }
}

/* Policy and priority of the calling thread. 0, or -1 with errno. */
static inline int ss_self_sched(int *policy, int *prio)
{
    struct sched_param sp;
    int err = pthread_getschedparam(pthread_self(), policy, &sp);
    if (err != 0) {
        errno = err;
        return -1;
    }
    *prio = sp.sched_priority;
    return 0;
}

/*
 * Runmask and inherit mask of the calling thread (CPUs 0..31), read without
 * changing them: with _NTO_TCTL_RUNMASK_GET_AND_SET_INHERIT a mask word of 0 means
 * "leave it" and the kernel writes the current masks back. 0, or -1 with errno.
 */
static inline int ss_self_masks(unsigned *runmask, unsigned *inherit)
{
    int words = RMSK_SIZE(_syspage_ptr->num_cpu);
    size_t size = sizeof(struct _thread_runmask) + 2u * (size_t)words * sizeof(unsigned);
    struct _thread_runmask *rm = calloc(1, size);
    if (rm == NULL) return -1;
    rm->size = words;
    unsigned *masks = (unsigned *)(rm + 1); /* runmask[words], then inherit_mask[words] */
    if (ThreadCtl(_NTO_TCTL_RUNMASK_GET_AND_SET_INHERIT, rm) == -1) {
        int err = errno;
        free(rm);
        errno = err;
        return -1;
    }
    *runmask = masks[0];
    *inherit = masks[words];
    free(rm);
    return 0;
}

/* Runmask of the calling thread (CPUs 0..31), read without changing it. 0, or -1 with errno. */
static inline int ss_self_runmask(unsigned *runmask)
{
    unsigned inherit;
    return ss_self_masks(runmask, &inherit);
}

/* Opens (appends to) <base>/logs/<name>, creating the logs directory; line-buffered. NULL with errno. */
static inline FILE *ss_diag_open(const char *base, const char *name)
{
    char path[256];
    int len = snprintf(path, sizeof path, "%s/logs", base);
    if (len < 0 || (size_t)len >= sizeof path) {
        errno = ENAMETOOLONG;
        return NULL;
    }
    if (mkdir(base, 0755) == -1 && errno != EEXIST) return NULL;
    if (mkdir(path, 0755) == -1 && errno != EEXIST) return NULL;
    len = snprintf(path, sizeof path, "%s/logs/%s", base, name);
    if (len < 0 || (size_t)len >= sizeof path) {
        errno = ENAMETOOLONG;
        return NULL;
    }
    FILE *f = fopen(path, "a");
    if (f != NULL) setvbuf(f, NULL, _IOLBF, 0);
    return f;
}

/* One line to a diagnostics file (the newline is added). */
static inline void ss_diag(FILE *f, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
static inline void ss_diag(FILE *f, const char *fmt, ...)
{
    if (f == NULL) return;
    va_list ap;
    va_start(ap, fmt);
    vfprintf(f, fmt, ap);
    va_end(ap);
    fputc('\n', f);
}

#endif /* SS_LOG_H */
