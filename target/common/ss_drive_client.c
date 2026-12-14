/*
 * The connection to samestop-drive. See ss_drive_client.h.
 */
#include "ss_drive_client.h"

#include <errno.h>
#include <string.h>
#include <time.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>

#include "ss_log.h"
#include "ss_util.h"

#define SS_DC_RETRY_NS        (100ull * 1000000ull) /* at most one name_open per poll timeout */
#define SS_DC_SEND_TIMEOUT_NS (20ull * 1000000ull)  /* bound on every send to a drive that does not receive */

void ss_dc_init(ss_drive_client_t *c, FILE *diag, uint32_t gen)
{
    memset(c, 0, sizeof *c);
    c->coid = -1;
    c->diag = diag;
    c->gen = gen;
}

/* One name_open attempt, at most once per SS_DC_RETRY_NS; never blocks on the drive. 0 connected, -1 not. */
int ss_dc_connect(ss_drive_client_t *c)
{
    if (c->coid != -1) return 0;
    uint64_t now = ss_now_ns();
    if (c->tried && now - c->try_ns < SS_DC_RETRY_NS) return -1;
    c->tried = 1;
    c->try_ns = now;
    c->coid = name_open(SS_DRIVE_NAME, 0);
    if (c->coid != -1) return 0;
    if (!c->nodrive_logged) {
        ss_diag(c->diag, "NODRIVE gen=%u name=%s err=%s", c->gen, SS_DRIVE_NAME, strerror(errno));
        c->nodrive_logged = 1;
    }
    return -1;
}

/* msg (len bytes) to the drive; the drive's reply is the acknowledgement. 1 replied, 0 not. */
int ss_dc_send(ss_drive_client_t *c, const char *what, const void *msg, size_t len, ss_reply_t *reply)
{
    if (ss_dc_connect(c) == -1) return 0;
    uint64_t timeout = SS_DC_SEND_TIMEOUT_NS;
    if (TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY, NULL, &timeout, NULL) == -1) {
        ss_diag(c->diag, "ERROR gen=%u TimerTimeout: %s (%s not sent)", c->gen, strerror(errno), what);
        return 0; /* never send without a bound */
    }
    if (MsgSend(c->coid, msg, len, reply, sizeof *reply) == -1) {
        int err = errno;
        if (err == EINTR) return 0; /* SIGTERM: the loop ends next */
        ss_diag(c->diag, "DRIVELOST gen=%u err=%s", c->gen, strerror(err));
        name_close(c->coid);
        c->coid = -1;
        c->try_ns = ss_now_ns();
        return 0;
    }
    return 1;
}
