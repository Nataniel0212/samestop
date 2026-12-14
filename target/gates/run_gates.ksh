#!/bin/ksh
# G1 gate checks on the QNX 8.0 target (throwaway). Run as root on the VM:
#   ksh run_gates.ksh [dir]          dir defaults to /tmp/samestop-gate
# Needs dir/bin/{g1a_prio,g1b_disconnect,g1c_shm,g1d_timer}, dir/conf/gates.xml, and
# slm/slmctl on PATH or in dir/bin. Logs go to dir/logs/.
# Starts its own SLM instance /dev/slm-samestop-gate, runs G1d first (idle timer
# window), then G1a, G1b and G1c, prints one "G1x PASS|FAIL ..." line per gate and
# cleans up: SLM instance and gate processes stopped, /dev/shmem/samestop-gate
# removed, dir left in place. Exit status 0 only if all four gates pass.

G=${1:-/tmp/samestop-gate}
B=$G/bin
L=$G/logs
INST=/dev/slm-samestop-gate
SHM=/dev/shmem/samestop-gate
PROCS="g1a_prio g1b_disconnect g1c_shm g1d_timer"
SLM=slm; [ -x $B/slm ] && SLM=$B/slm
SLMCTL=slmctl; [ -x $B/slmctl ] && SLMCTL=$B/slmctl
SLMPID=
CPID=

# wait_n <file> <ERE> <count> [tenths]: wait until <count> lines match (default 10 s)
wait_n() {
    wn_i=0
    while [ $wn_i -lt ${4:-100} ]; do
        wn_c=$(grep -Ec "$2" "$1" 2>/dev/null)
        [ "${wn_c:-0}" -ge "$3" ] && return 0
        wn_i=$((wn_i + 1))
        sleep 0.1
    done
    return 1
}
# last <file> <ERE>: last matching line; nth <file> <ERE> <n>: n-th matching line
last() { grep -E "$2" "$1" 2>/dev/null | tail -1; }
nth() { grep -E "$2" "$1" 2>/dev/null | sed -n "$3p"; }
# field <line> <key>: value of " key=value" in line
field() { echo " $1" | sed -n "s/.* $2=\([^ ]*\).*/\1/p"; }
show() { echo "   $1: $2"; }

# Stop our SLM instance (never any other slm), every gate process, remove the shm block.
stop_all() {
    if [ -n "$CPID" ]; then
        kill -KILL $CPID 2>/dev/null
        CPID=
    fi
    if [ -e $INST ]; then
        [ -n "$SLMPID" ] || SLMPID=$(cat $G/slm.pid 2>/dev/null)
        [ -n "$SLMPID" ] && kill -TERM $SLMPID 2>/dev/null
        sa_i=0
        while [ -e $INST ] && [ $sa_i -lt 50 ]; do
            sleep 0.1
            sa_i=$((sa_i + 1))
        done
    fi
    for p in $PROCS; do slay -Q -f -s KILL $p >/dev/null 2>&1; done
    rm -f $SHM $G/slm.pid
}

trap 'stop_all; exit 3' INT TERM HUP

mkdir -p $L
stop_all # leftovers from an aborted run
if [ -e $INST ]; then
    echo "ERROR $INST exists and was not started from $G (slm.pid missing); stop it first"
    exit 2
fi
rm -f $L/g1*.log $L/g1*.err $L/g1a.gen $L/slm.out

echo "== start: $SLM -n $INST -R 20/min $G/conf/gates.xml"
$SLM -n $INST -R 20/min $G/conf/gates.xml </dev/null >$L/slm.out 2>&1 &
SLMPID=$!
echo $SLMPID >$G/slm.pid

# ---- G1d first, while nothing else is happening on the target
echo "== G1d: 50 Hz timer_create(CLOCK_MONOTONIC, SIGEV_PULSE) into the MsgReceive loop, 10 s idle"
if wait_n $L/g1d.log '^RESULT ' 1 200; then
    show g1d.log "$(last $L/g1d.log '^START ')"
    R=$(last $L/g1d.log '^RESULT ')
    show g1d.log "$R"
    cyc=$(field "$R" cycles)
    late=$(field "$R" late_ticks)
    if [ "${cyc:-0}" -ge 495 ] && [ "${cyc:-0}" -le 505 ] && [ "${late:-1}" -eq 0 ]; then G1D=PASS; else G1D=FAIL; fi
    G1D="$G1D cycles=$cyc late_ticks=$late (pass: cycles 495-505, late_ticks 0)"
