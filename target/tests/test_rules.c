/*
 * Host unit tests for the stop rules (target/stoplogic/rules.c). Plain assert.
 *
 *   tools/hostcc.sh target/tests/test_rules.c target/stoplogic/rules.c -o build/host/test_rules
 *   build/host/test_rules [sessions_dir]      (run from the repo root)
 *
 * The last test replays both case sessions through the rules the way the target
 * reads them (the latest value of every input when Replay.Seq is written, Seq 0
 * never evaluated), with and without a kill window, and checks the expected stop
 * samples: ramp_sag v1 2010 / v2 none, sustained_low v1 35 / v2 2103.
 */
#undef NDEBUG
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../stoplogic/rules.h"

#define PERIOD_MS 20u
#define HIGH 45.0f
#define LOW 41.9f

typedef int (*rule_fn)(ss_rule_state_t *, const ss_frame_t *, uint32_t);

static int v1(ss_rule_state_t *s, const ss_frame_t *f, uint32_t period_ms)
{
    (void)period_ms;
    return rule_v1_first_sample(s, f);
}

static int v2(ss_rule_state_t *s, const ss_frame_t *f, uint32_t period_ms)
{
    return rule_v2_sustained_2s(s, f, period_ms);
}

static int step(rule_fn rule, ss_rule_state_t *s, uint32_t seq, float volt)
{
    ss_frame_t f = { seq, volt, 0, 0 };
    return rule(s, &f, PERIOD_MS);
}

/* Feeds frames a..b (inclusive) at one voltage; returns the frame that latched (at most one), else 0. */
static uint32_t run(rule_fn rule, ss_rule_state_t *s, uint32_t a, uint32_t b, float volt)
{
    uint32_t hit = 0;
    for (uint32_t q = a; q <= b; q++) {
        if (step(rule, s, q, volt)) {
            assert(hit == 0);
            hit = q;
        }
    }
    return hit;
}

static void test_v1_stops_on_first_low(void)
{
    ss_rule_state_t s = { 0 };
    assert(run(v1, &s, 1, 2008, HIGH) == 0);
    assert(step(v1, &s, 2009, SS_BATTERY_CRITICAL_V) == 0); /* exactly 42.0 V is not low */
    assert(!s.latched && s.low_since_seq == 0 && s.last_seq == 2009);
    assert(step(v1, &s, 2010, 41.9f) == 1);
    assert(s.latched == 1);
    assert(s.stop_seq == 2010);
    assert(s.reason == SS_REASON_BATTERY_CRITICAL);
    assert(s.last_seq == 2010);
}

static void test_v2_ignores_140ms_dip(void)
{
    ss_rule_state_t s = { 0 };
    assert(run(v2, &s, 1, 2009, HIGH) == 0);
    assert(run(v2, &s, 2010, 2016, LOW) == 0); /* 7 samples = 140 ms of recorded time */
    assert(s.low_since_seq == 2010 && !s.latched);
    assert(step(v2, &s, 2017, SS_BATTERY_CRITICAL_V) == 0); /* an evaluated sample >= 42.0 V closes the window */
    assert(s.low_since_seq == 0);
    assert(run(v2, &s, 2018, 4499, HIGH) == 0);
    assert(!s.latched && s.stop_seq == 0 && s.reason == SS_REASON_NONE);
}

static void test_v2_stops_after_2s(void)
{
    ss_rule_state_t s = { 0 };
    assert(run(v2, &s, 1, 2002, HIGH) == 0);
    assert(run(v2, &s, 2003, 2102, LOW) == 0); /* (2102 - 2003) x 20 = 1980 ms */
    assert(s.low_since_seq == 2003 && !s.latched);
    assert(step(v2, &s, 2103, LOW) == 1); /* (2103 - 2003) x 20 = 2000 ms */
    assert(s.latched == 1 && s.stop_seq == 2103 && s.reason == SS_REASON_BATTERY_CRITICAL);
    assert(run(v2, &s, 2104, 2291, LOW) == 0);
    assert(s.stop_seq == 2103);
}

