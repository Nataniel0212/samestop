/*
 * The stop logic's state block in /dev/shmem. See ss_state.h.
 */
#include "ss_state.h"

#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include <unistd.h>
#include <sys/mman.h>
#include <sys/stat.h>

static int is_valid(const struct ss_state *s)
{
    return s->magic == SS_STATE_MAGIC && s->version == SS_STATE_VERSION;
}

struct ss_state *ss_state_open(int *created)
{
    int fd = shm_open(SS_STATE_SHM, O_CREAT | O_RDWR, 0600);
    if (fd == -1) return NULL;
    struct stat st;
    if (fstat(fd, &st) == -1) goto fail;
    int fresh = st.st_size < (off_t)sizeof(struct ss_state);
    if (fresh && ftruncate(fd, sizeof(struct ss_state)) == -1) goto fail; /* new pages are zero-filled */
    struct ss_state *s = mmap(NULL, sizeof *s, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (s == MAP_FAILED) goto fail;
    close(fd);

    if (fresh || !is_valid(s)) {
        fresh = 1;
        s->magic = 0; /* invalid until fully initialised */
        atomic_thread_fence(memory_order_release);
        s->stop_seq = s->reason = s->low_since_seq = s->last_seq = s->generation = 0;
        atomic_store_explicit(&s->latched, 0, memory_order_relaxed);
        memset(s->run_id, 0, sizeof s->run_id);
        memset(s->rule, 0, sizeof s->rule);
        s->version = SS_STATE_VERSION;
        atomic_thread_fence(memory_order_release);
        s->magic = SS_STATE_MAGIC;
    }
    if (created) *created = fresh;
    return s;

fail:;
    int err = errno;
    close(fd);
    errno = err;
    return NULL;
}

const struct ss_state *ss_state_open_readonly(void)
{
    int fd = shm_open(SS_STATE_SHM, O_RDONLY, 0);
    if (fd == -1) return NULL;
    struct stat st;
    if (fstat(fd, &st) == -1) {
        int err = errno;
        close(fd);
        errno = err;
        return NULL;
    }
    if (st.st_size < (off_t)sizeof(struct ss_state)) {
        close(fd);
        errno = EINVAL;
        return NULL;
    }
    const struct ss_state *s = mmap(NULL, sizeof *s, PROT_READ, MAP_SHARED, fd, 0);
    close(fd);
    if (s == MAP_FAILED) return NULL;
    if (!is_valid(s)) {
        ss_state_close(s);
        errno = EINVAL;
        return NULL;
    }
    return s;
}

void ss_state_close(const struct ss_state *s)
{
    if (s != NULL) munmap((void *)s, sizeof *s);
}
