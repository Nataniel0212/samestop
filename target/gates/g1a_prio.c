/*
 * G1a gate (throwaway): does an SLM restart keep FIFO 40 and runmask 0x1?
 *
 * Runs under SLM with <SLM:priority>40f</SLM:priority> and <SLM:runmask>0x1</SLM:runmask>.
 * On every start it reports its scheduling policy, priority and runmask as read by
 * the process itself, then idles until it is killed:
 *
 *   START gen=<n> pid=<p> policy=FIFO prio=40 runmask=0x1 inherit=0x1 thread_policy=FIFO thread_prio=40
 *
 * usage: g1a_prio <genfile>   (generation counter, incremented on every start)
 */
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/neutrino.h>
#include <sys/syspage.h>

static const char *policy_name(int policy)
{
    switch (policy) {
    case SCHED_FIFO: return "FIFO";
    case SCHED_RR: return "RR";
    case SCHED_OTHER: return "OTHER";
    default: return "UNKNOWN";
    }
}

static unsigned bump_generation(const char *path)
{
    unsigned gen = 0;
    FILE *f = fopen(path, "r");
    if (f) {
        if (fscanf(f, "%u", &gen) != 1) gen = 0;
        fclose(f);
    }
    gen++;
    f = fopen(path, "w");
    if (f) {
        fprintf(f, "%u\n", gen);
        fclose(f);
    }
    return gen;
}

/*
 * Reads the calling thread's runmask and inherit mask without changing them:
 * with _NTO_TCTL_RUNMASK_GET_AND_SET_INHERIT a mask word of 0 means "leave it",
 * and the kernel writes the current masks back into the buffer.
 * Reports CPUs 0..31 (the first mask word); the target VM has 2 CPUs.
 */
static int get_runmask(unsigned *runmask, unsigned *inherit)
{
    int words = RMSK_SIZE(_syspage_ptr->num_cpu);
    size_t size = sizeof(struct _thread_runmask) + 2u * (size_t)words * sizeof(unsigned);
    struct _thread_runmask *rm = calloc(1, size);
    if (rm == NULL) return -1;
    rm->size = words;
    unsigned *masks = (unsigned *)(rm + 1); /* runmask[words], then inherit_mask[words] */
    if (ThreadCtl(_NTO_TCTL_RUNMASK_GET_AND_SET_INHERIT, rm) == -1) {
        int e = errno;
        free(rm);
        errno = e;
        return -1;
    }
    *runmask = masks[0];
    *inherit = masks[words];
    free(rm);
    return 0;
}

int main(int argc, char **argv)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (argc != 2) {
        fprintf(stderr, "usage: %s <genfile>\n", argv[0]);
        return 2;
    }
    unsigned gen = bump_generation(argv[1]);

    int policy = sched_getscheduler(0);
    struct sched_param sp;
    if (policy == -1 || sched_getparam(0, &sp) == -1) {
        printf("ERROR gen=%u sched_getscheduler/sched_getparam: %s\n", gen, strerror(errno));
        return 1;
    }
    int thread_policy;
    struct sched_param tsp;
    int e = pthread_getschedparam(pthread_self(), &thread_policy, &tsp);
    if (e != 0) {
        printf("ERROR gen=%u pthread_getschedparam: %s\n", gen, strerror(e));
        return 1;
    }
    unsigned runmask = 0, inherit = 0;
    if (get_runmask(&runmask, &inherit) == -1) {
        printf("ERROR gen=%u ThreadCtl(_NTO_TCTL_RUNMASK_GET_AND_SET_INHERIT): %s\n", gen, strerror(errno));
        return 1;
    }

    printf("START gen=%u pid=%d policy=%s prio=%d runmask=0x%x inherit=0x%x thread_policy=%s thread_prio=%d\n",
           gen, (int)getpid(), policy_name(policy), sp.sched_priority, runmask, inherit,
           policy_name(thread_policy), tsp.sched_priority);

    for (;;) pause();
}
