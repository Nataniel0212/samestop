#!/usr/bin/env python3
"""SameStop live view bridge (Python standard library only).

    python3 host/live/bridge.py [--vm t4] [--host 127.0.0.1] [--port 8765] [--case SS-0001] [--summary PATH]
                                [--replay FILE]

Runs samestop-sigtap on the QNX target over one long-lived ssh session
(`on -C 1 -p 8r /tmp/samestop/bin/samestop-sigtap`), keeps the latest value of every
signal sigtap reports and serves them to the live page (host/live/page.html). The link is
up from the first value line after sigtap's header line. When the ssh session ends, the
page is told the link is down and the bridge connects again: 1 s later after a session
that brought a value line, otherwise (no header, or an E line right after it, as while the
stack is reset) after a wait that doubles up to 30 s. ssh's stdin is held open and never
written, so sigtap sees EOF and exits when the bridge goes away. The target's address
comes from the VM helper (`VMDIR=/root/qnxvm/<vm> bash /root/qnxvm/tools/vm.sh ip`); --vm
also takes an IPv4 address.

Kill-at's own log line (R53): while a replay is running on the target (Replay.Seq from 1 to
below Replay.FrameCount, and changing) and its KILL line is not known yet, the bridge watches
/tmp/samestop/logs/killat.log: one ssh session on the sigtap session's own connection (each
sigtap ssh is the OpenSSH ControlMaster of a ControlPath of its own, so the watch needs no new
ssh login on the target, and without that master there is no watch: ProxyCommand=false makes
the watch's ssh fail rather than log in should the master be gone) runs a loop on CPU1 at
priority 8, off the replay chain's CPU, that reads the log once per KILL_POLL_S
(KILL_WATCH_CMD). The watch ends once the line is known, the replay stops or the link goes
down. reset empties that log before qpp starts again, and a line is used only after a read of
this replay found none (a line already there may be the previous run's) and only when its
sample is not ahead of Replay.Seq. The line's requested and actual input samples go to the
page once per replay (a lower Replay.Seq starts a new one): the page anchors the restart there
when it did not see the drive's HOLD first. The ControlPath sockets live in a folder
/tmp/samestop-bridge-*, removed when the bridge ends on Ctrl-C or SIGTERM.

HTTP, on HOST:PORT (--host, default 127.0.0.1: this machine only; an IPv6 address such as
:: takes IPv6 and IPv4 clients):
    GET /            the page (page.html, read on every request)
    GET /snapshot    {"k":"snap","s":{name: value},"link":bool,"expected":{"rec","rule","stop"},
                      "history":[[seq, volts], ...],"connects":n,
                      "kill":{"requested","actual"}|null}
    GET /events      Server-Sent Events: the snapshot first, then
                     {"k":"v","n":name,"v":value}, {"k":"link","up":bool},
                     {"k":"expected","rec":...,"rule":...,"stop":...},
                     {"k":"kill","requested":n,"actual":m},
                     and a ": ka" comment when nothing else was sent for 5 s.
                     A client that falls more than CLIENT_QUEUE_MAX events behind is
                     disconnected; the browser connects again and gets a fresh snapshot.
    GET /case        the case: {"k":"case","id","dir","title","synthetic","frame_period_ms",
                     "battery_threshold_v","v2_hold_ms","recs"} from its case.yaml
    GET /timeline?rec=R
                     one session of the case, read from sessions/R.jsonl at start:
                     {"k":"timeline","rec","recording_id","synthetic","last_seq",
                      "voltage":[one value per input sample 0..last_seq],
                      "phases":[{"seq","name"}],"field_stop":{"seq","code"}|null,
                      "expected":{"v1","v2"},"session_sha256"}; 404 for an unknown R
    GET /summary     the bytes of the --summary file (a batch summary, schema
                     samestop.summary/1), read and checked on every request; 404 without
                     --summary or when the file no longer passes the check
Everything else is 404.

Values: "true"/"false" become booleans, integer and finite decimal texts numbers, anything
else stays text. history holds the last 600 [Replay.Seq, Battery.Voltage] pairs (the newest
Seq when the voltage arrived) and is cleared when Seq goes back. expected is the stop sample
the case's oracle expects (cases/<case>[-*]/sessions/expected.json) for the recording
(Replay.RecordingId before ".mcap#") and the rule (Services.StopLogic.Variant); stop null
means no stop is expected, all three null mean the recording or rule is not known.

The timeline's voltage[k] is the latest finite Robot.Battery.Voltage at the Robot.Replay.Seq = k
line of the session (null before the first value); phases lists every change of
Robot.Mission.Phase (repeats left out); field_stop is the first input sample >= 1 at which
Robot.Field.DriveFaultCode turns non-zero.

The case, every session and the --summary file are checked before anything is served; a
failure is reported on stderr and the bridge exits with status 2.

--replay FILE is for tests only: no VM is contacted, and the lines of FILE are fed once,
starting when the first /events client has its snapshot. Three directives are understood:
    #wait client    wait until one more /events client has subscribed, then go on
    #link down      tell the clients the link is down (a value line after the next H line
                    brings it up)
    #killat LINE    LINE is added to the kill-at log of the replay, and the log so far is
                    read as the bridge reads the target's
Any other line starting with "#" is refused at start.
"""
import argparse
import glob
import hashlib
import json
import math
import os
import queue
import re
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]

