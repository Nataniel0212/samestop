/*
 * The drive model of samestop-drive: pure C11 (no QNX headers, no libm), so the
 * host tests build it too (target/tests/test_drive.c).
 *
 * States (ss_msg.h SS_DRIVE_*), derived with the precedence STOPPED > HOLD > IDLE > DRIVE:
 *   STOPPED  a SAFETY with any state but RUN arrived; the drive's own latch, only a
 *            process restart (drive_init) clears it
 *   HOLD     the stop logic's connection went away, or SS_DEADMAN_TICKS ticks passed
 *            without a SAFETY once one had arrived; cleared only by a SAFETY RUN
 *   IDLE     no SAFETY yet, no CMD yet, or SS_IDLE_TICKS ticks without a CMD
 *   DRIVE    otherwise: a fresh SAFETY RUN and a fresh CMD
 * Every entry point stores the derived state in d->state and returns it.
 *
 * One tick (drive_step) ages both inputs, applies the deadman, ramps the speed
 * toward the target (target_mm_s in DRIVE, 0 otherwise: SS_ACCEL_M_S2 while it
 * speeds up in the same direction, SS_BRAKE_M_S2 otherwise) and integrates the
 * signed distance.
 *
 * The publish thread reads {state, speed, distance} through a seqlock
 * (ss_drive_pub_t) that only the tick writes.
 */
#ifndef DRIVE_MODEL_H
#define DRIVE_MODEL_H

#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>

#include "../common/ss_msg.h"

#define SS_TICK_NS       20000000L /* 50 Hz */
#define SS_DEADMAN_TICKS 10
#define SS_IDLE_TICKS    25
#define SS_ACCEL_M_S2    0.8
#define SS_BRAKE_M_S2    2.5
#define SS_SPEED_EPS     1e-9 /* |v| below this after a ramp step is exactly 0.0 (zero crossing without float residue) */
#define SS_PUB_TRIES     64

typedef struct {
    int32_t state;
    int safety_seen, stop_latched, hold, cmd_seen;
    uint32_t safety_age, cmd_age; /* ticks since last SAFETY / CMD, saturating */
    int32_t target_mm_s;
    uint32_t last_seq;
    double speed_m_s, distance_m;
} ss_drive_t;

void    drive_init(ss_drive_t *d);                                    /* IDLE, all zero */
int32_t drive_on_safety(ss_drive_t *d, uint16_t state, uint32_t seq); /* returns the new state */
int32_t drive_on_cmd(ss_drive_t *d, int32_t target_mm_s);
int32_t drive_on_disconnect(ss_drive_t *d);                           /* the stoplogic's connection went away */
int32_t drive_step(ss_drive_t *d);                                    /* one tick: ages++, deadman/idle, ramp, integrate */

typedef struct {
    int32_t state;
    double speed_m_s, distance_m;
} ss_drive_snap_t;

typedef struct {
    _Atomic uint32_t seq; /* odd while a write is in progress */
    _Atomic int32_t state;
    _Atomic uint64_t speed_bits, distance_bits; /* the doubles' bytes */
} ss_drive_pub_t;

void drive_pub_init(ss_drive_pub_t *p);                       /* seq 0, IDLE, 0.0, 0.0 */
void drive_pub_write(ss_drive_pub_t *p, const ss_drive_t *d); /* single writer: the tick */
int  drive_pub_read(ss_drive_pub_t *p, ss_drive_snap_t *out); /* 0, or -1 after SS_PUB_TRIES torn tries */

/*
 * The drive.log STATE line for a transition, without '\n':
 *   STATE from=<F> to=<T> seq=<s> cause=<c>      neither side HOLD
 *   STATE from=<F> to=HOLD cause=<c>             entering HOLD (no seq)
 *   STATE from=HOLD to=<T> cause=<c> gen=<g>     leaving HOLD (no seq)
 * Returns its length (> 0), 0 if from == to (no line), -1 if it does not fit in n bytes.
 */
int drive_state_line(char *buf, size_t n, int32_t from, int32_t to, const char *cause, uint32_t seq, uint32_t gen);

#endif /* DRIVE_MODEL_H */
