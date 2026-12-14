/*
 * The stop logic's state block in POSIX shared memory: /samestop-state
 * (/dev/shmem/samestop-state, mode 0600). It survives a kill of the stop logic,
 * so a restarted generation continues the same latch and the same v2 window.
 * Only the operator's reset (removing the object) clears it.
 *
 * One writer (samestop-stoplogic); observers map it read-only. Plain fields are
 * written before `latched` is stored with release order, and readers load
 * `latched` with acquire order first:
 *   latch:  stop_seq -> reason -> latched (release)
 *   frame:  low_since_seq [-> latch] -> last_seq   (a frame counts as evaluated
 *           only once its decision is in the block)
 */
#ifndef SS_STATE_H
#define SS_STATE_H

#include <stdatomic.h>
#include <stdint.h>

#define SS_STATE_SHM     "/samestop-state"
#define SS_STATE_MAGIC   0x53535354u /* "SSST" */
#define SS_STATE_VERSION 1u

struct ss_state {
    uint32_t magic, version, stop_seq, reason, low_since_seq, last_seq, generation;
    _Atomic uint32_t latched;
    char run_id[32];
    char rule[4];
};

/*
 * Opens or creates the block (shm_open O_CREAT|O_RDWR, 0600) and maps it.
 * *created = 1 when the block is new, or held no valid block (wrong size, magic
 * or version) and was initialised to zero; 0 when an existing block was kept.
 * NULL with errno on failure.
 */
struct ss_state *ss_state_open(int *created);

/* Maps an existing valid block read-only (observers). NULL with errno: ENOENT none, EINVAL not valid. */
const struct ss_state *ss_state_open_readonly(void);

void ss_state_close(const struct ss_state *s);

#endif /* SS_STATE_H */
