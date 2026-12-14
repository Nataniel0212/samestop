/*
 * Host unit tests for the limiter's speed limits (target/limiter/limits.c). Plain assert.
 *
 *   tools/hostcc.sh target/tests/test_limits.c target/limiter/limits.c -o build/host/test_limits -lm
 *   build/host/test_limits      (run from the repo root)
 */
#undef NDEBUG
#include <assert.h>
#include <math.h>
#include <stdio.h>

#include "../limiter/limits.h"

static void test_limit_table(void)
{
    assert(SS_LIMIT_FS1_MM_S == 1500);
    assert(SS_LIMIT_FS2_MM_S == 1000);
    assert(SS_LIMIT_FS3_MM_S == 500);
    assert(SS_LIMIT_WARN_MM_S == 300);
    assert(SS_REVERSE_MIN_MM_S == -300);
    assert(limit_for(1, 0) == 1500);
    assert(limit_for(2, 0) == 1000);
    assert(limit_for(3, 0) == 500);
}

static void test_warning_wins(void)
{
    assert(limit_for(1, 1) == 300);
    assert(limit_for(2, 1) == 300);
    assert(limit_for(3, 1) == 300);
    assert(limit_for(0, 1) == 300);
}

static void test_unknown_field_set_is_safest(void)
{
    assert(limit_for(0, 0) == 300);
    assert(limit_for(4, 0) == 300);
    assert(limit_for(255, 0) == 300);
}

static void test_target_clamps_forward(void)
{
    assert(target_for(1.2f, 1500) == 1200);
    assert(target_for(1.2f, 1000) == 1000);
    assert(target_for(1.2f, 500) == 500);
    assert(target_for(0.8f, 300) == 300);
    assert(target_for(0.0f, 1500) == 0);
    assert(target_for(0.2994f, 1500) == 299);
    assert(target_for(2.0f, 1500) == 1500);
}

static void test_target_clamps_reverse(void)
{
    assert(target_for(-0.4f, 1500) == -300);
    assert(target_for(-0.2f, 1500) == -200);
    assert(target_for(-0.3f, 1500) == -300);
    assert(target_for(-2.0f, 500) == -300);
}

static void test_target_non_finite_is_zero(void)
{
    assert(target_for(NAN, 1500) == 0);
    assert(target_for(INFINITY, 1500) == 0);
    assert(target_for(-INFINITY, 1500) == 0);
}

static void test_target_huge_values_clamp(void)
{
    assert(target_for(1e30f, 1500) == 1500);
    assert(target_for(-1e30f, 1500) == -300);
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
    RUN(test_limit_table());
    RUN(test_warning_wins());
    RUN(test_unknown_field_set_is_safest());
    RUN(test_target_clamps_forward());
    RUN(test_target_clamps_reverse());
    RUN(test_target_non_finite_is_zero());
    RUN(test_target_huge_values_clamp());
    printf("%d tests passed\n", passed);
    return 0;
}
