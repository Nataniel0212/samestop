/*
 * Speed limits of samestop-limiter. See limits.h.
 */
#include "limits.h"

#include <math.h>

/* limit by field set; index 0 and every set past the table are unknown */
static const int32_t limit_by_set[] = { [1] = SS_LIMIT_FS1_MM_S, [2] = SS_LIMIT_FS2_MM_S, [3] = SS_LIMIT_FS3_MM_S };
#define N_SETS (sizeof limit_by_set / sizeof limit_by_set[0])

int32_t limit_for(uint8_t field_set, int warning)
{
    if (warning || field_set == 0 || field_set >= N_SETS) return SS_LIMIT_WARN_MM_S;
    return limit_by_set[field_set];
}

int32_t target_for(float cmd_m_s, int32_t limit_mm_s)
{
    if (!isfinite(cmd_m_s)) return 0;
    /* the bounds first: rounding a value outside int32 range to an integer is undefined */
    double mm = (double)cmd_m_s * 1000.0;
    if (mm >= (double)limit_mm_s) return limit_mm_s;
    if (mm <= (double)SS_REVERSE_MIN_MM_S) return SS_REVERSE_MIN_MM_S;
    return (int32_t)lround(mm); /* half away from zero; inside the bounds, so it stays inside them */
}