HISTORY_LEN = 600
KEEPALIVE = b": ka\n\n"
KEEPALIVE_IDLE_S = 5
BATCH_MAX = 200
CLIENT_QUEUE_MAX = 5000
RECONNECT_S = 1
RECONNECT_MAX_S = 30
SUMMARY_SCHEMA = "samestop.summary/1"
REPLAY_DIRECTIVES = ("#link down", "#wait client")
REPLAY_KILLAT = "#killat "
SIGTAP_CMD = "on -C 1 -p 8r /tmp/samestop/bin/samestop-sigtap"
KILL_POLL_S = 1        # kill-at's log is read at most this often
KILL_WATCH_OK, KILL_WATCH_FAIL = "#ok", "#fail"   # the watch's line after each read of the log (kill-at never writes #)
KILL_WATCH_CMD = ("on -C 1 -p 8r ksh -c 'while :; do if cat /tmp/samestop/logs/killat.log; then echo \"" + KILL_WATCH_OK
                  + "\"; else echo \"" + KILL_WATCH_FAIL + "\"; fi; sleep " + str(KILL_POLL_S) + "; done'")
REPLAY_IDLE_S = 5      # Replay.Seq unchanged this long: no replay is running
SSH_KEY = "/root/.ssh/id_ed25519"
VMROOT = "/root/qnxvm"

_INT = re.compile(r"-?[0-9]+")
_FLOAT = re.compile(r"-?([0-9]+\.[0-9]*|\.[0-9]+|[0-9]+)([eE][-+]?[0-9]+)?")
_IDX = re.compile(r"[0-9]+")
_IPV4 = re.compile(r"[0-9]{1,3}(\.[0-9]{1,3}){3}")
_IPV4_IN_TEXT = re.compile(r"(?<![0-9.])[0-9]{1,3}(?:\.[0-9]{1,3}){3}(?![0-9.])")
_NO_EXPECTED = {"rec": None, "rule": None, "stop": None}
# kill-at's whole KILL line (samestopctl: "KILL requested=%u actual=%u pid=%d"), anchored at both ends (R65): a line
# read half-written, which the watch's KILL_WATCH_OK completes on the same line ("actual=15#ok"), never matches
_KILL_LINE = re.compile(r"^KILL requested=([0-9]+) actual=([0-9]+) pid=[0-9]+$", re.M)
_NOKILL_LINE = re.compile(r"^NOKILL ", re.M)
_CASE_KEY = re.compile(r"^(id|title|synthetic|frame_period_ms|battery_threshold_v|v2_hold_ms):[ \t]*(.*?)[ \t]*$", re.M)
_CASE_KEYS = ("id", "title", "synthetic", "frame_period_ms", "battery_threshold_v", "v2_hold_ms")
_POS_INT = re.compile(r"[0-9]+")
_DECIMAL = re.compile(r"[0-9]+(\.[0-9]+)?")

P_SEQ_BEGIN = "Robot.Replay.SeqBegin"
P_SEQ = "Robot.Replay.Seq"
P_VOLTAGE = "Robot.Battery.Voltage"
P_PHASE = "Robot.Mission.Phase"
P_FAULT = "Robot.Field.DriveFaultCode"
P_RECORDING = "Robot.Replay.RecordingId"
P_SYNTHETIC = "Robot.Replay.Synthetic"


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def parse_line(line):
    """One sigtap line -> ("H", [names]) | ("S", text) | ("V", idx, text) | ("E", word, detail) | None."""
    line = line.rstrip("\r\n")
    head, _, rest = line.partition(" ")
    if head == "H":
        return ("H", rest.split())
    if head == "S":
        return ("S", rest)
    if head not in ("V", "E"):
        return None
    parts = line.split(" ", 2)
    if len(parts) < 2:
        return None
    text = parts[2] if len(parts) > 2 else ""
    if head == "E":
        return ("E", parts[1], text)
    if not _IDX.fullmatch(parts[1]):
        return None
    return ("V", int(parts[1]), text)