else
    G1D="FAIL no RESULT line: $(last $L/g1d.log '.') $(last $L/g1d.err '.')"
fi
echo "== slmctl listall -v"
$SLMCTL -n $INST "listall -v" 2>&1 | sed 's/^/   /'

# ---- G1a
echo "== G1a: SLM restart keeps 40f and runmask 0x1 after SIGKILL"
G1A=PASS
EV=
if wait_n $L/g1a.log '^START gen=1 ' 1; then
    show g1a.log "$(last $L/g1a.log '^START gen=1 ')"
else
    G1A=FAIL
    EV=" gen 1 did not start: $(last $L/g1a.log '.') $(last $L/g1a.err '.')"
fi
for k in 2 3; do
    [ $G1A = PASS ] || break
    slay -Q -f -s KILL g1a_prio >/dev/null 2>&1
    echo "   slay -s KILL g1a_prio"
    if ! wait_n $L/g1a.log "^START gen=$k " 1; then
        G1A=FAIL
        EV="$EV gen $k did not start: $(last $L/g1a.log '.') $(last $L/g1a.err '.')"
        break
    fi
    S=$(last $L/g1a.log "^START gen=$k ")
    show g1a.log "$S"
    pid=$(field "$S" pid)
    P=$(pidin -p $pid -F "%a %b %N %p %J %i" 2>&1)
    echo "$P" | sed 's/^/   pidin: /'
    pprio=$(echo "$P" | awk -v p=$pid '$1 == p && !($4 in s) { s[$4] = 1; o = o (o ? "," : "") $4 } END { print o }')
    prm=$(echo "$P" | awk '/Runmask/ && !($NF in s) { s[$NF] = 1; o = o (o ? "," : "") $NF } END { print o }')
    spol=$(field "$S" policy)
    sprio=$(field "$S" prio)
    srm=$(field "$S" runmask)
    EV="$EV gen$k: self $spol/$sprio/runmask=$srm, pidin $pprio runmask=$prm;"
    if [ "$spol" != FIFO ] || [ "$sprio" != 40 ] || [ "$srm" != 0x1 ] || [ "$pprio" != 40f ] \
        || [ "$prm" != 0x00000001 ]; then
        G1A=FAIL
    fi
done
G1A="$G1A$EV"

# ---- G1b
echo "== G1b: name_attach server gets _PULSE_CODE_DISCONNECT when its client is SIGKILLed"
if ! wait_n $L/g1b.log '^START role=server ' 1; then
    G1B="FAIL server did not start: $(last $L/g1b.log '.') $(last $L/g1b.err '.')"
else
    show g1b.log "$(last $L/g1b.log '^START role=server ')"
    $B/g1b_disconnect client </dev/null >$L/g1b_client.log 2>&1 &
    CPID=$!
    if ! wait_n $L/g1b_client.log '^SENT ' 1 50 || ! wait_n $L/g1b.log "^MSG .* pid=$CPID " 1 50; then
        G1B="FAIL client pid=$CPID: $(last $L/g1b_client.log '.') / server: $(last $L/g1b.log '.')"
    else
        # The server answers _IO_CONNECT with EOK if one arrives. A CONNECT that is not
        # answered EOK fails the gate; no CONNECT at all is recorded, not failed.
        CON=$(last $L/g1b.log "^CONNECT pid=$CPID ")
        MSG=$(last $L/g1b.log "^MSG .* pid=$CPID ")
        SENT=$(last $L/g1b_client.log '^SENT ')
        scoid=$(field "$MSG" scoid)
        [ -n "$CON" ] && show g1b.log "$CON"
        show g1b.log "$MSG"
        show g1b_client.log "$SENT"
        case "$CON" in
        "") io_connect="none received" ;;
        *reply=EOK) io_connect="answered EOK" ;;
        *) io_connect="NOT answered EOK" ;;
        esac
        # slay's exit status is the number of processes it acted on, not success/failure
        slay -Q -m pid -s KILL $CPID >/dev/null 2>&1
        echo "   slay -s KILL client pid=$CPID"
        if wait_n $L/g1b.log "^PULSE code=_PULSE_CODE_DISCONNECT scoid=$scoid\$" 1 50; then
            DIS=$(last $L/g1b.log "^PULSE code=_PULSE_CODE_DISCONNECT scoid=$scoid\$")
            show g1b.log "$DIS"
            if [ "$io_connect" != "NOT answered EOK" ] && [ "$(field "$SENT" status)" = 0 ] \
                && [ "$(field "$SENT" reply_value)" = 42 ]; then
                G1B=PASS
            else
                G1B=FAIL
            fi
            G1B="$G1B MsgSend status=$(field "$SENT" status) reply_value=$(field "$SENT" reply_value); _IO_CONNECT: $io_connect; after SIGKILL of client: '$DIS'"
        else
            G1B="FAIL no _PULSE_CODE_DISCONNECT for scoid=$scoid: $(last $L/g1b.log '^PULSE ')"
        fi
    fi
    wait $CPID 2>/dev/null
    CPID=
