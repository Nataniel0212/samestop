#!/bin/bash
# Copy the SameStop target stack to a QNX VM:  tools/deploy.sh <tN | ip-address>   (make deploy VM=tN)
#
#   build/qnx/bin/*  (not the G1 gate programs)       -> /tmp/samestop/bin/
#   slm, slmctl from the QNX SDP target tree          -> /tmp/samestop/bin/  (not on the target's PATH)
#   catalog/samestop-amr_v1.json, target/etc/*.xml    -> /tmp/samestop/conf/
#   target/etc/samestop.ksh                           -> /tmp/samestop/
#   cases/SS-0001-ramp-sag/sessions/*.jsonl           -> /tmp/samestop/sessions/
#
# Files go to /tmp/samestop/.stage first and are then moved into place one at a time
# (rename), so a running program keeps the file it was started from; a changed program
# takes effect when it is restarted (samestop.ksh reset; a changed samestop.xml needs
# samestop.ksh stop + start). Unchanged files are left alone. Prints one line per file.
#
# Environment: VMROOT (/root/qnxvm, VM helper tools/vm.sh), SSH_KEY (/root/.ssh/id_ed25519),
# QNX_SDP (/root/qnx800).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VM=${1:?usage: tools/deploy.sh <tN | ip-address>}
VMROOT=${VMROOT:-/root/qnxvm}
SSH_KEY=${SSH_KEY:-/root/.ssh/id_ed25519}
QNX_SDP=${QNX_SDP:-/root/qnx800}
DST=/tmp/samestop
CASE="$ROOT/cases/SS-0001-ramp-sag"

if [[ $VM =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    IP=$VM
else
    IP=$(VMDIR="$VMROOT/$VM" bash "$VMROOT/tools/vm.sh" ip)
fi
[ -n "$IP" ] || { echo "deploy: no IP address for $VM" >&2; exit 1; }

OPTS=(-i "$SSH_KEY" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=10)

bins=()
for f in "$ROOT"/build/qnx/bin/*; do
    case "$(basename "$f")" in g1*) continue ;; esac
    bins+=("$f")
done
[ ${#bins[@]} -gt 0 ] || { echo "deploy: nothing in build/qnx/bin (make qpp target)" >&2; exit 1; }
for b in samestop-stoplogic samestop-drive samestop-limiter samestopctl samestop-sigtap qpp playback-connector playback-tool; do
    [ -x "$ROOT/build/qnx/bin/$b" ] || { echo "deploy: build/qnx/bin/$b missing (make qpp target)" >&2; exit 1; }
done
SLM_BIN="$QNX_SDP/target/qnx/x86_64/usr/sbin/slm"
SLMCTL_BIN="$QNX_SDP/target/qnx/x86_64/bin/slmctl"
for f in "$SLM_BIN" "$SLMCTL_BIN"; do
    [ -x "$f" ] || { echo "deploy: $f not found (QNX_SDP=$QNX_SDP)" >&2; exit 1; }
done
conf=("$ROOT/catalog/samestop-amr_v1.json" "$ROOT"/target/etc/*.xml)
sessions=("$CASE"/sessions/*.jsonl)

echo "deploy: $VM ($IP) -> $DST"
ssh "${OPTS[@]}" "root@$IP" "rm -rf $DST/.stage; mkdir -p $DST/bin $DST/conf $DST/logs $DST/sessions $DST/.stage/bin $DST/.stage/conf $DST/.stage/top $DST/.stage/sessions" </dev/null
scp -q "${OPTS[@]}" "${bins[@]}" "$SLM_BIN" "$SLMCTL_BIN" "root@$IP:$DST/.stage/bin/"
scp -q "${OPTS[@]}" "${conf[@]}" "root@$IP:$DST/.stage/conf/"
scp -q "${OPTS[@]}" "$ROOT/target/etc/samestop.ksh" "root@$IP:$DST/.stage/top/"
scp -q "${OPTS[@]}" "${sessions[@]}" "root@$IP:$DST/.stage/sessions/"
ssh "${OPTS[@]}" "root@$IP" "ksh -s" <<'KSH'
D=/tmp/samestop
fail=0
for sub in bin conf top sessions; do
    to=$D/$sub
    pre=$sub/
    if [ $sub = top ]; then
        to=$D
        pre=
    fi
    for f in $D/.stage/$sub/*; do
        n=${f##*/}
        if [ ! -f "$f" ]; then
            echo "  MISSING  $pre$n (nothing staged)" >&2
            fail=1
        elif cmp -s "$f" "$to/$n"; then
            echo "  same     $pre$n"
        elif mv -f "$f" "$to/$n"; then
            echo "  updated  $pre$n"
        else
            echo "  FAILED   $pre$n" >&2
            fail=1
        fi
    done
done
chmod 755 $D/bin/* $D/samestop.ksh || fail=1
rm -rf $D/.stage
[ $fail = 0 ] || echo "deploy: some files were not installed" >&2
exit $fail
KSH
