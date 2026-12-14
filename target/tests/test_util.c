/*
 * Host unit tests for the shared helpers (target/common/ss_util.c) and the 1-byte
 * value read of target/common/ss_qpp.c. Plain assert.
 *
 *   tools/hostcc.sh target/tests/test_util.c target/common/ss_util.c target/common/ss_qpp.c -o build/host/test_util
 *   build/host/test_util
 *
 * Works in a fresh directory /tmp/ss_test_util.XXXXXX (removed at the end). The
 * signal test runs last: it installs the handlers for the rest of the process.
 */
#undef NDEBUG
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/stat.h>

#include "../common/ss_qpp.h"
#include "../common/ss_util.h"

static char base[64];

/* Writes exactly len bytes (a NUL among them is kept) to <dir>/<name>. */
static void put_bytes(const char *dir, const char *name, const char *bytes, size_t len)
{
    char path[256];
    snprintf(path, sizeof path, "%s/%s", dir, name);
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    assert(fd != -1);
    assert(write(fd, bytes, len) == (ssize_t)len);
    assert(close(fd) == 0);
}

/* Writes bytes to <base>/conf/<name>, then reads it back with ss_conf_read into buf[n]. */
static int put_read(const char *name, const char *bytes, size_t len, char *buf, size_t n, char *why)
{
    char conf[128];
    snprintf(conf, sizeof conf, "%s/conf", base);
    put_bytes(conf, name, bytes, len);
    return ss_conf_read(base, name, buf, n, why, 128);
}

/* A string literal with its exact length (without the literal's own terminating NUL). */
#define PUT_READ(lit, buf, why) put_read("f", (lit), sizeof(lit) - 1, (buf), sizeof(buf), (why))

static void test_conf_one_word(void)
{
    char buf[4], why[128];
    assert(PUT_READ("v1\n", buf, why) == 1);
    assert(strcmp(buf, "v1") == 0);
    assert(PUT_READ("v2", buf, why) == 1);
    assert(strcmp(buf, "v2") == 0);
}

static void test_conf_run_id_31_chars(void)
{
    char buf[32], why[128], bytes[200];
    memset(bytes, 'a', sizeof bytes);

    bytes[31] = '\n';
    assert(put_read("f", bytes, 32, buf, sizeof buf, why) == 1);
    assert(strlen(buf) == 31);

    memset(bytes, 'a', sizeof bytes);
    bytes[32] = '\n';
    assert(put_read("f", bytes, 33, buf, sizeof buf, why) == -1);
    assert(strcmp(why, "longer than 31 characters") == 0);

    memset(bytes, 'a', sizeof bytes);
    assert(put_read("f", bytes, 200, buf, sizeof buf, why) == -1);
    assert(strcmp(why, "longer than 31 characters") == 0);
}

static void test_conf_missing(void)
{
    char buf[4], why[128];
    assert(ss_conf_read(base, "no_such_name", buf, sizeof buf, why, sizeof why) == 0);
}

static void test_conf_empty(void)
{
    char buf[4], why[128];
    static const char *const cases[] = { "", "\n", " \t\n" };
    for (size_t i = 0; i < sizeof cases / sizeof cases[0]; i++) {
        why[0] = '\0';
        assert(put_read("f", cases[i], strlen(cases[i]), buf, sizeof buf, why) == -1);
        assert(strcmp(why, "empty") == 0);
    }
}

static void test_conf_not_one_word(void)
{
    char buf[4], why[128];
    static const struct {
        const char *bytes;
        size_t len;
    } cases[] = {
        { "v1 v2\n", 6 }, { "v1\nv2\n", 6 }, { "v1\n\n", 4 }, { " v1\n", 4 }, { "v1\r\n", 4 }, { "v1\0x\n", 5 },
    };
    for (size_t i = 0; i < sizeof cases / sizeof cases[0]; i++) {
        why[0] = '\0';
        assert(put_read("f", cases[i].bytes, cases[i].len, buf, sizeof buf, why) == -1);
        assert(strcmp(why, "not exactly one word on one line") == 0);
    }
}

