#!/bin/bash
# Fetch and build QPP (QNX POSIX Publish Subscribe Service) v1.1.0 from upstream.
# Idempotent. Output tree: third_party/qpp/ (gitignored). Not part of this repo.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="$HERE/qpp"
URL="https://github.com/qnx/qnx-posix-publish-subscribe"
TAG="v1.1.0"
PIN="b5ca892f37464bea4ff88db3fdbbb2cc651da6a8"   # the commit tag v1.1.0 must resolve to
SDP="${QNX_SDP:-/root/qnx800}"

if [ ! -d "$DEST/.git" ]; then
    git clone "$URL" "$DEST"
fi
cd "$DEST"
git rev-parse --verify --quiet "refs/tags/$TAG" >/dev/null || git fetch --tags origin
COMMIT="$(git rev-parse "$TAG^{commit}")"
case "$COMMIT" in
    "$PIN") ;;
    *) echo "fetch-qpp: tag $TAG resolves to $COMMIT, expected $PIN; refusing to build" >&2; exit 1 ;;
esac
git checkout --quiet "$TAG"

# shellcheck disable=SC1091
source "$SDP/qnxsdp-env.sh" >/dev/null
unset NAME
make OSLIST=nto CPULIST=x86_64
echo "fetch-qpp: built $TAG @ $COMMIT"
