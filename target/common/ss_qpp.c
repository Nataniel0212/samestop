/*
 * QPP Signal Service value files: binary inputs, text mirrors. See ss_qpp.h.
 */
#include "ss_qpp.h"

#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

static int make_path(char *out, size_t n, const char *mnt, const char *rel, const char *suffix)
{
    int len = snprintf(out, n, "%s/%s%s", mnt, rel, suffix);
    if (len < 0 || (size_t)len >= n) {
        errno = ENAMETOOLONG;
        return -1;
    }
    return 0;
}

int ss_sig_open(ss_sig_t *s, const char *mnt, const char *rel)
{
    s->fd = -1;
    if (make_path(s->path, sizeof s->path, mnt, rel, "") == -1) return -1;
    s->fd = open(s->path, O_RDONLY);
    return s->fd == -1 ? -1 : 0;
}

void ss_sig_close(ss_sig_t *s)
{
    if (s->fd != -1) close(s->fd);
    s->fd = -1;
}

int ss_sig_reopen(ss_sig_t *s)
{
    ss_sig_close(s);
    s->fd = open(s->path, O_RDONLY);
    return s->fd == -1 ? -1 : 0;
}

/* The fd no longer reaches a live value file: worth one reopen. */
static int is_stale(int err)
{
    return err == EBADF || err == ENOENT || err == ESRCH;
}

/* Rewinds, then reads the whole value: n bytes or an error. */
static int read_value(ss_sig_t *s, void *buf, size_t n)
{
    for (int attempt = 0;; attempt++) {
        int err;
        if (s->fd == -1) {
            err = EBADF;
        } else if (lseek(s->fd, 0, SEEK_SET) == (off_t)-1) {
            err = errno; /* ENODATA: no value written yet */
        } else {
            ssize_t r = read(s->fd, buf, n);
            if (r == (ssize_t)n) return 0;
            err = r == -1 ? errno : (r == 0 ? ENODATA : EIO);
        }
        if (attempt == 0 && is_stale(err) && ss_sig_reopen(s) == 0) continue;
        errno = err;
        return -1;
    }
}

int ss_qpp_read_u32(ss_sig_t *s, uint32_t *out)
{
    return read_value(s, out, sizeof *out);
}

int ss_qpp_read_u16(ss_sig_t *s, uint16_t *out)
{
    return read_value(s, out, sizeof *out);
}

int ss_qpp_read_u8(ss_sig_t *s, uint8_t *out)
{
    return read_value(s, out, sizeof *out);
}

int ss_qpp_read_float(ss_sig_t *s, float *out)
{
    return read_value(s, out, sizeof *out);
}

int ss_qpp_read_bool(ss_sig_t *s, int *out)
{
    uint8_t b; /* a boolean value file holds one byte */
    if (read_value(s, &b, sizeof b) == -1) return -1;
    *out = b != 0;
    return 0;
}

int ss_qpp_read_text(const char *mnt, const char *rel, char *buf, size_t n)
{
    char path[SS_QPP_PATH_MAX];
    if (n == 0) {
        errno = EINVAL;
        return -1;
    }
    if (make_path(path, sizeof path, mnt, rel, "?text") == -1) return -1;
    int fd = open(path, O_RDONLY);
    if (fd == -1) return -1;
    ssize_t r = read(fd, buf, n - 1);
    int err = errno;
    close(fd);
    if (r == -1) {
        errno = err;
        return -1;
    }
    if (r == 0) {
        errno = ENODATA;
        return -1;
    }
    buf[r] = '\0';
    size_t len = strlen(buf);
    while (len > 0 && (buf[len - 1] == '\n' || buf[len - 1] == '\r')) buf[--len] = '\0';
    return 0;
}

int ss_qpp_write_text(const char *mnt, const char *rel, const char *val)
{
    char path[SS_QPP_PATH_MAX];
    if (make_path(path, sizeof path, mnt, rel, "?text") == -1) return -1;
    int fd = open(path, O_WRONLY);
    if (fd == -1) return -1;
    size_t len = strlen(val) + 1; /* text writes carry their NUL */
    ssize_t w = write(fd, val, len);
    int err = errno;
    close(fd);
    if (w != (ssize_t)len) {
        errno = w == -1 ? err : EIO;
        return -1;
    }
    return 0;
}

int ss_qpp_write_textf(const char *mnt, const char *rel, const char *fmt, ...)
{
    char val[64];
    va_list ap;
    va_start(ap, fmt);
    int len = vsnprintf(val, sizeof val, fmt, ap);
    va_end(ap);
    if (len < 0 || (size_t)len >= sizeof val) {
        errno = EOVERFLOW;
        return -1;
    }
    return ss_qpp_write_text(mnt, rel, val);
}