static void test_conf_unusable(void)
{
    char buf[4], why[128], longbase[301];
    memset(longbase, 'b', 300);
    longbase[300] = '\0';
    assert(ss_conf_read(longbase, "rule", buf, sizeof buf, why, sizeof why) == -1);
    assert(strcmp(why, "path too long") == 0);

    char dir[256];
    snprintf(dir, sizeof dir, "%s/conf/dir", base);
    assert(mkdir(dir, 0755) == 0);
    assert(ss_conf_read(base, "dir", buf, sizeof buf, why, sizeof why) == -1);
    assert(strcmp(why, strerror(EISDIR)) == 0);
}

static void test_qpp_read_u8(void)
{
    put_bytes(base, "u8", "\x03", 1);
    ss_sig_t s;
    uint8_t v = 0;
    assert(ss_sig_open(&s, base, "u8") == 0);
    assert(ss_qpp_read_u8(&s, &v) == 0 && v == 3);
    v = 0;
    assert(ss_qpp_read_u8(&s, &v) == 0 && v == 3); /* every read rewinds */
    ss_sig_close(&s);

    put_bytes(base, "u8e", "", 0);
    assert(ss_sig_open(&s, base, "u8e") == 0);
    errno = 0;
    assert(ss_qpp_read_u8(&s, &v) == -1);
    assert(errno == ENODATA);
    ss_sig_close(&s);
}

static void test_clock_and_sleep(void)
{
    uint64_t t0 = ss_now_ns();
    ss_sleep_ms(5);
    uint64_t t1 = ss_now_ns();
    assert(t1 >= t0 + 5000000ull);
    ss_sleep_ns(1000000);
    assert(ss_now_ns() >= t1 + 1000000ull);
}

static int handled(int sig)
{
    struct sigaction old;
    assert(sigaction(sig, NULL, &old) == 0);
    return old.sa_handler != SIG_DFL && old.sa_handler != SIG_IGN;
}

static void test_term_flag(void)
{
    assert(ss_term_requested() == 0);
    assert(ss_term_install(0) == 0);
    static const int sigs[] = { SIGTERM, SIGINT };
    for (size_t i = 0; i < sizeof sigs / sizeof sigs[0]; i++) {
        struct sigaction old;
        assert(sigaction(sigs[i], NULL, &old) == 0);
        assert(old.sa_handler != SIG_DFL && old.sa_handler != SIG_IGN);
        assert((old.sa_flags & SA_RESTART) == 0);
    }
    struct sigaction hup;
    assert(sigaction(SIGHUP, NULL, &hup) == 0);
    assert(hup.sa_handler == SIG_DFL);

    assert(ss_term_install(1) == 0);
    assert(handled(SIGHUP));
    assert(raise(SIGHUP) == 0);
    assert(ss_term_requested() == 1);
}

static void cleanup(void)
{
    char path[256];
    static const char *const conf_names[] = { "f" };
    for (size_t i = 0; i < sizeof conf_names / sizeof conf_names[0]; i++) {
        snprintf(path, sizeof path, "%s/conf/%s", base, conf_names[i]);
        unlink(path);
    }
    snprintf(path, sizeof path, "%s/conf/dir", base);
    rmdir(path);
    snprintf(path, sizeof path, "%s/conf", base);
    rmdir(path);
    snprintf(path, sizeof path, "%s/u8", base);
    unlink(path);
    snprintf(path, sizeof path, "%s/u8e", base);
    unlink(path);
    rmdir(base);
}

#define RUN(t)                                                                                                         \
    do {                                                                                                               \
        t;                                                                                                             \
        printf("ok   %s\n", #t);                                                                                       \
        passed++;                                                                                                      \
    } while (0)

int main(void)
{
    snprintf(base, sizeof base, "/tmp/ss_test_util.XXXXXX");
    assert(mkdtemp(base) != NULL);
    char conf[128];
    snprintf(conf, sizeof conf, "%s/conf", base);
    assert(mkdir(conf, 0755) == 0);

    int passed = 0;
    RUN(test_conf_one_word());
    RUN(test_conf_run_id_31_chars());
    RUN(test_conf_missing());
    RUN(test_conf_empty());
    RUN(test_conf_not_one_word());
    RUN(test_conf_unusable());
    RUN(test_qpp_read_u8());
    RUN(test_clock_and_sleep());
    RUN(test_term_flag()); /* last: it installs the handlers for the rest of the process */
    cleanup();
    printf("%d tests passed\n", passed);
    return 0;
}