def convert(text):
    """sigtap value text -> bool, int, finite float, or the text itself."""
    if text == "true":
        return True
    if text == "false":
        return False
    if _INT.fullmatch(text):
        return int(text)
    if _FLOAT.fullmatch(text):
        value = float(text)
        if math.isfinite(value):
            return value
    return text


def find_case_dir(case, root=ROOT):
    """The one case folder cases/<case>/ or cases/<case>-*/ holding sessions/expected.json; SystemExit(2) otherwise."""
    cases = Path(root) / "cases"
    dirs = [cases / case] + sorted(cases.glob(glob.escape(case) + "-*"))
    found = [d for d in dirs if (d / "sessions" / "expected.json").is_file()]
    if len(found) != 1:
        log(f"bridge: case {case}: need exactly one of cases/{case}/ or cases/{case}-*/ with sessions/expected.json "
            f"under {root}, found: {', '.join(str(d / 'sessions' / 'expected.json') for d in found) or 'none'}")
        raise SystemExit(2)
    return found[0]


def load_expected(case, root=ROOT):
    """The expected.json of the one case folder cases/<case>/ or cases/<case>-*/; SystemExit(2) otherwise."""
    with open(find_case_dir(case, root) / "sessions" / "expected.json", encoding="utf-8") as f:
        return json.load(f)


def _unquote(text):
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


def _case_fields(text):
    """The six column-0 scalars of a case.yaml text, converted; ValueError(what) if one is missing or bad."""
    raw = {}
    for m in _CASE_KEY.finditer(text):
        key = m.group(1)
        if key in raw:
            raise ValueError(f"case.yaml has {key}: more than once")
        raw[key] = _unquote(m.group(2))
    for key in _CASE_KEYS:
        if key not in raw:
            raise ValueError(f"case.yaml has no {key}:")
    for key in ("id", "title"):
        if not raw[key]:
            raise ValueError(f"case.yaml {key}: is empty")
    if raw["synthetic"] not in ("true", "false"):
        raise ValueError(f"case.yaml synthetic: must be true or false, not {raw['synthetic']!r}")
    out = {"id": raw["id"], "title": raw["title"], "synthetic": raw["synthetic"] == "true"}
    for key in ("frame_period_ms", "v2_hold_ms"):
        if not _POS_INT.fullmatch(raw[key]) or int(raw[key]) <= 0:
            raise ValueError(f"case.yaml {key}: must be a positive integer, not {raw[key]!r}")
        out[key] = int(raw[key])
    if not _DECIMAL.fullmatch(raw["battery_threshold_v"]):
        raise ValueError(f"case.yaml battery_threshold_v: must be a decimal number, not {raw['battery_threshold_v']!r}")
    out["battery_threshold_v"] = float(raw["battery_threshold_v"])
    return out


