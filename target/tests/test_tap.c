/*
 * Host unit tests for samestop-sigtap's line filter (target/sigtap/tap.c): signal names
 * for the H line and the change filter behind the V lines. Plain assert.
 *
 *   tools/hostcc.sh target/tests/test_tap.c target/sigtap/tap.c -o build/host/test_tap
 *   build/host/test_tap      (run from the repo root)
 */
#undef NDEBUG
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "../sigtap/tap.h"

static void test_name(void)
{
    char out[64];
    assert(tap_name("Robot/Replay/Seq", out, sizeof out) == 0);
    assert(strcmp(out, "Replay.Seq") == 0);
    assert(tap_name("Robot/Services/StopLogic/Pid", out, sizeof out) == 0);
    assert(strcmp(out, "Services.StopLogic.Pid") == 0);
    assert(tap_name("Other/A/B", out, sizeof out) == 0);
    assert(strcmp(out, "Other.A.B") == 0);
    char small[10];
    assert(tap_name("Robot/Replay/Seq", small, sizeof small) == -1);
    assert(small[0] == '\0');
}

static void test_take_first_then_changes(void)
{
    tap_slot_t s;
    memset(&s, 0, sizeof s);
    assert(tap_take(&s, "48.000000\0", 10) == 1);
    assert(strcmp(s.last, "48.000000") == 0);
    assert(tap_take(&s, "48.000000\0", 10) == 0);
    assert(tap_take(&s, "41.900000", 9) == 1);
    assert(strcmp(s.last, "41.900000") == 0);
}

static void test_take_first_empty(void)
{
    tap_slot_t s;
    memset(&s, 0, sizeof s);
    assert(tap_take(&s, "", 0) == 1);
    assert(strcmp(s.last, "") == 0);
    assert(tap_take(&s, "", 0) == 0);
}

static void test_take_cleans(void)
{
    tap_slot_t s;
    memset(&s, 0, sizeof s);
    assert(tap_take(&s, "IDLE\n\0", 6) == 1);
    assert(strcmp(s.last, "IDLE") == 0);
    assert(tap_take(&s, "a\nb", 3) == 1);
    assert(strcmp(s.last, "a b") == 0);
    assert(tap_take(&s, "a b", 3) == 0);
}

static void test_take_truncates(void)
{
    char raw[300];
    memset(raw, 'x', sizeof raw);
    tap_slot_t s;
    memset(&s, 0, sizeof s);
    assert(tap_take(&s, raw, sizeof raw) == 1);
    assert(strlen(s.last) == 255);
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
    RUN(test_name());
    RUN(test_take_first_then_changes());
    RUN(test_take_first_empty());
    RUN(test_take_cleans());
    RUN(test_take_truncates());
    printf("%d tests passed\n", passed);
    return 0;
}
