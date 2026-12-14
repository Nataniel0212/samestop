/*
 * The frame reader (open and snapshot, poll, reopen, read and guard). See ss_frame.h.
 */
#include "ss_frame.h"

#include <errno.h>
#include <poll.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/stat.h>

#include "ss_log.h"
#include "ss_util.h"

#define SEQ_REL      "Robot/Replay/Seq"
#define SEQBEGIN_REL "Robot/Replay/SeqBegin"

void ss_fr_init(ss_frame_reader_t *r, const char *mnt, const ss_input_t *in, int n, FILE *diag, uint32_t gen,
                const ss_fr_hooks_t *h)
{
    if (n < 0 || n > SS_FR_MAX_INPUTS) { /* a caller's bug: in[] would not fit the reader's fds and frame values */
        fprintf(stderr, "ss_fr_init: %d inputs (0..%d allowed)\n", n, SS_FR_MAX_INPUTS);
        abort();
    }
    memset(r, 0, sizeof *r);
    r->mnt = mnt;
    r->diag = diag;
    r->gen = gen;
    r->inputs = in;
    r->n_inputs = n;
    if (h != NULL) r->hooks = *h;
    r->seq.fd = -1;
    r->seqbegin.fd = -1;
    r->peek.fd = -1;
    for (int i = 0; i < SS_FR_MAX_INPUTS; i++) r->in[i].fd = -1;
}

void ss_fr_close(ss_frame_reader_t *r)
{
    ss_sig_close(&r->seq);
    ss_sig_close(&r->seqbegin);
    for (int i = 0; i < r->n_inputs; i++) ss_sig_close(&r->in[i]);
    ss_sig_close(&r->peek);
}

/*
 * Opens every input and reads Replay.Seq as the snapshot (seen, never evaluated),
 * retrying 100 ms apart until both work. Only ENODATA (no value yet) means
 * nothing was replayed; any other snapshot error retries. 0, or -1 on SIGTERM.
 */
int ss_fr_open(ss_frame_reader_t *r)
{
    int noted_open = 0, noted_snap = 0;
    while (!ss_term_requested()) {
        const char *failed = NULL; /* rel of the first input that did not open */
        if (ss_sig_open(&r->seq, r->mnt, SEQ_REL) == -1) {
            failed = SEQ_REL;
        } else if (ss_sig_open(&r->seqbegin, r->mnt, SEQBEGIN_REL) == -1) {
            failed = SEQBEGIN_REL;
        } else {
            for (int i = 0; i < r->n_inputs && failed == NULL; i++)
                if (ss_sig_open(&r->in[i], r->mnt, r->inputs[i].rel) == -1) failed = r->inputs[i].rel;
            /* peek is a second fd on Replay.Seq: reading it never touches the polled fd's pending notification. */
            if (failed == NULL && ss_sig_open(&r->peek, r->mnt, SEQ_REL) == -1) failed = SEQ_REL;
        }
        if (failed != NULL) {
            if (!noted_open) {
                ss_diag(r->diag, "WAIT gen=%u path=%s/%s err=%s", r->gen, r->mnt, failed, strerror(errno));
                noted_open = 1;
            }
        } else {
            uint32_t seq;
            if (ss_qpp_read_u32(&r->seq, &seq) == 0) {
                if (seq > r->last_seen) r->last_seen = seq;
                return 0;
            }
            if (errno == ENODATA) return 0;
            if (!noted_snap) {
                ss_diag(r->diag, "REOPEN gen=%u on=snapshot err=%s", r->gen, strerror(errno));
                noted_snap = 1;
            }
        }
        ss_fr_close(r);
        ss_sleep_ms(SS_FR_POLL_MS);
    }
    return -1;
}

static void fr_reopen(ss_frame_reader_t *r, const char *what, int err)
{
    ss_diag(r->diag, "REOPEN gen=%u on=%s err=%s", r->gen, what, strerror(err));
    ss_fr_close(r);
    ss_sleep_ms(SS_FR_POLL_MS); /* never spin on a failing input */
    if (ss_fr_open(r) == 0 && r->hooks.on_tail != NULL)
        r->hooks.on_tail(r->hooks.ctx, r->last_seen, "reopen"); /* up to the new snapshot: never evaluated */
}

