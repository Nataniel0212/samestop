/*
 * Shared helpers: termination flag, clock, sleeps, conf files. See ss_util.h.
 */
#include "ss_util.h"

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static volatile sig_atomic_t g_term;

static void on_term(int sig)
{
    (void)sig;
    g_term = 1;
}

int ss_term_install(int with_hup)
{
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_term;
    sa.sa_flags = 0; /* no SA_RESTART: poll(), MsgSend() and MsgReceive() return EINTR */
    sigemptyset(&sa.sa_mask);
    if (sigaction(SIGTERM, &sa, NULL) == -1) return -1;
    if (sigaction(SIGINT, &sa, NULL) == -1) return -1;
    if (with_hup && sigaction(SIGHUP, &sa, NULL) == -1) return -1;
    return 0;
}

int ss_term_requested(void)
{
    return g_term;
}

uint64_t ss_now_ns(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000ull + (uint64_t)t.tv_nsec;
}

void ss_sleep_ms(long ms)
{
    struct timespec t = { ms / 1000, (ms % 1000) * 1000000L };
    nanosleep(&t, NULL);
}

void ss_sleep_ns(long ns)
{
    struct timespec t = { 0, ns };
    nanosleep(&t, NULL);
}

/* The whitespace bytes of isspace() in the C locale; NUL is not one of them. */
static int is_blank_byte(char ch)
{
    return memchr(" \t\r\n\v\f", ch, 6) != NULL;
}

int ss_conf_read(const char *base, const char *name, char *buf, size_t n, char *why, size_t whyn)
{
    char path[256], line[128];
    int len = snprintf(path, sizeof path, "%s/conf/%s", base, name);
    if (len < 0 || (size_t)len >= sizeof path) {
        snprintf(why, whyn, "path too long");
        return -1;
    }
    int fd = open(path, O_RDONLY);
    if (fd == -1) {
        if (errno == ENOENT) return 0;
        snprintf(why, whyn, "%s", strerror(errno));
        return -1;
    }
    size_t got = 0;
    while (got < sizeof line) {
        ssize_t r = read(fd, line + got, sizeof line - got);
        if (r == -1) {
            int err = errno;
            close(fd);
            snprintf(why, whyn, "%s", strerror(err));
            return -1;
        }
        if (r == 0) break;
        got += (size_t)r;
    }
    close(fd);

    size_t i = 0;
    while (i < got && is_blank_byte(line[i])) i++;
    if (i == got) { /* nothing, or whitespace only */
        snprintf(why, whyn, "empty");
        return -1;
    }
    size_t tok = 0;
    while (tok < got && line[tok] != '\0' && !is_blank_byte(line[tok])) tok++;
    if (tok >= n) {
        snprintf(why, whyn, "longer than %zu characters", n - 1);
        return -1;
    }
    size_t rest = got - tok;
    if (tok == 0 || !(rest == 0 || (rest == 1 && line[tok] == '\n'))) {
        snprintf(why, whyn, "not exactly one word on one line");
        return -1;
    }
    memcpy(buf, line, tok);
    buf[tok] = '\0';
    return 1;
}
