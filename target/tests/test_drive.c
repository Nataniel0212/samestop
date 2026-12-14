/*
 * Host unit tests for the drive model (target/drive/drive_model.c): the state
 * machine (IDLE / DRIVE / STOPPED / HOLD), the deadman and idle ticks, the speed
 * ramp, the distance integral, the drive.log STATE lines and the seqlock mirror
 * the publish thread reads. Plain assert.
 *
 *   tools/hostcc.sh -pthread target/tests/test_drive.c target/drive/drive_model.c -o build/host/test_drive
 *   build/host/test_drive
 */
#undef NDEBUG
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "../drive/drive_model.h"

static int near(double a, double b)
{
    double d = a - b;
    return (d < 0 ? -d : d) < 1e-9;
}

/* One frame of a running stack: a fresh SAFETY RUN and a fresh CMD, then one tick. */
static int32_t feed(ss_drive_t *d, uint32_t seq, int32_t mm)
{
    drive_on_safety(d, SS_SAFETY_RUN, seq);
    drive_on_cmd(d, mm);
    return drive_step(d);
}

static void test_idle_until_safety_and_cmd(void)
{
    ss_drive_t d;
    drive_init(&d);
    assert(d.state == SS_DRIVE_IDLE);
    assert(d.speed_m_s == 0.0 && d.distance_m == 0.0);
    assert(drive_on_cmd(&d, 500) == SS_DRIVE_IDLE);
    assert(drive_step(&d) == SS_DRIVE_IDLE);
    assert(d.speed_m_s == 0.0);
    assert(drive_on_safety(&d, SS_SAFETY_RUN, 1) == SS_DRIVE_DRIVE);
    assert(d.state == SS_DRIVE_DRIVE);

    drive_init(&d);
    assert(drive_on_safety(&d, SS_SAFETY_RUN, 1) == SS_DRIVE_IDLE);
    assert(drive_on_cmd(&d, 500) == SS_DRIVE_DRIVE);
}

static void test_stop_latches_until_restart(void)
{
    ss_drive_t d;
    drive_init(&d);
    for (uint32_t k = 1; k <= 20; k++) assert(feed(&d, k, 500) == SS_DRIVE_DRIVE);
    assert(drive_on_safety(&d, SS_SAFETY_STOP, 2010) == SS_DRIVE_STOPPED);
    assert(d.last_seq == 2010);
    assert(drive_on_safety(&d, SS_SAFETY_RUN, 2011) == SS_DRIVE_STOPPED);
    assert(drive_on_cmd(&d, 500) == SS_DRIVE_STOPPED);
    assert(drive_on_disconnect(&d) == SS_DRIVE_STOPPED);
    for (int i = 0; i < 100; i++) assert(drive_step(&d) == SS_DRIVE_STOPPED);
    assert(d.speed_m_s == 0.0);
    drive_init(&d);
    assert(d.state == SS_DRIVE_IDLE);
}

static void test_unknown_safety_state_stops(void)
{
    ss_drive_t d;
    drive_init(&d);
    assert(drive_on_safety(&d, 7, 5) == SS_DRIVE_STOPPED);
    assert(d.state == SS_DRIVE_STOPPED);
}

static void test_hold_on_disconnect_then_run(void)
{
    ss_drive_t d;
    drive_init(&d);
    for (uint32_t k = 1; k <= 40; k++) feed(&d, k, 500);
    assert(d.speed_m_s == 0.5);
    assert(drive_on_disconnect(&d) == SS_DRIVE_HOLD);
    assert(drive_on_cmd(&d, 500) == SS_DRIVE_HOLD);
    assert(drive_step(&d) == SS_DRIVE_HOLD);
    assert(near(d.speed_m_s, 0.45));
    assert(drive_on_safety(&d, SS_SAFETY_RUN, 1501) == SS_DRIVE_DRIVE);

    drive_init(&d);
    assert(drive_on_safety(&d, SS_SAFETY_RUN, 1) == SS_DRIVE_IDLE);
    assert(drive_on_disconnect(&d) == SS_DRIVE_HOLD);
    assert(drive_on_safety(&d, SS_SAFETY_RUN, 2) == SS_DRIVE_IDLE);
}

static void test_deadman_10_ticks_not_9(void)
{
    ss_drive_t d;
    drive_init(&d);
    drive_on_safety(&d, SS_SAFETY_RUN, 1);
    for (int i = 0; i < 9; i++) {
        drive_on_cmd(&d, 500);
        assert(drive_step(&d) == SS_DRIVE_DRIVE);
    }
    drive_on_cmd(&d, 500);
    assert(drive_step(&d) == SS_DRIVE_HOLD);
    assert(d.hold == 1);
    assert(drive_on_safety(&d, SS_SAFETY_RUN, 2) == SS_DRIVE_DRIVE);
}

