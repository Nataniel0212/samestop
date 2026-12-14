#!/bin/ksh
# SameStop target control script. Runs on the QNX target as root:
#   ksh /tmp/samestop/samestop.ksh start                    start SLM instance /dev/slm-samestop (conf/samestop.xml)
#   ksh /tmp/samestop/samestop.ksh stop                     stop it and every process started from /tmp/samestop/bin
#   ksh /tmp/samestop/samestop.ksh reset <run_id> <rule>    fresh stack for one run (rule v1 or v2), then wait-ready
#   ksh /tmp/samestop/samestop.ksh status                   components, priorities, shm block, main signals
#                                                           (exit 1 unless every component is ACTIVE)
#
# Layout (make deploy): /tmp/samestop/{samestop.ksh, bin/, conf/, logs/, sessions/}.
# slm and slmctl are called from /tmp/samestop/bin (they are not on the target's PATH).
#
# reset, in this order (every step is checked; the first failure ends it with exit 1):
#   1. stop what is left of a previous run: playback-tool and samestopctl processes
#   2. stop the services (every component but qpp, last configured first: stoplogic,
#      limiter, drive, connector) through SLM; their last lines land in the previous run's logs
#   3. empty this run's service logs (stoplogic.log, stoplogic.diag, drive.log, killat.log,
#      limiter.log, limiter.diag) and the stderr files of the services and kill-at (stoplogic.err,
#      limiter.err, drive.err, connector.err, killat.err): their writers were stopped in steps 1-2.
#      Remove qpp.err: qpp still runs here, and step 5 restarts it with a new qpp.err (samestop.xml).
#      qpp.out, slm.out and the other logs are left alone. Remove /dev/shmem/samestop-state (the
#      operator's reset: the only thing that clears a latched stop)
#   4. write conf/rule and conf/run_id and read them back
#   5. slmctl "restart qpp" (a fresh Signal Service with catalog defaults), then
#      slmctl "start" for each service stopped in step 2
#   6. samestopctl wait-ready <run_id> 20 <rule>: exit status of the reset
#
# Exit status: 0 ok, 1 failed, 2 usage.

K=/tmp/samestop
B=$K/bin
C=$K/conf
L=$K/logs
INST=/dev/slm-samestop
SLM=$B/slm
SLMCTL=$B/slmctl
CTL=$B/samestopctl
SHM=/dev/shmem/samestop-state
# processes of a run that must not outlive step 2 of reset
RUNPROCS="samestop-stoplogic samestop-limiter samestop-drive playback-connector playback-tool samestopctl"
# per-run logs emptied by reset: written only by processes stopped in steps 1-2 (never qpp.*, slm.out)
RUNLOGS="stoplogic.log stoplogic.diag drive.log killat.log limiter.log limiter.diag"
# stderr files emptied with RUNLOGS: their writers (the services but qpp, and kill-at) are stopped in
# steps 1-2, as for RUNLOGS. qpp.err is removed instead (step 3).
RUNERRS="stoplogic.err limiter.err drive.err connector.err killat.err"

ss_slm() { $SLMCTL -n $INST "$@"; }

# ss_components: component names in configuration order; ss_services: all but qpp, last configured first
ss_components() { ss_slm "listall -v" 2>/dev/null | awk 'NF { print $1 }'; }
ss_services() { ss_slm "listall -v" 2>/dev/null | awk 'NF && $1 != "qpp" { s = $1 " " s } END { print s }'; }

# ss_listed_state <component>: ACTIVE or INACTIVE (empty if not listed); ss_listed_pid <component>: its pid
ss_listed_state() { ss_slm "listall -v" 2>/dev/null | awk -v c=$1 '$1 == c { print $3 }'; }
ss_listed_pid() { ss_slm "listall -v" 2>/dev/null | awk -v c=$1 '$1 == c { print $5 }'; }

# ss_qpp_restarted: qpp ACTIVE with a pid other than $QPP_OLD
ss_qpp_restarted() {
    sq_pid=$(ss_listed_pid qpp)
    [ "$(ss_listed_state qpp)" = ACTIVE ] && [ -n "$sq_pid" ] && [ "$sq_pid" != "$QPP_OLD" ]
}

# ss_all_active: 0 when every listed component is ACTIVE with a pid
ss_all_active() {
    ss_slm "listall -v" 2>/dev/null | awk 'NF { n++; if ($3 != "ACTIVE" || $5 == "") bad = 1 } END { exit (n == 0 || bad) }'
}