static void test_v2_gap_does_not_reset(void)
{
    ss_rule_state_t s = { 0 };
    assert(run(v2, &s, 1, 2002, HIGH) == 0);
    assert(run(v2, &s, 2003, 2050, LOW) == 0);
    /* frames 2051..2060 are never evaluated (killed, restarted, or a skipped frame) */
    assert(run(v2, &s, 2061, 2200, LOW) == 2103);
    assert(s.stop_seq == 2103 && s.low_since_seq == 2003);

    /* a gap that covers the decision frame: the first evaluated low frame after it stops */
    ss_rule_state_t g = { 0 };
    assert(run(v2, &g, 2003, 2090, LOW) == 0);
    assert(run(v2, &g, 2111, 2200, LOW) == 2111);
}

static void test_no_decision_on_seq_zero_or_snapshot(void)
{
    rule_fn rules[2] = { v1, v2 };
    for (int i = 0; i < 2; i++) {
        /* Seq 0 = prelude, before the recording's first frame: never a decision, whatever the inputs hold */
        ss_rule_state_t s = { 0 }, before = s;
        ss_frame_t zero = { 0, 0.0f, 0, 0 };
        assert(rules[i](&s, &zero, PERIOD_MS) == 0);
        assert(memcmp(&s, &before, sizeof s) == 0);
        ss_frame_t zero_estop = { 0, 0.0f, 1, 1 };
        assert(rules[i](&s, &zero_estop, PERIOD_MS) == 0);
        assert(memcmp(&s, &before, sizeof s) == 0);

        /* a frame that is not newer than the last one behind us (the snapshot at open) */
        s.last_seq = 1500;
        before = s;
        ss_frame_t snap = { 1500, 0.0f, 1, 1 };
        assert(rules[i](&s, &snap, PERIOD_MS) == 0);
        assert(memcmp(&s, &before, sizeof s) == 0);
        snap.seq = 1499;
        assert(rules[i](&s, &snap, PERIOD_MS) == 0);
        assert(memcmp(&s, &before, sizeof s) == 0);

        /* the next new frame is evaluated */
        ss_frame_t next = { 1501, 0.0f, 0, 0 };
        assert(rules[i](&s, &next, PERIOD_MS) == (i == 0 ? 1 : 0));
        assert(s.last_seq == 1501 && s.low_since_seq == 1501);
    }
}

static void test_estop_immediate_both(void)
{
    rule_fn rules[2] = { v1, v2 };
    for (int i = 0; i < 2; i++) {
        ss_rule_state_t s = { 0 };
        assert(run(rules[i], &s, 1, 99, HIGH) == 0);
        ss_frame_t estop = { 100, HIGH, 1, 0 };
        assert(rules[i](&s, &estop, PERIOD_MS) == 1);
        assert(s.latched && s.stop_seq == 100 && s.reason == SS_REASON_ESTOP);

        ss_rule_state_t p = { 0 };
        ss_frame_t field = { 200, HIGH, 0, 1 };
        assert(rules[i](&p, &field, PERIOD_MS) == 1);
        assert(p.latched && p.stop_seq == 200 && p.reason == SS_REASON_PROTECTIVE_FIELD);
    }
    /* v2 inside an open under-voltage window: ESTOP does not wait for the window */
    ss_rule_state_t w = { 0 };
    assert(run(v2, &w, 2003, 2010, LOW) == 0);
    ss_frame_t estop = { 2011, LOW, 1, 0 };
    assert(v2(&w, &estop, PERIOD_MS) == 1);
    assert(w.stop_seq == 2011 && w.reason == SS_REASON_ESTOP);
}

static void test_latch_never_clears(void)
{
    rule_fn rules[2] = { v1, v2 };
    for (int i = 0; i < 2; i++) {
        ss_rule_state_t s = { 0 };
        ss_frame_t first = { 2010, LOW, i == 1, 0 }; /* v1: battery; v2: ESTOP */
        assert(rules[i](&s, &first, PERIOD_MS) == 1);
        ss_rule_state_t latched = s;
        assert(run(rules[i], &s, 2011, 2600, HIGH) == 0);
        assert(run(rules[i], &s, 2601, 2900, LOW) == 0);
        ss_frame_t estop = { 2901, HIGH, 1, 1 };
        assert(rules[i](&s, &estop, PERIOD_MS) == 0);
        assert(s.latched == 1);
        assert(s.stop_seq == latched.stop_seq && s.reason == latched.reason);
        assert(s.low_since_seq == latched.low_since_seq);

        /* a restarted service restores the latch from the state block: still latched */
        ss_rule_state_t r = { 2010, SS_REASON_BATTERY_CRITICAL, 2010, 2500, 1 };
        assert(run(rules[i], &r, 2531, 4499, HIGH) == 0);
        assert(r.latched == 1 && r.stop_seq == 2010 && r.reason == SS_REASON_BATTERY_CRITICAL);
    }
}