static void test_hold_then_stop(void)
{
    ss_drive_t d;
    drive_init(&d);
    feed(&d, 1, 500);
    assert(drive_on_disconnect(&d) == SS_DRIVE_HOLD);
    assert(drive_on_safety(&d, SS_SAFETY_STOP, 2010) == SS_DRIVE_STOPPED);
    assert(drive_on_safety(&d, SS_SAFETY_RUN, 2011) == SS_DRIVE_STOPPED);
}

static void test_idle_after_25_ticks_without_cmd(void)
{
    ss_drive_t d;
    drive_init(&d);
    drive_on_cmd(&d, 500);
    for (uint32_t k = 1; k <= 24; k++) {
        drive_on_safety(&d, SS_SAFETY_RUN, k);
        assert(drive_step(&d) == SS_DRIVE_DRIVE);
    }
    drive_on_safety(&d, SS_SAFETY_RUN, 25);
    assert(drive_step(&d) == SS_DRIVE_IDLE);
    assert(drive_on_cmd(&d, 500) == SS_DRIVE_DRIVE);
}

static void test_no_hold_before_first_safety(void)
{
    ss_drive_t d;
    drive_init(&d);
    for (int i = 0; i < 100; i++) assert(drive_step(&d) == SS_DRIVE_IDLE);
    assert(d.hold == 0);
}

static void test_ramp_rates(void)
{
    ss_drive_t d;
    drive_init(&d);
    for (uint32_t k = 1; k <= 32; k++) {
        assert(feed(&d, k, 500) == SS_DRIVE_DRIVE);
        if (k == 1) assert(near(d.speed_m_s, 0.016));
        if (k == 10) assert(near(d.speed_m_s, 0.16));
        if (k < 32) assert(d.speed_m_s < 0.5);
    }
    assert(d.speed_m_s == 0.5);

    double dist0 = d.distance_m;
    assert(drive_on_safety(&d, SS_SAFETY_STOP, 2010) == SS_DRIVE_STOPPED);
    assert(drive_step(&d) == SS_DRIVE_STOPPED);
    assert(near(d.speed_m_s, 0.45));
    for (int i = 1; i < 9; i++) {
        drive_step(&d);
        assert(d.speed_m_s > 0.0);
    }
    drive_step(&d); /* the 10th */
    assert(d.speed_m_s == 0.0);
    assert(near(d.distance_m - dist0, 0.045));
}

static void test_reverse(void)
{
    ss_drive_t d;
    drive_init(&d);
    uint32_t k = 1;
    for (; k <= 40; k++) feed(&d, k, 500);
    assert(d.speed_m_s == 0.5);

    double prev = d.speed_m_s;
    for (int tick = 1; tick <= 10; tick++) {
        assert(feed(&d, k++, -300) == SS_DRIVE_DRIVE);
        assert(near(prev - d.speed_m_s, 0.05));
        prev = d.speed_m_s;
    }
    assert(d.speed_m_s == 0.0);

    double dist = d.distance_m;
    for (int tick = 11; tick <= 29; tick++) {
        feed(&d, k++, -300);
        if (tick == 11) assert(near(d.speed_m_s, -0.016));
        if (tick == 28) assert(near(d.speed_m_s, -0.288));
        assert(d.distance_m < dist);
        dist = d.distance_m;
    }
    assert(d.speed_m_s == -0.3);
}

static void test_distance_integral(void)
{
    ss_drive_t d;
    drive_init(&d);
    uint32_t k = 1;
    for (; k <= 32; k++) feed(&d, k, 500);
    assert(near(d.distance_m, 0.16872));
    for (int i = 0; i < 50; i++) feed(&d, k++, 500);
    assert(near(d.distance_m, 0.66872));
}

static void test_ages_saturate(void)
{
    ss_drive_t d;
    drive_init(&d);
    d.safety_seen = 1;
    d.safety_age = UINT32_MAX - 1;
    d.cmd_age = UINT32_MAX - 1;
    drive_step(&d);
    drive_step(&d);
    assert(d.safety_age == UINT32_MAX);
    assert(d.cmd_age == UINT32_MAX);
}

static void expect_line(int32_t from, int32_t to, const char *cause, uint32_t seq, uint32_t gen, const char *want)
{
    char buf[128];
    int n = drive_state_line(buf, sizeof buf, from, to, cause, seq, gen);
    assert(n > 0);
    assert((size_t)n == strlen(want));
    assert(strcmp(buf, want) == 0);
}

