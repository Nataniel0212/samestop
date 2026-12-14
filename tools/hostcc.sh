#!/bin/bash
# Host C compiler for the pure-C unit tests under target/tests (no QNX headers):
#   tools/hostcc.sh target/tests/test_rules.c target/stoplogic/rules.c -o build/host/test_rules
# Runs gcc -std=gnu11 -Wall -Wextra -Werror with the given arguments and creates the
# directory of the -o file. Without gcc it stops and prints the command that installs it; it installs nothing.
set -euo pipefail

if ! command -v gcc >/dev/null 2>&1; then
    echo "hostcc: gcc not found; install it first, for example: apt-get install gcc libc6-dev (as root)" >&2
    exit 1
fi

prev=
for arg in "$@"; do
    if [ "$prev" = "-o" ]; then
        mkdir -p "$(dirname "$arg")"
    fi
    prev=$arg
done

exec gcc -std=gnu11 -Wall -Wextra -Werror -O2 -g "$@"
