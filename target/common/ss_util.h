/*
 * Helpers shared by the SameStop target programs: the termination flag, the
 * monotonic clock, sleeps and the operator's conf files (<base>/conf/<name>).
 * POSIX headers only, so the host tests build it too (tools/hostcc.sh).
 */
#ifndef SS_UTIL_H
#define SS_UTIL_H

#include <stddef.h>
#include <stdint.h>

int      ss_term_install(int with_hup); /* SIGTERM+SIGINT (+SIGHUP) set a flag, no SA_RESTART; 0, or -1 with errno */
int      ss_term_requested(void);       /* 1 once one of those signals arrived */
uint64_t ss_now_ns(void);               /* CLOCK_MONOTONIC */
void     ss_sleep_ms(long ms);
void     ss_sleep_ns(long ns);          /* 0 <= ns < 1e9 */

/*
 * The one word in <base>/conf/<name>: the file must hold exactly one word of
 * 1..n-1 bytes (no whitespace, no NUL), optionally followed by a single "\n",
 * and nothing else. 1 found (the word in buf), 0 missing (ENOENT only), -1
 * unusable (why says what: "path too long", strerror, "empty", "longer than
 * <n-1> characters" or "not exactly one word on one line"). n is at most 128.
 */
int      ss_conf_read(const char *base, const char *name, char *buf, size_t n, char *why, size_t whyn);

#endif /* SS_UTIL_H */