# ss_wait <tenths> <command...>: run command every 0.1 s until it succeeds; 1 on timeout
ss_wait() {
    sw_n=$1
    shift
    sw_i=0
    while [ $sw_i -lt $sw_n ]; do
        "$@" && return 0
        sw_i=$((sw_i + 1))
        sleep 0.1
    done
    return 1
}

# ss_pids [name...]: pids of processes started from $B (all, or only the given executable names)
ss_pids() {
    pidin -f an 2>/dev/null | awk -v names="$*" '
        NR > 1 {
            p = $2; sub("^/", "", p)
            if (substr(p, 1, 17) != "tmp/samestop/bin/") next
            n = substr(p, 18)
            if (names == "") { print $1; next }
            k = split(names, w, " ")
            for (i = 1; i <= k; i++) if (w[i] == n) print $1
        }'
}

# ss_kill_names <signal> [name...]: signal processes started from $B (slay's exit status is a count: not used)
ss_kill_names() {
    sk_sig=$1
    shift
    for sk_p in $(ss_pids "$@"); do
        kill -$sk_sig $sk_p 2>/dev/null
    done
}

ss_none_left() { [ -z "$(ss_pids "$@")" ]; }

# ss_inactive <component...>: 0 when every given component is INACTIVE (1 for an empty list)
ss_inactive() {
    [ $# -gt 0 ] || return 1
    for si_c in "$@"; do
        [ "$(ss_listed_state $si_c)" = INACTIVE ] || return 1
    done
    return 0
}

# ss_err <message>: message on stderr; the caller returns 1
ss_err() { echo "samestop: $*" >&2; }

# ss_start_inactive: slmctl start for every listed component that is not ACTIVE; 1 if nothing is listed
ss_start_inactive() {
    sa_list=$(ss_components)
    if [ -z "$sa_list" ]; then
        ss_err "cannot list the components of $INST"
        return 1
    fi
    for c in $sa_list; do
        [ "$(ss_listed_state $c)" = ACTIVE ] || ss_slm "start $c"
    done
    return 0
}

ss_inst_gone() { [ ! -e $INST ]; }

ss_start() {
    if ! mkdir -p $L; then
        ss_err "cannot create $L"
        return 1
    fi
    if [ -e $INST ]; then
        echo "samestop: $INST is already running"
        ss_start_inactive || return 1
    else
        # leftovers of an instance that did not stop cleanly
        ss_kill_names KILL
        echo "samestop: $SLM -n $INST -R 20/min $C/samestop.xml"
        $SLM -n $INST -R 20/min $C/samestop.xml </dev/null >>$L/slm.out 2>&1 &
        echo $! >$K/slm.pid
    fi
    if ! ss_wait 150 ss_all_active; then
        echo "samestop: not every component is ACTIVE" >&2
        ss_slm "listall -v" >&2
        return 1
    fi
    ss_slm "listall -v"
    return 0
}

ss_stop() {
    if [ -e $INST ]; then
        # the instance stops its components before it exits
        ss_kill_names TERM slm
        ss_wait 50 ss_inst_gone
    fi
    ss_kill_names KILL slm # the supervisor goes first, so nothing killed next is restarted
    ss_kill_names KILL
    ss_wait 30 ss_none_left
    rm -f $K/slm.pid
    if ss_none_left && [ ! -e $INST ]; then
        echo "samestop: stopped"
        return 0
    fi
    echo "samestop: still running:" >&2
    pidin -f an | grep "tmp/samestop/bin/" >&2
    return 1
}

ss_reset() {
    run=$1
    rule=$2
    case "$rule" in
    v1 | v2) ;;
    *)
        echo "samestop: rule must be v1 or v2" >&2
        return 2
        ;;
    esac
    case "$run" in
    "" | *[!A-Za-z0-9._-]*)
        echo "samestop: run_id must be 1-31 characters of A-Z a-z 0-9 . _ -" >&2
        return 2
        ;;
    esac
    if [ ${#run} -gt 31 ]; then
        echo "samestop: run_id must be 1-31 characters of A-Z a-z 0-9 . _ -" >&2
        return 2
    fi
    if ! mkdir -p $L $C; then
        ss_err "cannot create $L and $C"
        return 1
    fi

    # 1. what is left of a previous run
    ss_kill_names KILL playback-tool samestopctl
    # 2. services down, through SLM, dependents first
    if [ -e $INST ]; then
        SERVICES=$(ss_services)
        if [ -z "$SERVICES" ]; then
            ss_err "cannot list the services of $INST"
            return 1
        fi
        for c in $SERVICES; do
            ss_slm "stop $c"
        done
        if ! ss_wait 50 ss_inactive $SERVICES; then
            ss_err "services did not stop"
            ss_slm "listall -v" >&2
            return 1
        fi
    fi
    if ! ss_wait 30 ss_none_left $RUNPROCS; then # not under SLM: no writer may outlive step 2
        ss_kill_names KILL $RUNPROCS
        if ! ss_wait 30 ss_none_left $RUNPROCS; then
            ss_err "still running after SIGKILL:"
            pidin -f an | grep "tmp/samestop/bin/" >&2
            return 1
        fi
    fi
    # 3. per-run service logs and stderr files, qpp.err, and the shm block
    for n in $RUNLOGS $RUNERRS; do
        f=$L/$n
        # cat, not ':': a failed redirection on a special built-in would end the script here
        if ! cat /dev/null >"$f" || [ -s "$f" ]; then
            ss_err "cannot empty $f"
            return 1
        fi
    done
    # qpp still runs: its stderr file is removed, not emptied; step 5 restarts qpp with a new one
    rm -f $L/qpp.err
    if [ -e $L/qpp.err ]; then
        ss_err "cannot remove $L/qpp.err"
        return 1
    fi
    rm -f $SHM
    if [ -e $SHM ]; then
        ss_err "cannot remove $SHM"
        return 1
    fi
    # 4. this run's configuration, read back
    if ! echo "$rule" >$C/rule || ! echo "$run" >$C/run_id || [ "$(cat $C/rule)" != "$rule" ] ||
        [ "$(cat $C/run_id)" != "$run" ]; then
        ss_err "cannot write $C/rule and $C/run_id"
        return 1
    fi
    # 5. fresh Signal Service, then every component that is not ACTIVE is started
    if [ -e $INST ]; then
        QPP_OLD=$(ss_listed_pid qpp)
        ss_slm "restart qpp"
        if ! ss_wait 100 ss_qpp_restarted; then
            ss_err "qpp did not restart"
            ss_slm "listall -v" >&2
            return 1
        fi
        ss_start_inactive || return 1
        if ! ss_wait 150 ss_all_active; then
            ss_err "not every component is ACTIVE"
            ss_slm "listall -v" >&2
            return 1
        fi
    else
        ss_start >/dev/null || return 1
    fi
    # 6. ready for this run, with this rule
    $CTL wait-ready "$run" 20 "$rule"
}

# status: exit 0 only when the instance runs with every component ACTIVE
ss_status() {
    st_rc=0
    echo "== slmctl -n $INST listall -v"
    if [ -e $INST ]; then
        ss_slm "listall -v"
        if ! ss_all_active; then
            echo "(not every component is ACTIVE)"
            st_rc=1
        fi
    else
        echo "$INST not running"
        st_rc=1
    fi
    echo "== pidin (pid tid name priority state)"
    for p in $(ss_pids); do
        pidin -p $p -F "%a %b %N %p %J" 2>/dev/null | awk 'NR > 1'
    done
    echo "== samestopctl status"
    $CTL status
    echo "== signals"
    for s in Robot/Replay/Seq Robot/Safety/StopSeq Robot/Safety/StopReason Robot/Safety/StopActive \
        Robot/Services/StopLogic/Pid Robot/Services/StopLogic/Generation Robot/Services/StopLogic/Variant \
        Robot/Services/Drive/Pid Robot/Model/State Robot/Model/Speed Robot/Model/Distance \
        Robot/Drive/SpeedLimit Robot/Drive/TargetSpeed; do
        printf "  %-38s %s\n" "$s" "$($CTL get $s 2>&1)"
    done
    echo "== conf: rule=$(cat $C/rule 2>/dev/null) run_id=$(cat $C/run_id 2>/dev/null)"
    return $st_rc
}

cmd=$1
[ $# -gt 0 ] && shift
case "$cmd" in
start) ss_start ;;
stop) ss_stop ;;
reset)
    if [ $# -ne 2 ]; then
        echo "usage: samestop.ksh reset <run_id> <v1|v2>" >&2
        exit 2
    fi
    ss_reset "$1" "$2"
    ;;
status) ss_status ;;
*)
    echo "usage: samestop.ksh start | stop | reset <run_id> <v1|v2> | status" >&2
    exit 2
    ;;
esac
exit $?