/* One input's current value, by its type. 0, or -1 with errno. */
static int read_input(ss_sig_t *s, ss_in_type_t type, ss_value_t *v)
{
    switch (type) {
    case SS_IN_U32: return ss_qpp_read_u32(s, &v->u32);
    case SS_IN_U16: return ss_qpp_read_u16(s, &v->u16);
    case SS_IN_U8: return ss_qpp_read_u8(s, &v->u8);
    case SS_IN_FLOAT: return ss_qpp_read_float(s, &v->f);
    case SS_IN_BOOL: return ss_qpp_read_bool(s, &v->b);
    }
    errno = EINVAL;
    return -1;
}

/* A new frame seq: the hook first, then its inputs and the guard. SS_FR_FRAME (f filled) or SS_FR_SKIP. */
static int fr_deliver(ss_frame_reader_t *r, uint32_t seq, ss_fr_frame_t *f)
{
    r->rewound = 0;
    r->last_seen = seq;
    if (r->hooks.on_new_frame != NULL) r->hooks.on_new_frame(r->hooks.ctx, seq);

    /* the frame's inputs first, SeqBegin last: still == seq means no write of the next frame came before them */
    uint32_t begin = 0;
    int rc = 0;
    for (int i = 0; i < r->n_inputs && rc == 0; i++) rc = read_input(&r->in[i], r->inputs[i].type, &f->v[i]);
    if (rc == 0) rc = ss_qpp_read_u32(&r->seqbegin, &begin);
    if (rc == -1) {
        ss_diag(r->diag, "NOEVAL from=%u to=%u gen=%u cause=read err=%s", seq, seq, r->gen, strerror(errno));
        return SS_FR_SKIP;
    }
    if (begin != seq) {
        ss_diag(r->diag, "INCONSISTENT seq=%u begin=%u gen=%u", seq, begin, r->gen);
        return SS_FR_SKIP;
    }
    f->seq = seq;
    return SS_FR_FRAME;
}

int ss_fr_next(ss_frame_reader_t *r, ss_fr_frame_t *f)
{
    for (;;) {
        if (ss_term_requested()) return SS_FR_TERM;
        struct pollfd p = { r->seq.fd, POLLIN, 0 };
        int rv = poll(&p, 1, SS_FR_POLL_MS);
        if (rv == -1) {
            if (errno != EINTR) fr_reopen(r, "poll", errno);
            continue;
        }
        if (rv == 0) { /* no new frame: check the input, account for the tail, tell the caller (IDLE) */
            struct stat sb;
            uint32_t now;
            if (fstat(r->seq.fd, &sb) == -1) {
                fr_reopen(r, "fstat", errno);
            } else if (ss_qpp_read_u32(&r->peek, &now) == 0 && now > r->last_seen) {
                /* a frame the poll has not passed on: handle it now (the poll then skips it as not newer) */
                return fr_deliver(r, now, f);
            }
            if (r->hooks.on_tail != NULL) r->hooks.on_tail(r->hooks.ctx, r->last_seen, "tail");
            return SS_FR_IDLE;
        }
        if (p.revents & (POLLERR | POLLHUP | POLLNVAL)) {
            fr_reopen(r, "revents", EIO);
            continue;
        }
        uint32_t seq;
        ssize_t n = read(r->seq.fd, &seq, sizeof seq);
        if (n != (ssize_t)sizeof seq) { /* an empty read is handled like an error: reopen, never spin */
            fr_reopen(r, "read", n == -1 ? errno : EIO);
            continue;
        }
        if (seq <= r->last_seen) { /* Seq 0, or not newer than what this process has seen */
            if (seq < r->last_seen && !r->rewound) {
                ss_diag(r->diag, "REWIND gen=%u seq=%u last=%u", r->gen, seq, r->last_seen);
                r->rewound = 1;
            }
            continue;
        }
        return fr_deliver(r, seq, f);
    }
}

void ss_fr_finish(ss_frame_reader_t *r)
{
    /* whatever this generation has not handled by now is its tail */
    uint32_t seen = r->last_seen, now;
    if (r->peek.fd != -1 && ss_qpp_read_u32(&r->peek, &now) == 0 && now > seen) seen = now;
    if (r->hooks.on_tail != NULL) r->hooks.on_tail(r->hooks.ctx, seen, "tail");
}
