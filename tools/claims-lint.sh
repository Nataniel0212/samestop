#!/bin/bash
# claims-lint: checks published text for statements this project never makes.
#
#   tools/claims-lint.sh [PATH ...]   scan these paths (default: README.md NOTICE docs codelab host/live cases
#                                     recordings/PROVENANCE.md and every *.md in the repo)
#   tools/claims-lint.sh --all        scan the whole repo, code included (informational; this script and its test are
#                                     left out, since they hold the words as data)
#
# Rule: a line is a finding when it holds a timing word (a word about timing, rates or loss, or a figure with a time
# or rate unit) and the same line, the line before or the line after names QPP, the playback tools, SLM, the OS, the
# frames or input samples they move, or the project's own replay chain, stop logic, drive, limiter, restarts, runs or
# batches; or when it compares with another middleware or recorder. A number inside an identifier (a name made of
# letters, digits and underscores) is not a figure. Files: tracked and untracked-not-ignored (git ls-files), text
# only (UTF-8, or UTF-16 with a BOM), *.mcap skipped; gitignored folders (internal det and rt batches,
# stoplogic.diag) are never scanned. There is no allow-list: a line that trips the rule is reworded. The one
# exception is the rule's own recorded time (R55): a duration figure directly followed by "of recorded time" or
# "recorded time", or in a sentence of the same line that says "recorded time", is not a timing word; any other
# figure on that line still is.
#
# Exit status: 0 clean, 1 findings, 2 usage (an unknown option, a PATH that does not exist, --all with a PATH).
# CLAIMS_LINT_ROOT overrides the repo root (tests).
set -euo pipefail
ROOT=${CLAIMS_LINT_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
exec python3 - "$ROOT" "$@" <<'PY'
import os
import re
import subprocess
import sys

DEFAULT_PATHS = ("README.md", "NOTICE", "docs", "codelab", "host/live", "cases", "recordings/PROVENANCE.md")
DEFAULT_GLOBS = ("*.md",)   # git pathspec: every Markdown file in the repo, at any depth
SELF = ("tools/claims-lint.sh", "host/tests/test_claims_lint.py")
SUBJECT_WORDS = ("QPP", "playback", "playback-tool", "playback-connector", "playback-recorder", "SLM", "slmctl", "QNX",
                 "Neutrino", "procnto", "kernel", "scheduler", "io-sock", "frame", "frames", "/dev/signal",
                 "signal service",
                 # R55: the project's own words for what runs, and the OS's
                 "replay", "replays", "replayed", "input sample", "input samples", "stop logic", "stoplogic",
                 "samestop-stoplogic", "limiter", "drive", "restart", "restarts", "restarted", "restarting", "run",
                 "runs", "batch", "batches", "RTOS", "microkernel", "operating system", "MsgSend", "message passing",
                 "context switch", "context switches")
SUBJECT_CASED = ("OS",)
TIMING_WORDS = ("latency", "latencies", "jitter", "throughput", "delivered", "dropped", "skipped", "torn", "lag", "ms",
                "µs", "μs", "millisecond", "milliseconds", "microsecond", "microseconds", "nanosecond", "nanoseconds",
                "frames evaluated", "restart time", "restart duration", "msg/s", "msgs/s", "messages/s", "frames/s",
                "fps", "Hz", "kHz", "lost", "missed", "seconds", "within a second", "under a second",
                "less than a second", "per second", "fraction of a second", "sub-second", "split second",
                "split-second",
                # R55
                "one second", "one-second", "in a second", "minute", "minutes", "hour", "hours", "msec", "msecs",
                "usec", "usecs", "nsec", "nsecs", "per sec", "samples/s", "sample/s", "instant", "instantly",
                "instantaneous", "instantaneously", "immediately")
# a number: whole or decimal, or a leading-dot decimal (.5), not part of an identifier or a dotted name
NUM = r"(?<![A-Za-z0-9_.])(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
# digits and a sub-second unit (also inside an identifier), or a number and a time or rate unit, with a space, a
# hyphen (90-second) or nothing between; the unit is not followed by a letter, digit or underscore
TIMING_FIGURE = (r"(?:[0-9]+(?:\.[0-9]+)?[ -]?(?:us|ns|ms|µs|μs)"
                 rf"|{NUM}[ -]?(?:s|sec|secs|seconds?|msecs?|usecs?|nsecs?|mins?|minutes?|hrs?|hours?|Hz|kHz|fps))"
                 r"(?![A-Za-z0-9_])")
RATE_FIGURE = rf"{NUM} ?(?:[A-Za-z]+ ?)?/ ?s(?:ec)?(?![A-Za-z0-9_])"            # 50/s, 50 samples/s, 20 msgs / sec
SPAN_FIGURE = rf"{NUM} (?:input )?(?:samples?|frames?) (?:after|later)(?![A-Za-z0-9_])"   # back 12 samples after
# DDS and its implementations; the ROS 2 recorder however it is spelled (rosbag, rosbag2, ros2 bag, ROS 2 bag, ros2bag)
COMPARISON = (r"(?<![A-Za-z0-9_])(?:ros\s*2?\s*bag2?|(?:fast|cyclone)[ -]?dds|dds)(?![A-Za-z0-9_])",)
B, E = r"(?<![A-Za-z0-9_])", r"(?![A-Za-z0-9_])"


def words(ws, flags):
    alt = "|".join(re.escape(w) for w in sorted(ws, key=len, reverse=True))
    return re.compile(f"{B}(?:{alt}){E}", flags)


SUBJECT = (words(SUBJECT_WORDS, re.I), words(SUBJECT_CASED, 0))
FIGURES = tuple(re.compile(p, re.I) for p in (TIMING_FIGURE, RATE_FIGURE, SPAN_FIGURE))
TIMING_WORD = words(TIMING_WORDS, re.I)
DURATION_WORDS = {"seconds", "minute", "minutes", "hour", "hours", "one second", "one-second"}
COMPARISON = tuple(re.compile(p, re.I) for p in COMPARISON)
RECORDED = re.compile(r"recorded time", re.I)
RECORDED_NEXT = re.compile(r"[ ]*(?:of[ ]+)?recorded time", re.I)
SENTENCE_END = re.compile(r"[.!?;](?=\s|$)|\|")


def first(patterns, line):
    hits = [m for m in (p.search(line) for p in patterns) if m]
    return min(hits, key=lambda m: m.start()).group(0) if hits else None


def sentence(line, start, end):
    """the sentence of line that holds line[start:end]: between the sentence ends (. ! ? ; then a space or the end of
    the line, or a table bar |) around it"""
    a, b = 0, len(line)
    for m in SENTENCE_END.finditer(line):
        if m.end() <= start:
            a = m.end()
        elif m.start() >= end:
            b = m.start()
            break
    return line[a:b]


def recorded_time(line, m):
    """R55: a duration in the rule's own recorded time, said so in the same clause or sentence"""
    return bool(RECORDED_NEXT.match(line, m.end()) or RECORDED.search(sentence(line, m.start(), m.end())))


def timing(line):
    """the earliest timing word or figure on the line that is not in recorded time, or None"""
    figures = [m for p in FIGURES for m in p.finditer(line)]
    exempt = [m for m in figures if recorded_time(line, m)]
    hits = [m for m in figures if m not in exempt]
    for m in TIMING_WORD.finditer(line):
        inside = any(x.start() <= m.start() and m.end() <= x.end() for x in exempt)
        if not inside and not (m.group(0).lower() in DURATION_WORDS and recorded_time(line, m)):
            hits.append(m)
    return min(hits, key=lambda m: (m.start(), -len(m.group(0)))).group(0) if hits else None


def text_of(data):
    """the file's text, or None for a binary file (a NUL byte in its first 8 KiB, unless it is UTF-16 with a BOM)"""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8-sig", "replace")


def usage(msg):
    print(f"claims-lint: {msg}", file=sys.stderr)
    print("usage: tools/claims-lint.sh [--all] [PATH ...]", file=sys.stderr)
    sys.exit(2)


root, args = sys.argv[1], sys.argv[2:]
scan_all = "--all" in args
paths = [a for a in args if a != "--all"]
for a in paths:
    if a.startswith("-"):
        usage(f"unknown option {a}")
if scan_all and paths:
    usage("--all takes no PATH")
for p in paths:
    if not os.path.exists(os.path.join(root, p)):
        usage(f"{p} does not exist")
if scan_all:
    paths = ["."]
elif not paths:
    paths = [p for p in DEFAULT_PATHS if os.path.exists(os.path.join(root, p))] + list(DEFAULT_GLOBS)
files = []
if paths:
    r = subprocess.run(["git", "-C", root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *paths],
                       capture_output=True)
    if r.returncode != 0:
        usage(f"git ls-files failed in {root}: {r.stderr.decode('utf-8', 'replace').strip()}")
    files = sorted(set(f for f in r.stdout.decode("utf-8", "replace").split("\0") if f))
findings, scanned, hit_files = [], 0, set()
for rel in files:
    path = os.path.join(root, rel)
    if rel.endswith(".mcap") or (scan_all and rel in SELF) or not os.path.isfile(path):
        continue
    with open(path, "rb") as f:
        text = text_of(f.read())
    if text is None:
        continue
    scanned += 1
    lines = text.split("\n")
    for i, line in enumerate(lines):
        t = timing(line)
        if t:
            s = None
            for j in (i, i - 1, i + 1):
                if 0 <= j < len(lines):
                    s = first(SUBJECT, lines[j])
                    if s:
                        break
            if s:
                findings.append(f'{rel}:{i + 1}: timing word "{t}" near "{s}": {line.strip()[:160]}')
                hit_files.add(rel)
                continue
        c = first(COMPARISON, line)
        if c:
            findings.append(f'{rel}:{i + 1}: comparison "{c}": {line.strip()[:160]}')
            hit_files.add(rel)
for x in findings:
    print(x)
if findings:
    print(f"claims-lint: {len(findings)} finding(s) in {len(hit_files)} file(s)")
    sys.exit(1)
print(f"claims-lint: clean ({scanned} files)")
PY
