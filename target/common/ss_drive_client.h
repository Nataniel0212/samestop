/*
 * A sender's connection to samestop-drive (channel "samestop-drive", ss_msg.h)
 * by native message passing: name_open, rate-limited, and one bounded send that
 * expects an ss_reply_t. Never blocks on a drive that is not there.
 *
 * Diag lines (formats fixed, parsed with the stop logic's):
 *   NODRIVE gen=<n> name=samestop-drive err=<text>   (first failed name_open only)
 *   ERROR gen=<n> TimerTimeout: <text> (<what> not sent)
 *   DRIVELOST gen=<n> err=<text>                      (the connection is closed; the next send reconnects)
 */
#ifndef SS_DRIVE_CLIENT_H
#define SS_DRIVE_CLIENT_H

#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#include "ss_msg.h"

typedef struct { int coid, tried, nodrive_logged; uint64_t try_ns; FILE *diag; uint32_t gen; } ss_drive_client_t;
void ss_dc_init(ss_drive_client_t *c, FILE *diag, uint32_t gen);       /* coid = -1 */
int  ss_dc_connect(ss_drive_client_t *c); /* name_open(SS_DRIVE_NAME) at most once per 100 ms; 0 connected, -1 not; NODRIVE once */
int  ss_dc_send(ss_drive_client_t *c, const char *what, const void *msg, size_t len, ss_reply_t *reply); /* 1 replied, 0 not */

#endif /* SS_DRIVE_CLIENT_H */