/* ---- frame accounting (diagnostics tripwire) --------------------------- */

static void test_tail_gap_reported(void)
{
    ss_span_t g;
    /* generation 2 comes back after the replay ended: no frame left to handle, the tail is reported once */
    ss_rule_state_t r = { 0, SS_REASON_NONE, 0, 1499, 0 };
    uint32_t covered = ss_account_start(&r, 0);
    assert(covered == 1499);
    assert(ss_account_tail(&covered, 4499, &g) == 1);
    assert(g.from == 1500 && g.to == 4499 && covered == 4499);
    assert(ss_account_tail(&covered, 4499, &g) == 0);
    assert(ss_account_tail(&covered, 4000, &g) == 0 && covered == 4499); /* never goes back */

    /* frames handled one by one report nothing; a skipped stretch before a handled frame is reported */
    covered = 0;
    assert(ss_account_frame(&covered, 1, &g) == 0 && covered == 1);
    assert(ss_account_frame(&covered, 2, &g) == 0 && covered == 2);
    assert(ss_account_frame(&covered, 7, &g) == 1);
    assert(g.from == 3 && g.to == 6 && covered == 7);
    /* the stretch after the last handled frame, at a poll timeout or at END */
    assert(ss_account_tail(&covered, 9, &g) == 1);
    assert(g.from == 8 && g.to == 9 && covered == 9);

    /* restart mid-replay: one span from the previous generation's last frame to the first new one */
    covered = ss_account_start(&r, 0);
    assert(ss_account_frame(&covered, 1531, &g) == 1);
    assert(g.from == 1500 && g.to == 1530 && covered == 1531);

    /* a fresh block starts from 0, whatever a state says */
    assert(ss_account_start(&r, 1) == 0);
}

static void test_latched_restore_covers_stop_seq(void)
{
    ss_span_t g;
    /* killed after the latch was stored, before last_seq: the decision frame counts as evaluated */
    ss_rule_state_t r = { 2010, SS_REASON_BATTERY_CRITICAL, 2010, 2009, 1 };
    uint32_t covered = ss_account_start(&r, 0);
    assert(covered == 2010);
    assert(ss_account_frame(&covered, 2531, &g) == 1);
    assert(g.from == 2011 && g.to == 2530);

    /* latched long before the kill: last_seq is ahead of stop_seq */
    ss_rule_state_t later = { 2010, SS_REASON_BATTERY_CRITICAL, 2010, 2499, 1 };
    assert(ss_account_start(&later, 0) == 2499);

    /* not latched: a stop_seq without the latch was never a decision */
    ss_rule_state_t torn = { 2060, SS_REASON_BATTERY_CRITICAL, 2003, 2049, 0 };
    assert(ss_account_start(&torn, 0) == 2049);
}

/* ---- session replays ---------------------------------------------------- */

typedef struct {
    uint32_t v1, v2; /* frame that latched, 0 = no stop */
} stops_t;

/* Parses one JSONL event {"path": "...", "value": ..., "ts": ...}; 0 on success. */
static int parse_event(const char *line, char *path, size_t n, const char **value)
{
    const char *p = strstr(line, "\"path\": \"");
    const char *v = strstr(line, "\"value\": ");
    if (p == NULL || v == NULL) return -1;
    p += strlen("\"path\": \"");
    const char *e = strchr(p, '"');
    if (e == NULL || (size_t)(e - p) >= n) return -1;
    memcpy(path, p, (size_t)(e - p));
    path[e - p] = '\0';
    *value = v + strlen("\"value\": ");
    return 0;
}

