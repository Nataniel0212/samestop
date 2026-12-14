/*
 * G1b gate (throwaway): does a name_attach() server see _PULSE_CODE_DISCONNECT
 * when a connected client is killed with SIGKILL?
 *
 *   g1b_disconnect server   name_attach(NULL, "samestop-gate", 0) -> /dev/name/local/samestop-gate,
 *                           one MsgReceive loop; answers _IO_CONNECT with EOK, logs every
 *                           message and pulse to stdout (one line each).
 *   g1b_disconnect client   name_open("samestop-gate") + one MsgSend, then idles until killed.
 *
 * Server log lines:
 *   START role=server pid=<p> chid=<c> name=/dev/name/local/samestop-gate
 *   CONNECT pid=<client pid> scoid=<s> reply=EOK    (only if an _IO_CONNECT arrives)
 *   MSG type=0x5301 pid=<client pid> scoid=<s> value=<v>
 *   PULSE code=_PULSE_CODE_DISCONNECT scoid=<s>
 */
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <sys/dispatch.h>
#include <sys/iomsg.h>
#include <sys/neutrino.h>

#define GATE_NAME "samestop-gate"
#define GATE_MSG_PING 0x5301 /* above _IO_MAX: name_open() itself sends _IO_CONNECT */

typedef struct {
    uint16_t type, rsvd;
    uint32_t value;
} gate_ping_t;

typedef struct {
    uint32_t value, count;
} gate_reply_t;

typedef union {
    uint16_t type;
    struct _pulse pulse;
    gate_ping_t ping;
} gate_rx_t;

static int run_server(void)
{
    name_attach_t *att = name_attach(NULL, GATE_NAME, 0);
    if (att == NULL) {
        printf("ERROR role=server name_attach: %s\n", strerror(errno));
        return 1;
    }
    printf("START role=server pid=%d chid=%d name=/dev/name/local/%s\n", (int)getpid(), att->chid, GATE_NAME);

    uint32_t count = 0;
    for (;;) {
        gate_rx_t msg;
        struct _msg_info info;
        rcvid_t rcvid = MsgReceive(att->chid, &msg, sizeof msg, &info);
        if (rcvid == -1) {
            if (errno == EINTR) continue;
            printf("ERROR role=server MsgReceive: %s\n", strerror(errno));
            return 1;
        }
        if (rcvid == 0) {
            switch (msg.pulse.code) {
            case _PULSE_CODE_DISCONNECT:
                printf("PULSE code=_PULSE_CODE_DISCONNECT scoid=%d\n", (int)msg.pulse.scoid);
                ConnectDetach(msg.pulse.scoid);
                break;
            case _PULSE_CODE_UNBLOCK:
                printf("PULSE code=_PULSE_CODE_UNBLOCK scoid=%d\n", (int)msg.pulse.scoid);
                break;
            default:
                printf("PULSE code=%d scoid=%d\n", (int)msg.pulse.code, (int)msg.pulse.scoid);
                break;
            }
            continue;
        }
        if (msg.type == _IO_CONNECT) {
            printf("CONNECT pid=%d scoid=%d reply=EOK\n", (int)info.pid, (int)info.scoid);
            MsgReply(rcvid, EOK, NULL, 0);
            continue;
        }
        if (msg.type == GATE_MSG_PING && info.msglen >= (ssize_t)sizeof msg.ping) {
            gate_reply_t reply = { msg.ping.value, ++count };
            printf("MSG type=0x%x pid=%d scoid=%d value=%u\n", (unsigned)msg.type, (int)info.pid, (int)info.scoid,
                   (unsigned)msg.ping.value);
            MsgReply(rcvid, EOK, &reply, sizeof reply);
            continue;
        }
        printf("OTHER type=0x%x pid=%d scoid=%d reply=ENOSYS\n", (unsigned)msg.type, (int)info.pid, (int)info.scoid);
        MsgError(rcvid, ENOSYS);
    }
}

static int run_client(void)
{
    int coid = -1;
    for (int i = 0; i < 50 && coid == -1; i++) {
        coid = name_open(GATE_NAME, 0);
        if (coid == -1) usleep(100000);
    }
    if (coid == -1) {
        printf("ERROR role=client name_open: %s\n", strerror(errno));
        return 1;
    }
    gate_ping_t ping = { GATE_MSG_PING, 0, 42 };
    gate_reply_t reply = { 0, 0 };
    long status = MsgSend(coid, &ping, sizeof ping, &reply, sizeof reply);
    if (status == -1) {
        printf("ERROR role=client MsgSend: %s\n", strerror(errno));
        return 1;
    }
    printf("SENT role=client pid=%d coid=%d status=%ld reply_value=%u reply_count=%u\n", (int)getpid(), coid, status,
           (unsigned)reply.value, (unsigned)reply.count);
    for (;;) pause(); /* keep the connection open until SIGKILL */
}

int main(int argc, char **argv)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (argc == 2 && strcmp(argv[1], "server") == 0) return run_server();
    if (argc == 2 && strcmp(argv[1], "client") == 0) return run_client();
    fprintf(stderr, "usage: %s server|client\n", argv[0]);
    return 2;
}