def load_case(case, root=ROOT):
    """The /case object for the case folder find_case_dir resolves; SystemExit(2) if its case.yaml does not pass."""
    case_dir = find_case_dir(case, root)
    try:
        fields = _case_fields((case_dir / "case.yaml").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        log(f"bridge: case {case}: {e}")
        raise SystemExit(2)
    recs = sorted(p.stem for p in (case_dir / "sessions").glob("*.jsonl"))
    return {"k": "case", "id": fields["id"], "dir": case_dir.name, "title": fields["title"],
            "synthetic": fields["synthetic"], "frame_period_ms": fields["frame_period_ms"],
            "battery_threshold_v": fields["battery_threshold_v"], "v2_hold_ms": fields["v2_hold_ms"], "recs": recs}


def _finite_number(v):
    return type(v) in (int, float) and math.isfinite(v)


def build_timeline(path, rec, entry):
    """The /timeline object of one session file; ValueError("<file>:<line>: <what>") if it is malformed."""
    path = Path(path)
    data = path.read_bytes()
    voltage, phases = [], []
    seq_begin = None
    volts = None
    fault = None
    field_stop = None
    recording_id = synthetic = None

    def bad(n, what):
        return ValueError(f"{path}:{n}: {what}")

    try:
        lines = data.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        raise bad(0, "not UTF-8") from None

    for n, line in enumerate(lines, 1):
        try:
            ev = json.loads(line)
        except ValueError:
            raise bad(n, "not JSON") from None
        if not isinstance(ev, dict) or "path" not in ev or "value" not in ev:
            raise bad(n, "not an object with path and value")
        p, v = ev["path"], ev["value"]
        if p == P_SEQ_BEGIN:
            if type(v) is not int:
                raise bad(n, f"{P_SEQ_BEGIN} {v!r} is not an integer")
            seq_begin = v
        elif p == P_SEQ:
            if type(v) is not int or v != seq_begin or v != len(voltage):
                raise bad(n, f"{P_SEQ} {v!r} does not follow {P_SEQ_BEGIN} {seq_begin!r} as input sample {len(voltage)}")
            voltage.append(volts)
        elif p == P_VOLTAGE:
            if _finite_number(v):
                volts = v
        elif p == P_PHASE:
            if not isinstance(v, str) or seq_begin is None:
                raise bad(n, f"{P_PHASE} {v!r} is not a name inside an input sample")
            if not phases or phases[-1]["name"] != v:
                phases.append({"seq": seq_begin, "name": v})
        elif p == P_FAULT:
            if type(v) is not int or seq_begin is None:
                raise bad(n, f"{P_FAULT} {v!r} is not an integer inside an input sample")
            if field_stop is None and seq_begin >= 1 and v != 0 and fault == 0:
                field_stop = {"seq": seq_begin, "code": v}
            fault = v
        elif p == P_RECORDING:
            if not isinstance(v, str):
                raise bad(n, f"{P_RECORDING} {v!r} is not text")
            recording_id = v
        elif p == P_SYNTHETIC:
            if type(v) is not bool:
                raise bad(n, f"{P_SYNTHETIC} {v!r} is not true or false")
            synthetic = v
    end = len(lines)
    if not voltage:
        raise bad(end, f"no {P_SEQ} line")
    if recording_id is None:
        raise bad(end, f"no {P_RECORDING}")
    if synthetic is None:
        raise bad(end, f"no {P_SYNTHETIC}")
    return {"k": "timeline", "rec": rec, "recording_id": recording_id, "synthetic": synthetic,
            "last_seq": len(voltage) - 1, "voltage": voltage, "phases": phases, "field_stop": field_stop,
            "expected": {"v1": entry["v1"], "v2": entry["v2"]}, "session_sha256": hashlib.sha256(data).hexdigest()}


def load_timelines(case_dir, table):
    """{rec: timeline} for every sessions/*.jsonl of case_dir; SystemExit(2) if one is malformed or not in table."""
    out = {}
    for path in sorted(Path(case_dir).joinpath("sessions").glob("*.jsonl")):
        rec = path.stem
        entry = table.get(rec) if isinstance(table, dict) else None
        if not isinstance(entry, dict) or "v1" not in entry or "v2" not in entry:
            log(f"bridge: session {path}: no v1/v2 entry for {rec} in expected.json")
            raise SystemExit(2)
        try:
            out[rec] = build_timeline(path, rec, entry)
        except (OSError, ValueError) as e:
            log(f"bridge: session {e}")
            raise SystemExit(2)
    return out


def _no_constant(name):
    raise ValueError(f"{name} is not JSON")


def read_summary(path):
    """The bytes of a batch summary file if it passes the schema check; ValueError(reason) otherwise."""
    try:
        data = Path(path).read_bytes()
    except OSError as e:
        raise ValueError(f"cannot read: {e.strerror or e}") from None
    try:
        obj = json.loads(data, parse_constant=_no_constant)
    except ValueError as e:
        raise ValueError(f"not JSON: {e}") from None
    if not isinstance(obj, dict) or obj.get("schema") != SUMMARY_SCHEMA:
        raise ValueError(f"schema is not {SUMMARY_SCHEMA}")
    classes = obj.get("classes")
    if not isinstance(classes, list):
        raise ValueError("classes is not a list")
    for i, c in enumerate(classes):
        if not isinstance(c, dict) or not isinstance(c.get("runs"), list):
            raise ValueError(f"classes[{i}] is not an object with a list runs")
    return data


def load_replay(path):
    """The lines of a --replay file (with newlines); SystemExit(2) on an unknown directive or a read error."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines(keepends=True)
    except (OSError, ValueError) as e:
        log(f"bridge: --replay {path}: {e}")
        raise SystemExit(2)
    for n, line in enumerate(lines, 1):
        if line.startswith("#") and line.rstrip("\r\n") not in REPLAY_DIRECTIVES and \
                not line.startswith(REPLAY_KILLAT):
            log(f"bridge: --replay {path}:{n}: unknown directive")
            raise SystemExit(2)
    return lines


def next_delay(delay, connected):
    """The wait before the next ssh attempt: RECONNECT_S after a session that brought a value line,
    otherwise twice the last wait, at most RECONNECT_MAX_S."""
    if connected:
        return float(RECONNECT_S)
    return float(min(RECONNECT_MAX_S, delay * 2))


def expected_for(table, recording_id, variant):
    """{"rec","rule","stop"} for a RecordingId and rule; all three None when either is not known."""
    if not isinstance(recording_id, str) or variant not in ("v1", "v2"):
        return dict(_NO_EXPECTED)
    rec, sep, _ = recording_id.partition(".mcap#")
    entry = table.get(rec) if sep and rec else None
    if not isinstance(entry, dict) or variant not in entry:
        return dict(_NO_EXPECTED)
    stop = entry[variant]
    if stop is not None and type(stop) is not int:
        return dict(_NO_EXPECTED)
    return {"rec": rec, "rule": variant, "stop": stop}


def _is_int(v):
    return type(v) is int


def _is_number(v):
    return type(v) in (int, float)


class LiveState:
    """The latest value of every signal, fed one sigtap line at a time. Not locked: Hub locks it."""

    def __init__(self, table):
        self.table = table
        self.names = []
        self.values = {}
        self.link = False
        self.connects = 0
        self.header = False   # a header line was read and no value line after it yet
        self.seq_at = None    # time.monotonic() when Replay.Seq last changed
        self.kill = None      # {"requested", "actual"} of this replay's KILL line, once used
        self.kill_clean = False   # kill-at's log was read without a KILL line during this replay
        self.kill_done = False    # nothing more to read in this replay (line used, NOKILL, or a line from before)
        self.seq = None
        self.history = deque(maxlen=HISTORY_LEN)
        self.expected = dict(_NO_EXPECTED)

    def on_line(self, line, now=None):
        """Applies one sigtap line; returns the events it causes (a list of dicts)."""
        return self.apply(parse_line(line), now)

    def apply(self, p, now=None):
        """Applies one parsed sigtap line (parse_line's result) read at now (time.monotonic() if None); returns the
        events it causes."""
        if p is None:
            return []
        if p[0] == "H":
            self.names = p[1]
            self.header = True
            return []
        if p[0] != "V":
            return []
        _, idx, text = p
        if idx >= len(self.names):
            return []
        events = []
        if self.header:   # the session's first value line: the link is up
            self.header = False
            self.connects += 1
            events += self.set_link(True)
        name, value = self.names[idx], convert(text)
        self.values[name] = value
        events.append({"k": "v", "n": name, "v": value})
        if name == "Replay.Seq" and _is_int(value):
            if self.seq is not None and value < self.seq:   # a new run
                self.history.clear()
                self.kill, self.kill_clean, self.kill_done = None, False, False
            if value != self.seq:
                self.seq_at = time.monotonic() if now is None else now
            self.seq = value
        elif name == "Battery.Voltage" and _is_number(value):
            self.history.append([self.seq or 0, value])
        elif name in ("Replay.RecordingId", "Services.StopLogic.Variant"):
            exp = expected_for(self.table, self.values.get("Replay.RecordingId"),
                               self.values.get("Services.StopLogic.Variant"))
            if exp != self.expected:
                self.expected = exp
                events.append({"k": "expected", **exp})
        return events

    def set_link(self, up):
        """Sets the link state; one link event if it changed."""
        if self.link == up:
            return []
        self.link = up
        return [{"k": "link", "up": up}]

    def kill_wanted(self, now):
        """Whether kill-at's log is worth reading at now (time.monotonic()): the link is up, a replay is running
        (Replay.Seq from 1 to below Replay.FrameCount, changed less than REPLAY_IDLE_S ago) and nothing settled this
        replay's KILL line yet."""
        fc = self.values.get("Replay.FrameCount")
        return (self.link and not self.kill_done and _is_int(self.seq) and _is_int(fc) and 1 <= self.seq < fc
                and self.seq_at is not None and now - self.seq_at < REPLAY_IDLE_S)

    def kill_read(self, text):
        """Applies one read of kill-at's log (its text, None if the read failed); returns the events it causes: one
        kill event the first time this replay's KILL line is used. A KILL line is used only after a read of this
        replay without one, and only when its actual sample is not ahead of Replay.Seq; a KILL line found by the
        first read of a replay, or a NOKILL line, ends the reading for this replay."""
        if text is None or self.kill_done:
            return []
        m = _KILL_LINE.search(text)
        if m is None:
            if _NOKILL_LINE.search(text):
                self.kill_done = True
            else:
                self.kill_clean = True
            return []
        actual = int(m.group(2))
        if not self.kill_clean:
            self.kill_done = True
            return []
        if not _is_int(self.seq) or actual > self.seq:
            return []
        self.kill = {"requested": int(m.group(1)), "actual": actual}
        self.kill_done = True
        return [{"k": "kill", **self.kill}]

    def snapshot(self):
        return {"k": "snap", "s": dict(self.values), "link": self.link, "expected": dict(self.expected),
                "history": [list(p) for p in self.history], "connects": self.connects,
                "kill": None if self.kill is None else dict(self.kill)}


def sse_frame(obj):
    """One Server-Sent Events data frame (compact JSON; NaN and infinity are refused)."""
    return b"data: " + json.dumps(obj, separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n\n"


def _compact(obj):
    return json.dumps(obj, separators=(",", ":"), allow_nan=False).encode("utf-8")


class Hub:
    """The state, the /events clients (one bounded queue of frames each) and the lock over both."""

    def __init__(self, state):
        self.state = state
        self.lock = threading.Lock()
        self.subscribed = threading.Condition(self.lock)
        self.clients = set()
        self.subscriptions = 0
        self.first_client = threading.Event()
        self.ip = None    # the target's address of the current sigtap session (tap_loop)
        self.mux = None   # the ControlPath of that session's ssh connection while sigtap's output runs, else None

    def _send(self, events):
        for e in events:
            frame = sse_frame(e)
            for q in list(self.clients):
                try:
                    q.put_nowait(frame)
                except queue.Full:
                    # too far behind: disconnect it; None tells its /events handler to end the stream
                    self.clients.discard(q)
                    while True:
                        try:
                            q.get_nowait()
                        except queue.Empty:
                            break
                    q.put_nowait(None)

    def feed(self, line):
        """Applies one sigtap line and sends its events; returns the parsed line."""
        p = parse_line(line)
        if p is not None and p[0] in ("S", "E"):
            log("sigtap: " + line.rstrip("\r\n"))
        with self.lock:
            self._send(self.state.apply(p))
        return p

    def link(self, up):
        with self.lock:
            self._send(self.state.set_link(up))

    def kill_wanted(self):
        with self.lock:
            return self.state.kill_wanted(time.monotonic())

    def kill_read(self, text):
        """Applies one read of kill-at's log and sends its events."""
        with self.lock:
            self._send(self.state.kill_read(text))

    def subscribe(self):
        """(snapshot, queue): the queue gets every frame fed after the snapshot was taken."""
        q = queue.Queue(maxsize=CLIENT_QUEUE_MAX)
        with self.lock:
            snap = self.state.snapshot()
            self.clients.add(q)
            self.subscriptions += 1
            self.subscribed.notify_all()
        return snap, q

    def unsubscribe(self, q):
        with self.lock:
            self.clients.discard(q)

    def wait_subscriptions(self, n, timeout=None):
        """Waits until subscribe() has been called at least n times; False if the timeout passed first."""
        with self.lock:
            return self.subscribed.wait_for(lambda: self.subscriptions >= n, timeout)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    hub = None  # these four are set by make_server
    case_body = None
    timeline_bodies = {}
    summary_path = None

    def log_message(self, format, *args):
        pass

    def _send_body(self, body, content_type):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlsplit(self.path)
        path = url.path
        if path in ("/", "/index.html"):
            self._send_body((HERE / "page.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/snapshot":
            with self.hub.lock:
                snap = self.hub.state.snapshot()
            self._send_body(_compact(snap), "application/json")
        elif path == "/events":
            self._events()
        elif path == "/case" and self.case_body is not None:
            self._send_body(self.case_body, "application/json")
        elif path == "/timeline" and parse_qs(url.query).get("rec", [None])[0] in self.timeline_bodies:
            self._send_body(self.timeline_bodies[parse_qs(url.query)["rec"][0]], "application/json")
        elif path == "/summary" and self.summary_path is not None:
            try:
                body = read_summary(self.summary_path)
            except ValueError as e:
                log(f"bridge: /summary: {e}")
                self.send_error(404)
                return
            self._send_body(body, "application/json")
        else:
            self.send_error(404)

    def _events(self):
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        snap, q = self.hub.subscribe()  # registered before the snapshot is written: nothing fed later is lost
        self.hub.first_client.set()
        try:
            self.wfile.write(sse_frame(snap))
            self.wfile.flush()
            while True:
                try:
                    frame = q.get(timeout=KEEPALIVE_IDLE_S)
                except queue.Empty:
                    self.wfile.write(KEEPALIVE)
                    self.wfile.flush()
                    continue
                frames, ended = [], False
                while True:
                    if frame is None:  # disconnected by Hub._send
                        ended = True
                        break
                    frames.append(frame)
                    if len(frames) >= BATCH_MAX:
                        break
                    try:
                        frame = q.get_nowait()
                    except queue.Empty:
                        break
                if frames:
                    self.wfile.write(b"".join(frames))
                    self.wfile.flush()
                if ended:
                    break
        except OSError:
            pass  # the client went away
        finally:
            self.hub.unsubscribe(q)


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):   # no name lookup of the address
        socketserver.TCPServer.server_bind(self)
        self.server_name = "localhost"
        self.server_port = self.server_address[1]


class _DualStackServer(_Server):
    address_family = socket.AF_INET6

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


def make_server(hub, port, host="127.0.0.1", *, case=None, timelines=None, summary_path=None):
    """HTTP server for hub on host:port (an IPv6 host gets a socket that also takes IPv4); call serve_forever().
    case and timelines are serialised here, once; summary_path is read on every /summary request."""
    attrs = {"hub": hub,
             "case_body": None if case is None else _compact(case),
             "timeline_bodies": {rec: _compact(tl) for rec, tl in (timelines or {}).items()},
             "summary_path": None if summary_path is None else Path(summary_path)}
    handler = type("LiveHandler", (_Handler,), attrs)
    return (_DualStackServer if ":" in host else _Server)((host, port), handler)


def _ssh(*opts):
    return ["ssh", "-i", SSH_KEY, "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
            "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=5", "-o", "BatchMode=yes",
            *opts]


def tap_command(ip, mux=None):
    """sigtap over ssh; with mux, the ssh connection is the master of ControlPath mux (the kill-at watch shares it)"""
    shared = ["-o", "ControlMaster=yes", "-o", "ControlPath=" + mux] if mux is not None else []
    return _ssh(*shared, "root@" + ip, SIGTAP_CMD)


def master_check_command(ip, mux):
    """exits 0 only while the master of ControlPath mux runs"""
    return _ssh("-o", "ControlPath=" + mux, "-O", "check", "root@" + ip)


def kill_watch_command(ip, mux):
    """the kill-at watch: a session on the connection of ControlPath mux. A session on a running master never uses
    ProxyCommand; should the master be gone (the sigtap session ending after open_kill_watch's check), ssh would log
    in on its own, and ProxyCommand=false makes it fail instead (R65)"""
    return _ssh("-o", "ControlMaster=no", "-o", "ControlPath=" + mux, "-o", "ProxyCommand=false", "root@" + ip,
                KILL_WATCH_CMD)


def open_kill_watch(hub):
    """A watch of kill-at's log on the current sigtap session's connection: (lines, close), lines its output lines
    (each read of the log, then KILL_WATCH_OK, or KILL_WATCH_FAIL if the read failed), close() ends it. None when
    there is no sigtap session or its connection's master does not run (ssh would otherwise log in again)."""
    ip, mux = hub.ip, hub.mux
    if ip is None or mux is None:
        return None
    try:
        r = subprocess.run(master_check_command(ip, mux), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=10)
        if r.returncode != 0:
            return None
        proc = subprocess.Popen(kill_watch_command(ip, mux), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None

    def close():
        proc.kill()
        proc.wait()
        proc.stdout.close()
    return (raw.decode("utf-8", "replace") for raw in proc.stdout), close


def kill_loop(hub, open_watch):
    """While hub's state wants kill-at's log, keeps one watch of it open (open_watch(hub): (lines, close) or None, see
    open_kill_watch) and hands each read to hub; closes the watch once hub no longer wants the log (the line is known,
    the replay stopped, the link went down). Looks again KILL_POLL_S after a watch ends or when none is wanted.
    Never returns."""
    while True:
        w = open_watch(hub) if hub.kill_wanted() else None
        if w is not None:
            lines, close = w
            try:
                read = []
                for line in lines:
                    line = line.rstrip("\r\n")
                    if line not in (KILL_WATCH_OK, KILL_WATCH_FAIL):
                        read.append(line + "\n")
                        continue
                    hub.kill_read("".join(read) if line == KILL_WATCH_OK else None)
                    read = []
                    if not hub.kill_wanted():
                        break
            finally:
                close()
        time.sleep(KILL_POLL_S)


def resolve_ip(vm):
    """An IPv4 literal as given, or the first IPv4 address the VM helper prints for /root/qnxvm/<vm>; None if none."""
    if _IPV4.fullmatch(vm):
        return vm
    try:
        out = subprocess.run(["bash", f"{VMROOT}/tools/vm.sh", "ip"], env=dict(os.environ, VMDIR=f"{VMROOT}/{vm}"),
                             stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = _IPV4_IN_TEXT.search(out)
    return m.group(0) if m else None


def tap_loop(hub, vm, mux_dir=None):
    """Runs sigtap over ssh, feeds its lines, and connects again after it ends. Each session's ssh connection is the
    master of a ControlPath of its own in mux_dir (a new temporary folder if None), shared by the kill-at watch.
    Never returns."""
    if mux_dir is None:
        mux_dir = tempfile.mkdtemp(prefix="samestop-bridge-")
    delay = float(RECONNECT_S)
    sessions = 0
    while True:
        ip = resolve_ip(vm)
        if ip is None:
            hub.link(False)
            log(f"bridge: no IPv4 address for {vm}, trying again")
            delay = next_delay(delay, False)
            time.sleep(delay)
            continue
        sessions += 1
        mux = os.path.join(mux_dir, f"tap{sessions}")
        hub.ip = ip
        try:
            proc = subprocess.Popen(tap_command(ip, mux), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        except OSError as e:
            hub.link(False)
            log(f"bridge: cannot start ssh: {e}, trying again")
            delay = next_delay(delay, False)
            time.sleep(delay)
            continue
        hub.mux = mux
        saw_value = False
        for raw in proc.stdout:
            p = hub.feed(raw.decode("utf-8", "replace"))
            if p is not None and p[0] == "V":
                saw_value = True
        hub.mux = None
        hub.link(False)   # now: a kill-at watch still open keeps ssh's connection until it sees the link down
        rc = proc.wait()
        proc.stdin.close()
        proc.stdout.close()
        log(f"bridge: sigtap link ended (rc {rc}), reconnecting")
        delay = next_delay(delay, saw_value)
        time.sleep(delay)


def replay(hub, lines):
    """Tests only: feeds lines once, starting when the first /events client has its snapshot.
    "#wait client" waits for one more subscription; "#link down" tells the clients the link is down;
    "#killat LINE" adds LINE to the replay's kill-at log and reads the log so far."""
    need = 1
    killat = ""
    hub.wait_subscriptions(need)
    for line in lines:
        directive = line.rstrip("\r\n")
        if directive.startswith(REPLAY_KILLAT):
            killat += directive[len(REPLAY_KILLAT):] + "\n"
            hub.kill_read(killat)
        elif directive == "#wait client":
            need += 1
            hub.wait_subscriptions(need)
        elif directive == "#link down":
            hub.link(False)
        else:
            hub.feed(line)
    log("bridge: replay file fed")


def make_parser():
    ap = argparse.ArgumentParser(prog="bridge.py", description="SameStop live view bridge (sigtap over ssh -> SSE)")
    ap.add_argument("--vm", default="t4", help="VM name under /root/qnxvm, or the target's IPv4 address (default t4)")
    ap.add_argument("--host", default="127.0.0.1",
                    help="address the HTTP server listens on (default 127.0.0.1, this machine only; :: for every "
                         "IPv6 and IPv4 address)")
    ap.add_argument("--port", type=int, default=8765, help="HTTP port (default 8765)")
    ap.add_argument("--case", default="SS-0001", help="case whose expected.json gives the expected stop (default SS-0001)")
    ap.add_argument("--summary", metavar="PATH", help="batch summary (summary.json) served on /summary")
    ap.add_argument("--replay", metavar="FILE", help="tests only: feed FILE instead of contacting a VM")
    return ap


def _terminated(signum, frame):
    raise KeyboardInterrupt


def main(argv=None):
    a = make_parser().parse_args(argv)
    case_dir = find_case_dir(a.case)
    table = load_expected(a.case)
    case = load_case(a.case)
    timelines = load_timelines(case_dir, table)
    summary_path = None
    if a.summary:
        summary_path = Path(os.path.abspath(a.summary))
        try:
            read_summary(summary_path)
        except ValueError as e:
            log(f"bridge: --summary {a.summary}: {e}")
            raise SystemExit(2)
    lines = load_replay(a.replay) if a.replay else None
    hub = Hub(LiveState(table))
    mux_dir = srv = None
    previous = signal.signal(signal.SIGTERM, _terminated)   # SIGTERM ends the bridge the way Ctrl-C does (R60)
    try:
        if lines is not None:
            worker = threading.Thread(target=replay, args=(hub, lines), daemon=True)
            source = f"replay of {a.replay}"
        else:
            mux_dir = tempfile.mkdtemp(prefix="samestop-bridge-")
            worker = threading.Thread(target=tap_loop, args=(hub, a.vm, mux_dir), daemon=True)
            threading.Thread(target=kill_loop, args=(hub, open_kill_watch), daemon=True).start()
            source = f"sigtap on {a.vm}"
        srv = make_server(hub, a.port, a.host, case=case, timelines=timelines, summary_path=summary_path)
        worker.start()
        shown = f"[{a.host}]" if ":" in a.host else a.host
        log(f"bridge: http://{shown}:{srv.server_address[1]}/ ({source})")
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if srv is not None:
            srv.server_close()
        if mux_dir is not None:
            shutil.rmtree(mux_dir, ignore_errors=True)
        signal.signal(signal.SIGTERM, previous)
    return 0


if __name__ == "__main__":
    sys.exit(main())
