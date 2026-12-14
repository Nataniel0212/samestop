/*
 * SameStop native messages to samestop-drive (channel "samestop-drive",
 * /dev/name/local/samestop-drive). Plain C: no QNX headers, so the stop rules
 * and their host tests can use the reason codes too.
 *
 * Two independent senders, one receiver:
 *   samestop-stoplogic -> SS_MSG_SAFETY, every evaluated frame and every poll timeout (heartbeat)
 *   samestop-limiter   -> SS_MSG_CMD, every frame
 * Every reply is an ss_reply_t. The types lie above _IO_MAX so they never collide
 * with resource-manager messages.
 */
#ifndef SS_MSG_H
#define SS_MSG_H

#include <stdint.h>

#define SS_DRIVE_NAME "samestop-drive"

#define SS_MSG_SAFETY 0x4B01 /* samestop-stoplogic -> samestop-drive */
#define SS_MSG_CMD    0x4B02 /* samestop-limiter   -> samestop-drive */

/* ss_safety_t.state */
#define SS_SAFETY_RUN  0
#define SS_SAFETY_STOP 1

/* Why a stop latched: ss_safety_t.reason, the shm block and Robot/Safety/StopReason. */
#define SS_REASON_NONE             0u
#define SS_REASON_BATTERY_CRITICAL 1u
#define SS_REASON_ESTOP            2u
#define SS_REASON_PROTECTIVE_FIELD 3u

/* ss_reply_t.drive_state */
#define SS_DRIVE_IDLE    0
#define SS_DRIVE_DRIVE   1
#define SS_DRIVE_STOPPED 2
#define SS_DRIVE_HOLD    3

typedef struct {
    uint16_t type, state /* 0 RUN 1 STOP */, reason, rsvd;
    uint32_t seq, gen;
} ss_safety_t;

typedef struct {
    uint16_t type, rsvd;
    uint32_t seq;
    int32_t target_mm_s;
} ss_cmd_t;

typedef struct {
    int32_t drive_state;
    uint32_t last_seq;
} ss_reply_t;

_Static_assert(sizeof(ss_safety_t) == 16, "ss_safety_t layout");
_Static_assert(sizeof(ss_cmd_t) == 12, "ss_cmd_t layout");
_Static_assert(sizeof(ss_reply_t) == 8, "ss_reply_t layout");

/* Text form of a reason code, as written to Robot/Safety/StopReason and the STOP log line. */
static inline const char *ss_reason_name(uint32_t reason)
{
    switch (reason) {
    case SS_REASON_NONE: return "NONE";
    case SS_REASON_BATTERY_CRITICAL: return "BATTERY_CRITICAL";
    case SS_REASON_ESTOP: return "ESTOP";
    case SS_REASON_PROTECTIVE_FIELD: return "PROTECTIVE_FIELD";
    default: return "UNKNOWN";
    }
}

/* Text form of a drive state, as written to Robot/Model/State. */
static inline const char *ss_drive_state_name(int32_t state)
{
    switch (state) {
    case SS_DRIVE_IDLE: return "IDLE";
    case SS_DRIVE_DRIVE: return "DRIVE";
    case SS_DRIVE_STOPPED: return "STOPPED";
    case SS_DRIVE_HOLD: return "HOLD";
    default: return "UNKNOWN";
    }
}

#endif /* SS_MSG_H */
