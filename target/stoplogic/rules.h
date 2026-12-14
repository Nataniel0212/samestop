/*
 * Stop rules of samestop-stoplogic. Pure C (no QNX headers): built into the
 * target binary with qcc and into the host unit tests with gcc.
 *
 * A rule sees one replayed frame at a time and decides only on the frame's
 * Replay.Seq and the recorded time Seq x FramePeriodMs - never on a wall clock.
 *
 *   v1 (as shipped): BATTERY_CRITICAL on the FIRST evaluated sample below 42.0 V.
 *   v2 (the fix):    BATTERY_CRITICAL once the voltage has been below 42.0 V for
 *                    2.0 s of recorded time: (seq - low_since_seq) x period_ms >= 2000.
 *   Both:            ESTOP and PROTECTIVE_FIELD stop on the frame they appear in.
 *
 * Shared by both rules:
 *   - A frame with seq == 0 (the prelude, before the recording's first frame) is never
 *     evaluated, and neither is a frame that is not newer than last_seq.
 *   - The under-voltage window (low_since_seq, 0 = closed) opens on the first
 *     evaluated sample below 42.0 V and closes only on an evaluated sample >= 42.0 V.
 *     Frames that were never evaluated (a gap) leave it open: a gap errs towards stopping.
 *   - Once latched, nothing unlatches: stop_seq, reason and low_since_seq are frozen.
 *     Only the operator's reset (a new state block) clears a stop.
 *
 * The caller keeps the state across process restarts (shm block), so a restarted
 * service continues the same window and keeps the same latch.
 */
#ifndef SS_RULES_H
#define SS_RULES_H

#include <stdint.h>

#include "../common/ss_msg.h" /* SS_REASON_* */

#define SS_BATTERY_CRITICAL_V 42.0f /* below this a sample counts as low */
#define SS_V2_HOLD_MS         2000u /* v2: recorded time the voltage must stay low */

typedef struct {
    uint32_t stop_seq, reason, low_since_seq, last_seq;
    uint32_t latched;
} ss_rule_state_t;

typedef struct {
    uint32_t seq;
    float voltage;
    int estop, protective;
} ss_frame_t;

/* Both return 1 when this frame latches a stop (stop_seq and reason are set), else 0. */
int rule_v1_first_sample(ss_rule_state_t *s, const ss_frame_t *f);
int rule_v2_sustained_2s(ss_rule_state_t *s, const ss_frame_t *f, uint32_t period_ms);

/*
 * Frame accounting for the diagnostics tripwire. `covered` is the newest frame
 * up to which every frame was either evaluated or reported as not evaluated
 * (NOEVAL / INCONSISTENT). Each function returns 1 and fills *gap when a span of
 * frames nobody evaluated must be reported now, else 0; `covered` never goes back.
 */
typedef struct {
    uint32_t from, to; /* inclusive */
} ss_span_t;

/* `covered` for a new generation: 0 for a fresh block, else the restored last_seq,
 * or stop_seq if that is newer and the stop is latched (the decision frame was evaluated). */
uint32_t ss_account_start(const ss_rule_state_t *restored, int fresh_block);
/* Frame `seq` is being handled (evaluated, or reported on its own line): span covered+1 .. seq-1. */
int ss_account_frame(uint32_t *covered, uint32_t seq, ss_span_t *gap);
/* Frames up to `seen` will not be handled by this generation (snapshot, poll timeout, END): span covered+1 .. seen. */
int ss_account_tail(uint32_t *covered, uint32_t seen, ss_span_t *gap);

#endif /* SS_RULES_H */