/*
 * Replays one session through both rules. Frames kill_from..kill_to are not evaluated
 * (a kill window); the rule state carries over the window, as it does through the shm block.
 */
static stops_t replay(const char *file, uint32_t kill_from, uint32_t kill_to)
{
    FILE *f = fopen(file, "r");
    if (f == NULL) {
        fprintf(stderr, "cannot open %s (run from the repo root or pass the sessions dir)\n", file);
        exit(1);
    }
    ss_rule_state_t s1 = { 0 }, s2 = { 0 };
    stops_t out = { 0, 0 };
    float volt = 0.0f; /* set by the prelude before any frame is evaluated */
    int estop = 0, field = 0;
    uint32_t period = 0, frames = 0;
    char line[8192], path[128];
    while (fgets(line, sizeof line, f) != NULL) {
        const char *val;
        assert(parse_event(line, path, sizeof path, &val) == 0);
        if (strcmp(path, "Robot.Battery.Voltage") == 0) volt = (float)strtod(val, NULL);
        else if (strcmp(path, "Robot.Safety.EStopPressed") == 0) estop = strncmp(val, "true", 4) == 0;
        else if (strcmp(path, "Robot.Safety.ProtectiveFieldViolated") == 0) field = strncmp(val, "true", 4) == 0;
        else if (strcmp(path, "Robot.Replay.FramePeriodMs") == 0) period = (uint32_t)strtoul(val, NULL, 10);
        else if (strcmp(path, "Robot.Replay.Seq") == 0) {
            uint32_t seq = (uint32_t)strtoul(val, NULL, 10);
            if (seq >= kill_from && seq <= kill_to) continue;
            ss_frame_t fr = { seq, volt, estop, field };
            if (rule_v1_first_sample(&s1, &fr)) {
                assert(out.v1 == 0);
                out.v1 = seq;
            }
            if (rule_v2_sustained_2s(&s2, &fr, period)) {
                assert(out.v2 == 0);
                out.v2 = seq;
            }
            frames++;
        }
    }
    fclose(f);
    assert(period == PERIOD_MS);
    assert(frames > 4000);
    return out;
}

static void test_sessions_match_expected(const char *dir)
{
    char ramp[512], sus[512];
    snprintf(ramp, sizeof ramp, "%s/ramp_sag.jsonl", dir);
    snprintf(sus, sizeof sus, "%s/sustained_low.jsonl", dir);
    const uint32_t none = UINT32_MAX; /* no kill window */

    stops_t r = replay(ramp, none, none);
    assert(r.v1 == 2010 && r.v2 == 0);
    stops_t s = replay(sus, none, none);
    assert(s.v1 == 35 && s.v2 == 2103);

    /* kill at 1500: the new generation picks up some frames later, same stops */
    r = replay(ramp, 1500, 1530);
    assert(r.v1 == 2010 && r.v2 == 0);
    s = replay(sus, 1500, 1530);
    assert(s.v1 == 35 && s.v2 == 2103);

    /* kill at 2500, after the latch: the latch survives, no second stop */
    r = replay(ramp, 2500, 2530);
    assert(r.v1 == 2010 && r.v2 == 0);

    /* kill at 2050, inside the v2 window: the window survives, still 2103 */
    s = replay(sus, 2050, 2080);
    assert(s.v2 == 2103);
}

#define RUN(t)                                                                                                         \
    do {                                                                                                               \
        t;                                                                                                             \
        printf("ok   %s\n", #t);                                                                                       \
        passed++;                                                                                                      \
    } while (0)

int main(int argc, char **argv)
{
    const char *sessions = argc > 1 ? argv[1] : "cases/SS-0001-ramp-sag/sessions";
    int passed = 0;
    RUN(test_v1_stops_on_first_low());
    RUN(test_v2_ignores_140ms_dip());
    RUN(test_v2_stops_after_2s());
    RUN(test_v2_gap_does_not_reset());
    RUN(test_no_decision_on_seq_zero_or_snapshot());
    RUN(test_estop_immediate_both());
    RUN(test_latch_never_clears());
    RUN(test_tail_gap_reported());
    RUN(test_latched_restore_covers_stop_seq());
    RUN(test_sessions_match_expected(sessions));
    printf("%d tests passed\n", passed);
    return 0;
}
