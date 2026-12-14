/*
 * Stop rules of samestop-stoplogic: v1 as shipped, v2 the fix. See rules.h for
 * the semantics both share. Pure C, no QNX headers.
 */
#include "rules.h"

/* Seq 0 (prelude) is never a decision, and no frame is evaluated twice. */
static int is_new_frame(const ss_rule_state_t *s, const ss_frame_t *f)
{
    return f->seq != 0 && f->seq > s->last_seq;
}

static int latch(ss_rule_state_t *s, uint32_t seq, uint32_t reason)
{
    s->stop_seq = seq;
    s->reason = reason;
    s->latched = 1;
    return 1;
}

/* ESTOP and the scanner's protective field stop at once, in every rule version. */
static int immediate_stop(ss_rule_state_t *s, const ss_frame_t *f)
{
    if (f->estop) return latch(s, f->seq, SS_REASON_ESTOP);
    if (f->protective) return latch(s, f->seq, SS_REASON_PROTECTIVE_FIELD);
    return 0;
}

/*
 * Tracks the under-voltage window and returns 1 when this sample is low.
 * Only a sample >= 42.0 V closes the window; a sample that is neither low nor
 * >= 42.0 V (NaN) leaves it as it is, like a frame that was never evaluated.
 */
static int battery_low(ss_rule_state_t *s, const ss_frame_t *f)
{
    if (f->voltage < SS_BATTERY_CRITICAL_V) {
        if (s->low_since_seq == 0) s->low_since_seq = f->seq;
        return 1;
    }
    if (f->voltage >= SS_BATTERY_CRITICAL_V) s->low_since_seq = 0;
    return 0;
}

/* v1, as shipped: the first low sample stops the robot. */
int rule_v1_first_sample(ss_rule_state_t *s, const ss_frame_t *f)
{
    if (!is_new_frame(s, f)) return 0;
    s->last_seq = f->seq;
    if (s->latched) return 0;
    if (immediate_stop(s, f)) return 1;
    if (battery_low(s, f)) return latch(s, f->seq, SS_REASON_BATTERY_CRITICAL);
    return 0;
}

/* v2, the fix: stop once the voltage has been low for 2.0 s of recorded time. */
int rule_v2_sustained_2s(ss_rule_state_t *s, const ss_frame_t *f, uint32_t period_ms)
{
    if (!is_new_frame(s, f)) return 0;
    s->last_seq = f->seq;
    if (s->latched) return 0;
    if (immediate_stop(s, f)) return 1;
    if (battery_low(s, f)) {
        uint32_t low_frames = f->seq >= s->low_since_seq ? f->seq - s->low_since_seq : 0;
        uint64_t low_ms = (uint64_t)low_frames * period_ms;
        if (low_ms >= SS_V2_HOLD_MS) return latch(s, f->seq, SS_REASON_BATTERY_CRITICAL);
    }
    return 0;
}

/* ---- frame accounting for the diagnostics tripwire (see rules.h) ---- */

uint32_t ss_account_start(const ss_rule_state_t *restored, int fresh_block)
{
    if (fresh_block) return 0;
    uint32_t covered = restored->last_seq;
    if (restored->latched && restored->stop_seq > covered) covered = restored->stop_seq;
    return covered;
}

int ss_account_frame(uint32_t *covered, uint32_t seq, ss_span_t *gap)
{
    int found = seq > 0 && seq - 1 > *covered;
    if (found) {
        gap->from = *covered + 1;
        gap->to = seq - 1;
    }
    if (seq > *covered) *covered = seq;
    return found;
}

int ss_account_tail(uint32_t *covered, uint32_t seen, ss_span_t *gap)
{
    if (seen <= *covered) return 0;
    gap->from = *covered + 1;
    gap->to = seen;
    *covered = seen;
    return 1;
}
