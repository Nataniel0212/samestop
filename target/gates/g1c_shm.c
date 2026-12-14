/*
 * G1c gate (throwaway): does a latch in /dev/shmem survive SIGKILL, and does
 * removing the shm object give a fresh block?
 *
 * Runs under SLM (repair restart). On every start it opens /samestop-gate
 * (/dev/shmem/samestop-gate) with shm_open(O_CREAT|O_RDWR, 0600), reads the latch
 * (acquire) before anything else, counts its generation in the block, then sets
 * latched=1 (release) and idles until it is killed:
 *
 *   START gen=<n> pid=<p> fresh_block=<0|1> restored_latched=<0|1> mode=0600
 *   LATCH gen=<n> latched=1
 */
#include <errno.h>
#include <fcntl.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <sys/mman.h>
#include <sys/stat.h>

#define GATE_SHM "/samestop-gate"
#define GATE_MAGIC 0x53534731u /* "SSG1" */
#define GATE_VERSION 1u

struct gate_state {
    uint32_t magic, version, generation, rsvd;
    _Atomic uint32_t latched;
};

int main(void)
{
    setvbuf(stdout, NULL, _IOLBF, 0);

    int fd = shm_open(GATE_SHM, O_CREAT | O_RDWR, 0600);
    if (fd == -1) {
        printf("ERROR shm_open: %s\n", strerror(errno));
        return 1;
    }
    struct stat st;
    if (fstat(fd, &st) == -1) {
        printf("ERROR fstat: %s\n", strerror(errno));
        return 1;
    }
    int fresh = st.st_size < (off_t)sizeof(struct gate_state);
    if (fresh && ftruncate(fd, sizeof(struct gate_state)) == -1) { /* new pages are zero-filled */
        printf("ERROR ftruncate: %s\n", strerror(errno));
        return 1;
    }
    struct gate_state *s = mmap(NULL, sizeof *s, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (s == MAP_FAILED) {
        printf("ERROR mmap: %s\n", strerror(errno));
        return 1;
    }
    close(fd);

    if (fresh || s->magic != GATE_MAGIC || s->version != GATE_VERSION) {
        fresh = 1;
        s->generation = 0;
        s->rsvd = 0;
        atomic_store_explicit(&s->latched, 0, memory_order_relaxed);
        s->version = GATE_VERSION;
        s->magic = GATE_MAGIC;
    }

    uint32_t restored = atomic_load_explicit(&s->latched, memory_order_acquire);
    uint32_t gen = ++s->generation;
    printf("START gen=%u pid=%d fresh_block=%d restored_latched=%u mode=0%o\n", (unsigned)gen, (int)getpid(), fresh,
           (unsigned)restored, (unsigned)(st.st_mode & 0777));

    atomic_store_explicit(&s->latched, 1, memory_order_release);
    printf("LATCH gen=%u latched=%u\n", (unsigned)gen, (unsigned)atomic_load_explicit(&s->latched, memory_order_acquire));

    for (;;) pause();
}