static void test_state_lines_m9(void)
{
    expect_line(SS_DRIVE_IDLE, SS_DRIVE_STOPPED, "safety_stop", 2010, 2,
                "STATE from=IDLE to=STOPPED seq=2010 cause=safety_stop");
    expect_line(SS_DRIVE_IDLE, SS_DRIVE_HOLD, "disconnect", 1500, 1, "STATE from=IDLE to=HOLD cause=disconnect");
    expect_line(SS_DRIVE_DRIVE, SS_DRIVE_HOLD, "deadman", 7, 1, "STATE from=DRIVE to=HOLD cause=deadman");
    expect_line(SS_DRIVE_HOLD, SS_DRIVE_IDLE, "safety_run", 1500, 2, "STATE from=HOLD to=IDLE cause=safety_run gen=2");
    expect_line(SS_DRIVE_HOLD, SS_DRIVE_STOPPED, "safety_stop", 2010, 2,
                "STATE from=HOLD to=STOPPED cause=safety_stop gen=2");

    char buf[128];
    assert(drive_state_line(buf, sizeof buf, SS_DRIVE_DRIVE, SS_DRIVE_DRIVE, "cmd", 1, 1) == 0);
    assert(drive_state_line(buf, sizeof buf, SS_DRIVE_HOLD, SS_DRIVE_HOLD, "deadman", 1, 1) == 0);
    char small[8];
    assert(drive_state_line(small, sizeof small, SS_DRIVE_IDLE, SS_DRIVE_HOLD, "disconnect", 1, 1) == -1);
}

static void test_pub_roundtrip_and_torn(void)
{
    ss_drive_pub_t p;
    ss_drive_snap_t s;
    drive_pub_init(&p);
    assert(drive_pub_read(&p, &s) == 0);
    assert(s.state == SS_DRIVE_IDLE && s.speed_m_s == 0.0 && s.distance_m == 0.0);

    ss_drive_t d;
    drive_init(&d);
    d.state = SS_DRIVE_HOLD;
    d.speed_m_s = 0.45;
    d.distance_m = -1.25;
    drive_pub_write(&p, &d);
    assert(drive_pub_read(&p, &s) == 0);
    assert(s.state == SS_DRIVE_HOLD && s.speed_m_s == 0.45 && s.distance_m == -1.25);
    assert(atomic_load(&p.seq) == 2);

    atomic_store(&p.seq, 3); /* a writer that never finishes */
    assert(drive_pub_read(&p, &s) == -1);
}

#define PUB_WRITES     200000
#define PUB_WRITES_MAX (100 * PUB_WRITES) /* bound if no read ever succeeds while the writer writes */

static ss_drive_pub_t shared_pub;
static atomic_int writer_done, reader_running;
static atomic_long reads_while_writing;

/* Writes from the moment the reader is in its loop, at least PUB_WRITES times and until one of its reads succeeded. */
static void *writer(void *arg)
{
    (void)arg;
    ss_drive_t d;
    drive_init(&d);
    while (!atomic_load(&reader_running)) {
    }
    for (int k = 0; k < PUB_WRITES_MAX && (k < PUB_WRITES || atomic_load(&reads_while_writing) == 0); k++) {
        d.state = k % 4;
        d.speed_m_s = (double)k;
        d.distance_m = 2.0 * (double)k;
        drive_pub_write(&shared_pub, &d);
    }
    atomic_store(&writer_done, 1);
    return NULL;
}

static int check_snap(void)
{
    ss_drive_snap_t s;
    if (drive_pub_read(&shared_pub, &s) == -1) return 0;
    assert(s.distance_m == 2.0 * s.speed_m_s);
    assert(s.state == (int)s.speed_m_s % 4);
    return 1;
}

static void test_pub_threads(void)
{
    drive_pub_init(&shared_pub);
    atomic_store(&writer_done, 0);
    atomic_store(&reader_running, 0);
    atomic_store(&reads_while_writing, 0);
    pthread_t th;
    assert(pthread_create(&th, NULL, writer, NULL) == 0);
    atomic_store(&reader_running, 1);
    while (!atomic_load(&writer_done))
        if (check_snap()) atomic_fetch_add(&reads_while_writing, 1);
    assert(pthread_join(th, NULL) == 0);
    assert(atomic_load(&reads_while_writing) >= 1); /* consistent snapshots read while the writer was writing */
    assert(check_snap() == 1);                       /* the writer is done: this one cannot be torn */
}

#define RUN(t)                                                                                                         \
    do {                                                                                                               \
        t;                                                                                                             \
        printf("ok   %s\n", #t);                                                                                       \
        passed++;                                                                                                      \
    } while (0)

int main(void)
{
    int passed = 0;
    RUN(test_idle_until_safety_and_cmd());
    RUN(test_stop_latches_until_restart());
    RUN(test_unknown_safety_state_stops());
    RUN(test_hold_on_disconnect_then_run());
    RUN(test_deadman_10_ticks_not_9());
    RUN(test_hold_then_stop());
    RUN(test_idle_after_25_ticks_without_cmd());
    RUN(test_no_hold_before_first_safety());
    RUN(test_ramp_rates());
    RUN(test_reverse());
    RUN(test_distance_integral());
    RUN(test_ages_saturate());
    RUN(test_state_lines_m9());
    RUN(test_pub_roundtrip_and_torn());
    RUN(test_pub_threads());
    printf("%d tests passed\n", passed);
    return 0;
}
