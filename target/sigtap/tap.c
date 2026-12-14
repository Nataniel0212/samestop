/* Line filter of samestop-sigtap: signal names and the change filter (see tap.h). */
#include "tap.h"

#include <string.h>

#define ROBOT_PREFIX "Robot/"

int tap_name(const char *rel, char *out, size_t n)
{
    if (n == 0) return -1;
    size_t plen = strlen(ROBOT_PREFIX);
    if (strncmp(rel, ROBOT_PREFIX, plen) == 0) rel += plen;
    size_t len = strlen(rel);
    if (len + 1 > n) {
        out[0] = '\0';
        return -1;
    }
    for (size_t i = 0; i < len; i++) out[i] = rel[i] == '/' ? '.' : rel[i];
    out[len] = '\0';
    return 0;
}

int tap_take(tap_slot_t *s, const char *raw, size_t len)
{
    char text[SS_TAP_TEXT_MAX];
    size_t n = len < SS_TAP_TEXT_MAX - 1 ? len : SS_TAP_TEXT_MAX - 1;
    memcpy(text, raw, n);
    text[n] = '\0';
    n = strlen(text); /* cut at the first NUL */
    while (n > 0 && (text[n - 1] == '\r' || text[n - 1] == '\n' || text[n - 1] == ' ')) text[--n] = '\0';
    for (size_t i = 0; i < n; i++)
        if ((unsigned char)text[i] < 0x20) text[i] = ' ';
    if (s->seen && strcmp(text, s->last) == 0) return 0;
    memcpy(s->last, text, n + 1);
    s->seen = 1;
    return 1;
}
