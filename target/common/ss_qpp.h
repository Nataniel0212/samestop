/*
 * Access to QPP Signal Service value files (<mount>/Robot/<Branch>/<Leaf>).
 *
 * Inputs are opened once, read-only, in binary form; every read rewinds the fd
 * (lseek 0) and reads the whole current value. A read that fails with EBADF,
 * ENOENT or ESRCH reopens the file and retries once.
 *
 * Outputs (the services' mirrors) are written in text form ("?text"): open,
 * write the value with its NUL, close. A mirror is for observation only; the
 * source of truth is the service.
 */
#ifndef SS_QPP_H
#define SS_QPP_H

#include <stddef.h>
#include <stdint.h>

#define SS_QPP_MOUNT    "/dev/signal"
#define SS_QPP_PATH_MAX 160

typedef struct {
    int fd; /* -1 when closed */
    char path[SS_QPP_PATH_MAX];
} ss_sig_t;

/* Opens <mnt>/<rel> read-only, binary (rel like "Robot/Replay/Seq"). 0, or -1 with errno. */
int ss_sig_open(ss_sig_t *s, const char *mnt, const char *rel);
/* Closes and opens the same path again. 0, or -1 with errno (s->fd is then -1). */
int ss_sig_reopen(ss_sig_t *s);
void ss_sig_close(ss_sig_t *s);

/* Latest value of a binary value file. 0, or -1 with errno (ENODATA: no value yet). */
int ss_qpp_read_u32(ss_sig_t *s, uint32_t *out);
int ss_qpp_read_u16(ss_sig_t *s, uint16_t *out);
int ss_qpp_read_u8(ss_sig_t *s, uint8_t *out);   /* 1-byte value */
int ss_qpp_read_float(ss_sig_t *s, float *out);
int ss_qpp_read_bool(ss_sig_t *s, int *out);

/* Reads <mnt>/<rel>?text into buf (NUL-terminated, trailing newline removed). 0, or -1 with errno. */
int ss_qpp_read_text(const char *mnt, const char *rel, char *buf, size_t n);
/* Writes val to <mnt>/<rel>?text. 0, or -1 with errno. */
int ss_qpp_write_text(const char *mnt, const char *rel, const char *val);
/* printf-style ss_qpp_write_text. */
int ss_qpp_write_textf(const char *mnt, const char *rel, const char *fmt, ...) __attribute__((format(printf, 3, 4)));

#endif /* SS_QPP_H */
