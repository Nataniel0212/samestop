/*
 * Speed limits of samestop-limiter. Pure C (no QNX headers): the host tests build
 * it too (target/tests/test_limits.c).
 *
 * The name shadows the C header <limits.h>: include it only as "limits.h" from
 * target/limiter/ or as "../limiter/limits.h", and never put target/limiter on
 * the include path.
 *
 * The limit follows the field set the recording reports (Robot/Safety/FieldSet);
 * a violated warning field wins over every set, and a set outside 1..3 gets the
 * lowest limit. The target is the recorded speed command (m/s) in mm/s, clamped to
 * [SS_REVERSE_MIN_MM_S, limit]. Speeds are integer mm/s, as the CMD message carries
 * them (ss_cmd_t.target_mm_s).
 */
#ifndef SS_LIMITER_LIMITS_H
#define SS_LIMITER_LIMITS_H

#include <stdint.h>

#define SS_LIMIT_FS1_MM_S   1500
#define SS_LIMIT_FS2_MM_S   1000
#define SS_LIMIT_FS3_MM_S   500
#define SS_LIMIT_WARN_MM_S  300
#define SS_REVERSE_MIN_MM_S (-300)

int32_t limit_for(uint8_t field_set, int warning);    /* warning -> 300; 1/2/3 -> 1500/1000/500; any other set -> 300 */
int32_t target_for(float cmd_m_s, int32_t limit_mm_s); /* clamp(round(cmd*1000), -300, limit); NaN/Inf -> 0 */

#endif /* SS_LIMITER_LIMITS_H */
