# Source this file: it loads the QNX SDP and exports SAMESTOP_ROOT and QNX_BIN.
SAMESTOP_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export SAMESTOP_ROOT
# shellcheck disable=SC1091
source "${QNX_SDP:-/root/qnx800}/qnxsdp-env.sh" >/dev/null
unset NAME
export QNX_BIN="$SAMESTOP_ROOT/build/qnx/bin"