fi

# ---- G1c
echo "== G1c: latch in /dev/shmem/samestop-gate survives SIGKILL; rm gives a new block"
G1C=FAIL
if ! wait_n $L/g1c.log '^LATCH ' 1; then
    G1C="FAIL gen 1 did not latch: $(last $L/g1c.log '.') $(last $L/g1c.err '.')"
else
    S1=$(nth $L/g1c.log '^START ' 1)
    show g1c.log "$S1"
    show g1c.log "$(nth $L/g1c.log '^LATCH ' 1)"
    LS=$(ls -l $SHM 2>&1)
    show "ls -l" "$LS"
    slay -Q -f -s KILL g1c_shm >/dev/null 2>&1
    echo "   slay -s KILL g1c_shm"
    if ! wait_n $L/g1c.log '^LATCH ' 2; then
        G1C="FAIL no restart after SIGKILL: $(last $L/g1c.log '.')"
    else
        S2=$(nth $L/g1c.log '^START ' 2)
        show g1c.log "$S2"
        rm $SHM
        echo "   rm $SHM"
        slay -Q -f -s KILL g1c_shm >/dev/null 2>&1
        echo "   slay -s KILL g1c_shm"
        if ! wait_n $L/g1c.log '^LATCH ' 3; then
            G1C="FAIL no restart after rm + SIGKILL: $(last $L/g1c.log '.')"
        else
            S3=$(nth $L/g1c.log '^START ' 3)
            show g1c.log "$S3"
            k1="$(field "$S1" fresh_block)/$(field "$S1" restored_latched)/$(field "$S1" mode)"
            k2="$(field "$S2" gen)/$(field "$S2" fresh_block)/$(field "$S2" restored_latched)"
            k3="$(field "$S3" gen)/$(field "$S3" fresh_block)/$(field "$S3" restored_latched)"
            EV="first start fresh_block/restored_latched/mode=$k1; after SIGKILL gen/fresh_block/restored_latched=$k2; after rm gen/fresh_block/restored_latched=$k3"
            case "$LS" in ?rw-------*) mode_ok=1 ;; *) mode_ok=0 ;; esac
            if [ "$k1" = 1/0/0600 ] && [ "$k2" = 2/0/1 ] && [ "$k3" = 1/1/0 ] && [ $mode_ok = 1 ]; then
                G1C="PASS $EV"
            else
                G1C="FAIL $EV (ls mode ok=$mode_ok)"
            fi
        fi
    fi
fi

echo "== slm.out"
sed 's/^/   /' $L/slm.out

stop_all
left=$(pidin -f an 2>/dev/null | grep -c "${G#/}/bin/") # pidin prints paths without the leading /
[ -e $INST ] && inst=LEFT || inst=stopped
[ -e $SHM ] && shm=LEFT || shm=removed
echo "== cleanup: $INST $inst, gate processes left=$left, $SHM $shm"

echo "== results"
echo "G1a $G1A"
echo "G1b $G1B"
echo "G1c $G1C"
echo "G1d $G1D"

fails=0
for r in "$G1A" "$G1B" "$G1C" "$G1D"; do
    case "$r" in PASS*) ;; *) fails=$((fails + 1)) ;; esac
done
exit $fails
