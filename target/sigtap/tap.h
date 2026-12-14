/*
 * Line filter of samestop-sigtap (pure C, no QNX headers; host-tested by target/tests/test_tap.c).
 *
 * tap_name turns a value file path into the signal name of the H line; tap_take keeps the
 * last text printed for one path and says whether a new read is worth a V line.
 */
#ifndef SS_TAP_H
#define SS_TAP_H

#include <stddef.h>

#define SS_TAP_TEXT_MAX 256

/* One watched path: seen = a value was taken already; last = the text of the last V line. */
typedef struct {
    int seen;
    char last[SS_TAP_TEXT_MAX];
} tap_slot_t;

/*
 * Signal name of rel: one leading "Robot/" removed, every '/' replaced by '.'
 * ("Robot/Services/StopLogic/Pid" -> "Services.StopLogic.Pid").
 * 0, or -1 (out = "") if the name and its NUL do not fit into n bytes.
 */
int tap_name(const char *rel, char *out, size_t n);

/*
 * Takes one read of len bytes: a copy of raw[0..min(len, 255)) is cut at its first NUL,
 * trailing '\r', '\n' and spaces are removed and every other byte below 0x20 becomes a
 * space. 1 = print it (the first value taken, or a text that differs from the last one;
 * stored as the new last), 0 = unchanged.
 */
int tap_take(tap_slot_t *s, const char *raw, size_t len);

#endif /* SS_TAP_H */
