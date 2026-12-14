"""Tests of the live view v2 (host/live/bridge.py and page.html): the case, timeline and summary endpoints,
the replay directives, the bounded client queues, the reconnect delay, the fixtures and the page's pinned
ids and texts."""
import hashlib
import http.client
import importlib.util
import io
import json
import math
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from samestop.oracle import expected as oracle_expected

HERE = Path(__file__).resolve().parent
LIVE = HERE.parent / "live"
REPO = HERE.parents[1]
FIX = HERE / "fixtures"
MINI_ROOT = FIX / "case_root"
MINI_DIR = MINI_ROOT / "cases" / "SS-9001-mini"
MINI_JSONL = MINI_DIR / "sessions" / "mini.jsonl"
V1_STREAM = FIX / "sigtap_v1_kill.txt"
V2_STORY = FIX / "sigtap_v2_story.txt"
K2500 = FIX / "sigtap_v1_k2500.txt"
SUMMARY = FIX / "summary_fixture.json"
LONG_CLAIMS = FIX / "summary_long_claims.json"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bridge = _load("samestop_live_bridge_v2", LIVE / "bridge.py")
gen = _load("samestop_gen_summary_fixture", FIX / "gen_summary_fixture.py")

MINI_CASE = {"k": "case", "id": "SS-9001", "dir": "SS-9001-mini", "title": "Mini case for the live view tests",
             "synthetic": True, "frame_period_ms": 20, "battery_threshold_v": 42.0, "v2_hold_ms": 2000, "recs": ["mini"]}
TOP_KEYS = ["schema", "case", "case_id", "case_title", "batch", "purpose", "synthetic", "git_commit", "git_dirty", "tool",
            "catalog_sha256", "mapping_sha256", "mapping_digest", "sessions", "vms", "complete", "totals", "headline",
            "classes"]
HEADLINE = ("ramp_sag v1 (as shipped): STOP at #2010 in 20/20 · ramp_sag v1, killed after the stop: still stopped at "
            "#2010 in 20/20 · ramp_sag v2 (fix): no stop in 19/20 (1 INVALID) · sustained_low v2 (truly low battery): "
            "STOP at #2103 in 18/19 (1 FAIL) · samestop-stoplogic killed mid-replay in 79/79 runs · batch incomplete: "
            "79 of 80 planned runs")


def _mini_copy(tmp_path):
    root = tmp_path / "root"
    shutil.copytree(MINI_ROOT, root)
    return root, root / "cases" / "SS-9001-mini"


def _refuses(fn, *args, **kwargs):
    with pytest.raises(SystemExit) as e:
        fn(*args, **kwargs)
    assert e.value.code == 2


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _get(path, port, host="127.0.0.1"):
    conn = http.client.HTTPConnection(host, port, timeout=10)
    conn.request("GET", path)
    resp = conn.getresponse()
    body = resp.read()
    conn.close()
    return resp, body


def _frames(q):
    """Every SSE frame waiting in a client queue, decoded."""
    out = []
    while not q.empty():
        frame = q.get_nowait()
        assert frame.startswith(b"data: ") and frame.endswith(b"\n\n"), frame
        out.append(json.loads(frame[len(b"data: "):]))
    return out


# ---------------------------------------------------------------- fixtures

def test_summary_fixture_is_generated():
    assert gen.render(gen.build()) == SUMMARY.read_text(encoding="utf-8")


def test_summary_fixture_values():
    s = json.loads(SUMMARY.read_text(encoding="utf-8"))
    assert list(s) == TOP_KEYS
    assert s["totals"] == {"planned": 80, "runs": 79, "pending": 1, "PASS": 77, "FAIL": 1, "INVALID": 1, "killed": 79}
    assert s["complete"] is False
    assert s["vms"] == ["t1", "t2"]
    classes = s["classes"]
    assert [c["id"] for c in classes] == ["rs-v1-k1500", "rs-v1-k2500", "rs-v2-k1500", "sl-v2-k1500"]
    assert [c["claim"] for c in classes] == ["STOP at #2010", "still stopped at #2010", "no stop", "STOP at #2103"]
    assert [c["counts"] for c in classes] == [{"PASS": 20, "FAIL": 0, "INVALID": 0}, {"PASS": 20, "FAIL": 0, "INVALID": 0},
                                             {"PASS": 19, "FAIL": 0, "INVALID": 1}, {"PASS": 18, "FAIL": 1, "INVALID": 0}]
    assert [c["stops"] for c in classes] == [[{"stop": 2010, "count": 20}], [{"stop": 2010, "count": 20}],
                                            [{"stop": None, "count": 19}],
                                            [{"stop": 2103, "count": 18}, {"stop": 2104, "count": 1}]]
    assert [c["killed"] for c in classes] == [20, 20, 20, 19]
    assert [len(c["runs"]) for c in classes] == [20, 20, 20, 19]
    for c in classes:
        for run in c["runs"]:
            n, vm = run["n"], run["vm"]
            assert list(run) == ["n", "run_id", "vm", "result", "stop", "killed", "reason", "path"]
            assert run["run_id"] == f"b1-{n:03d}-{c['id']}-{vm}"
            assert vm == ["t1", "t2"][((n - 1) // 4 + (n - 1) % 4) % 2]
            assert run["path"] == f"runs/{run['run_id']}/"
            assert n != 80
    assert [c["runs"][0]["run_id"] for c in classes] == ["b1-001-rs-v1-k1500-t1", "b1-002-rs-v1-k2500-t2",
                                                         "b1-003-rs-v2-k1500-t1", "b1-004-sl-v2-k1500-t2"]
    assert s["headline"] == HEADLINE


def test_summary_fixtures_carry_only_the_published_invalid_reason():
    """R49/R54: the fixtures' INVALID rows carry the reason new verdicts publish, never a specific input check"""
    from samestop import verdict
    assert gen.INVALID_REASON == verdict.INPUT_CHECK_REASON
    for path in (SUMMARY, LONG_CLAIMS):
        s = json.loads(path.read_text(encoding="utf-8"))
        reasons = {r["reason"] for c in s["classes"] for r in c["runs"] if r["result"] == "INVALID"}
        assert reasons == {verdict.INPUT_CHECK_REASON}, (path.name, reasons)
        assert not re.search(r"frame|gap|tripwire|evaluat", path.read_text(encoding="utf-8"), re.I), path.name


def _claim_text(claim, p, f, i):
    extra = [f"{n} {k}" for n, k in ((f, "FAIL"), (i, "INVALID")) if n]
    return f"{claim} in {p}/{p + f + i}" + (f" ({', '.join(extra)})" if extra else "")


def test_summary_long_claims_fixture():
    assert gen.render(gen.build_long()) == LONG_CLAIMS.read_text(encoding="utf-8")
    s = json.loads(LONG_CLAIMS.read_text(encoding="utf-8"))
    assert list(s) == TOP_KEYS
    assert (s["batch"], s["purpose"], s["complete"]) == ("det-9", "internal", True)
    assert s["totals"] == {"planned": 80, "runs": 80, "pending": 0, "PASS": 0, "FAIL": 40, "INVALID": 40, "killed": 80}
    texts = []
    for c in s["classes"]:
        counts = c["counts"]
        got = _claim_text(c["claim"], counts["PASS"], counts["FAIL"], counts["INVALID"])
        # the longest text the class's claim can have over every PASS/FAIL/INVALID split of 20 runs
        longest = max(len(_claim_text(c["claim"], p, f, 20 - p - f)) for p in range(21) for f in range(21 - p))
        assert len(got) == longest, got
        assert gen.segment(c) == f"{c['short']}: {got}"
        assert f"{c['short']}: {got}" in s["headline"].split(" · ")
        assert len(c["runs"]) == c["planned"] == 20
        for run in c["runs"]:
            assert run["run_id"] == f"det-9-{run['n']:03d}-{c['id']}-{run['vm']}" and len(run["run_id"]) <= 26
        texts.append(got)
    assert texts == ["STOP at #2010 in 0/20 (10 FAIL, 10 INVALID)",
                     "still stopped at #2010 in 0/20 (10 FAIL, 10 INVALID)",
                     "no stop in 0/20 (10 FAIL, 10 INVALID)", "STOP at #2103 in 0/20 (10 FAIL, 10 INVALID)"]


def test_v2_story_fixture():
    v1_first = V1_STREAM.read_text(encoding="utf-8").splitlines()[0]
    lines = V2_STORY.read_text(encoding="utf-8").splitlines(keepends=True)
    assert [x.rstrip("\n") for x in lines if x.startswith("H ")] == [v1_first, v1_first]
    assert [x.rstrip("\n") for x in lines if x.startswith("#")] == ["#wait client", "#wait client", "#link down",
                                                                    "#wait client"]
    state = bridge.LiveState(bridge.load_expected("SS-0001"))
    events = []
    for line in lines:
        text = line.rstrip("\n")
        if text == "#wait client":
            continue
        events += state.set_link(False) if text == "#link down" else state.on_line(line)
    assert [e for e in events if e["k"] == "expected"] == [
        {"k": "expected", "rec": "sustained_low", "rule": "v2", "stop": 2103},
        {"k": "expected", "rec": "ramp_sag", "rule": "v2", "stop": None}]
    assert [e for e in events if e["k"] == "link"] == [{"k": "link", "up": True}, {"k": "link", "up": False},
                                                       {"k": "link", "up": True}]
    snap = state.snapshot()
    assert snap["connects"] == 2
    s = snap["s"]
    assert s["Replay.Seq"] == 2400
    assert s["Services.StopLogic.Generation"] == 1
    assert s["Safety.StopActive"] is False
    assert s["Safety.LowSinceSeq"] == 0
    assert s["Model.State"] == "DRIVE"


def test_v1_k2500_fixture():
    """A restart while the drive is STOPPED: the stop at #2010 and a pause (#wait client), then a new stoplogic pid and
    generation without a HOLD (STOPPED outranks HOLD), a second pause, then the replay's last input sample."""
    lines = K2500.read_text(encoding="utf-8").splitlines(keepends=True)
    assert lines[0] == V1_STREAM.read_text(encoding="utf-8").splitlines(keepends=True)[0]
    assert bridge.load_replay(K2500) == lines
    texts = [x.rstrip("\n") for x in lines]
    assert [t for t in texts if t.startswith("#")] == ["#wait client", "#wait client"]
    assert "V 17 HOLD" not in texts
    pauses = [i for i, t in enumerate(texts) if t == "#wait client"]
    stopped, pid, gen = (texts.index(t) for t in ("V 17 STOPPED", "V 18 172000303", "V 19 2"))
    assert stopped < pauses[0] < pid < gen < pauses[1] < len(texts) - 1
    assert texts[pauses[0] - 1] == "V 0 2400" and texts[pauses[1] - 1] == "V 0 2600"
    last_seq = bridge.load_timelines(bridge.find_case_dir("SS-0001"), bridge.load_expected("SS-0001"))["ramp_sag"]["last_seq"]
    assert texts[-1] == f"V 0 {last_seq}"
    state = bridge.LiveState(bridge.load_expected("SS-0001"))
    events = []
    for line in lines:
        if not line.startswith("#"):
            events += state.on_line(line)
    assert [e for e in events if e["k"] == "expected"] == [{"k": "expected", "rec": "ramp_sag", "rule": "v1", "stop": 2010}]
    s = state.snapshot()["s"]
    assert (s["Model.State"], s["Safety.StopSeq"], s["Safety.StopActive"]) == ("STOPPED", 2010, True)
    assert (s["Services.StopLogic.Pid"], s["Services.StopLogic.Generation"], s["Replay.Seq"]) == (172000303, 2, last_seq)


def test_mini_case_matches_the_oracle():
    table = json.loads((MINI_DIR / "sessions" / "expected.json").read_text(encoding="utf-8"))
    assert oracle_expected(str(MINI_JSONL)) == table["mini"]


# ---------------------------------------------------------------- case and timelines

def test_load_case():
    case = bridge.load_case("SS-9001", MINI_ROOT)
    assert case == MINI_CASE
    assert list(case) == list(MINI_CASE)
    real = bridge.load_case("SS-0001")
    assert list(real) == list(MINI_CASE)
    assert real["id"] == "SS-0001"
    assert real["dir"] == "SS-0001-ramp-sag"
    assert real["synthetic"] is True
    assert real["frame_period_ms"] == 20
    assert real["battery_threshold_v"] == 42.0
    assert real["v2_hold_ms"] == 2000
    assert real["recs"] == ["ramp_sag", "sustained_low"]
    assert isinstance(real["title"], str) and real["title"]


def test_load_case_refuses(tmp_path):
    edits = {
        "no v2_hold_ms": lambda t: t.replace("v2_hold_ms: 2000\n", ""),
        "second id": lambda t: t + "id: SS-9002\n",
        "period text": lambda t: t.replace("frame_period_ms: 20", "frame_period_ms: twenty"),
        "synthetic yes": lambda t: t.replace("synthetic: true", "synthetic: yes"),
    }
    for i, (what, edit) in enumerate(edits.items()):
        root, case_dir = _mini_copy(tmp_path / str(i))
        yaml = case_dir / "case.yaml"
        text = yaml.read_text(encoding="utf-8")
        changed = edit(text)
        assert changed != text, what
        yaml.write_text(changed, encoding="utf-8", newline="\n")
        _refuses(bridge.load_case, "SS-9001", root)


def test_timeline_mini():
    tls = bridge.load_timelines(bridge.find_case_dir("SS-9001", MINI_ROOT), bridge.load_expected("SS-9001", MINI_ROOT))
    assert list(tls) == ["mini"]
    want = {"k": "timeline", "rec": "mini", "recording_id": "mini.mcap#00000001", "synthetic": True, "last_seq": 6,
            "voltage": [None, 45.0, 41.5, 41.5, 43.0, 43.0, 44.0],
            "phases": [{"seq": 0, "name": "TRAVEL_EMPTY"}, {"seq": 2, "name": "RAMP_CLIMB"},
                       {"seq": 5, "name": "TRAVEL_LOADED"}],
            "field_stop": {"seq": 4, "code": 49}, "expected": {"v1": 2, "v2": None},
            "session_sha256": _sha256(MINI_JSONL)}
    assert tls["mini"] == want
    assert list(tls["mini"]) == list(want)


SEQ3 = '{"path": "Robot.Replay.Seq", "value": 3, "ts": 60}\n'
BEGIN3 = '{"path": "Robot.Replay.SeqBegin", "value": 3, "ts": 60}\n'


def test_timeline_latest_finite_voltage(tmp_path):
    root, case_dir = _mini_copy(tmp_path)
    path = case_dir / "sessions" / "mini.jsonl"
    text = path.read_text(encoding="utf-8")
    assert SEQ3 in text
    nan = '{"path": "Robot.Battery.Voltage", "value": NaN, "ts": 60}\n'
    path.write_text(text.replace(SEQ3, nan + SEQ3), encoding="utf-8", newline="\n")
    tl = bridge.load_timelines(case_dir, bridge.load_expected("SS-9001", root))["mini"]
    assert tl["voltage"][3] == 41.5
    json.dumps(tl, allow_nan=False)


def test_timeline_refuses_bad_sessions(tmp_path):
    edits = {
        "not json": lambda t: t + "not json\n",
        "not an object": lambda t: t + "[1, 2]\n",
        "missing Seq 3": lambda t: t.replace(SEQ3, ""),
        "SeqBegin 7": lambda t: t.replace(BEGIN3, BEGIN3.replace('"value": 3', '"value": 7')),
    }
    for i, (what, edit) in enumerate(edits.items()):
        root, case_dir = _mini_copy(tmp_path / str(i))
        path = case_dir / "sessions" / "mini.jsonl"
        text = path.read_text(encoding="utf-8")
        changed = edit(text)
        assert changed != text, what
        path.write_text(changed, encoding="utf-8", newline="\n")
        _refuses(bridge.load_timelines, case_dir, bridge.load_expected("SS-9001", root))


def test_real_timelines():
    case = bridge.load_case("SS-0001")
    table = bridge.load_expected("SS-0001")
    case_dir = bridge.find_case_dir("SS-0001")
    tls = bridge.load_timelines(case_dir, table)
    assert list(tls) == case["recs"]
    for rec, tl in tls.items():
        voltage = tl["voltage"]
        assert len(voltage) == tl["last_seq"] + 1
        for v in voltage:
            assert v is None or (type(v) in (int, float) and math.isfinite(v)), v
        assert tl["phases"][0]["seq"] == 0
        assert tl["recording_id"].startswith(rec + ".mcap#")
        assert tl["synthetic"] is True
        assert tl["session_sha256"] == _sha256(case_dir / "sessions" / f"{rec}.jsonl")
        assert tl["expected"] == {"v1": table[rec]["v1"], "v2": table[rec]["v2"]}
        for e in tl["expected"].values():
            if e is not None:
                assert voltage[e] < 42.0, (rec, e)


# ---------------------------------------------------------------- summary, HTTP, start-up refusals

def test_read_summary(tmp_path):
    assert bridge.read_summary(SUMMARY) == SUMMARY.read_bytes()
    ok = tmp_path / "ok.json"
    ok.write_text('{"schema":"samestop.summary/1","classes":[{"runs":[]}]}', encoding="utf-8")
    assert bridge.read_summary(ok) == ok.read_bytes()
    bad = [
        '{"schema":"samestop.summary/0","classes":[]}',
        '{"schema":"samestop.summary/1","classes":{}}',
        '{"schema":"samestop.summary/1","classes":[{"id":"x"}]}',
        '{"schema":"samestop.summary/1","classes":[1]}',
        "not json",
    ]
    for i, text in enumerate(bad):
        p = tmp_path / f"bad{i}.json"
        p.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError):
            bridge.read_summary(p)
    with pytest.raises(ValueError):
        bridge.read_summary(tmp_path / "missing.json")


def _serve(srv):
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


def test_http_v2_endpoints(tmp_path):
    table = bridge.load_expected("SS-9001", MINI_ROOT)
    case = bridge.load_case("SS-9001", MINI_ROOT)
    tls = bridge.load_timelines(bridge.find_case_dir("SS-9001", MINI_ROOT), table)
    summary = tmp_path / "summary.json"
    shutil.copyfile(SUMMARY, summary)
    hub = bridge.Hub(bridge.LiveState(table))
    srv = bridge.make_server(hub, 0, case=case, timelines=tls, summary_path=summary)
    port = _serve(srv)
    try:
        resp, body = _get("/case", port)
        assert resp.status == 200
        assert resp.getheader("Content-Type") == "application/json"
        assert json.loads(body) == MINI_CASE
        resp, body = _get("/timeline?rec=mini", port)
        assert resp.status == 200
        assert json.loads(body) == tls["mini"]
        for path in ("/timeline?rec=nope", "/timeline", "/now", "/stats"):
            assert _get(path, port)[0].status == 404, path
        resp, body = _get("/summary", port)
        assert resp.status == 200
        assert resp.getheader("Content-Type") == "application/json"
        assert body == SUMMARY.read_bytes()
        summary.write_text('{"schema":"x"}', encoding="utf-8")
        assert _get("/summary", port)[0].status == 404
        shutil.copyfile(SUMMARY, summary)
        resp, body = _get("/summary", port)
        assert resp.status == 200 and body == SUMMARY.read_bytes()
    finally:
        srv.shutdown()
        srv.server_close()
    srv = bridge.make_server(hub, 0)
    port = _serve(srv)
    try:
        for path in ("/case", "/timeline?rec=mini", "/summary"):
            assert _get(path, port)[0].status == 404, path
    finally:
        srv.shutdown()
        srv.server_close()


def test_refusals_at_start(tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text('{"schema":"x"}', encoding="utf-8")
    _refuses(bridge.main, ["--replay", str(V1_STREAM), "--port", "0", "--summary", str(bad)])
    assert "bridge: --summary" in capsys.readouterr().err
    pause = tmp_path / "pause.txt"
    pause.write_text("H Replay.Seq\n#pause\nV 0 1\n", encoding="utf-8")
    _refuses(bridge.load_replay, pause)
    assert "bridge: --replay" in capsys.readouterr().err
    lines = bridge.load_replay(V2_STORY)
    assert all(x.endswith("\n") for x in lines)
    assert len([x for x in lines if x.startswith("#")]) == 4


# ---------------------------------------------------------------- hub, replay, reconnect

def _wait_until(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def test_replay_directives():
    hub = bridge.Hub(bridge.LiveState({}))
    lines = ["H Replay.Seq\n", "V 0 1\n", "#wait client\n", "#link down\n", "H Replay.Seq\n", "V 0 2\n"]
    worker = threading.Thread(target=bridge.replay, args=(hub, lines), daemon=True)
    worker.start()
    _, q1 = hub.subscribe()
    assert _wait_until(lambda: hub.state.values.get("Replay.Seq") == 1)
    assert worker.is_alive()
    _, q2 = hub.subscribe()
    worker.join(5)
    assert not worker.is_alive()
    up, down = {"k": "link", "up": True}, {"k": "link", "up": False}
    assert _frames(q1) == [up, {"k": "v", "n": "Replay.Seq", "v": 1}, down, up, {"k": "v", "n": "Replay.Seq", "v": 2}]
    assert _frames(q2) == [down, up, {"k": "v", "n": "Replay.Seq", "v": 2}]
    assert hub.subscriptions == 2


def test_feed_parses_once(monkeypatch):
    calls = []
    real = bridge.parse_line

    def counting(line):
        calls.append(line)
        return real(line)

    monkeypatch.setattr(bridge, "parse_line", counting)
    hub = bridge.Hub(bridge.LiveState({}))
    hub.feed("V 0 1")
    assert len(calls) == 1


def test_slow_client_is_disconnected(monkeypatch):
    monkeypatch.setattr(bridge, "CLIENT_QUEUE_MAX", 3)
    hub = bridge.Hub(bridge.LiveState({}))
    _, q = hub.subscribe()
    for _ in range(3):
        hub.feed("H a")
        hub.feed("V 0 1")
    assert q not in hub.clients
    assert q.get_nowait() is None
    assert q.empty()


def test_next_delay():
    assert bridge.next_delay(1, False) == 2
    assert bridge.next_delay(16, False) == 30
    assert bridge.next_delay(30, False) == 30
    assert bridge.next_delay(30, True) == 1
    assert bridge.next_delay(1, True) == 1


class _Stop(Exception):
    pass


class _FakeSsh:
    """stands in for the ssh process of one sigtap session: prints the given lines, then ends"""
    sessions = []
    cmds = []
    on_wait = None

    def __init__(self, cmd, stdin=None, stdout=None):
        self.cmds.append(cmd)
        self.stdout = io.BytesIO(self.sessions.pop(0).encode())
        self.stdin = io.BytesIO()

    def wait(self):
        if self.on_wait is not None:
            self.on_wait()
        return 255


def test_the_reconnect_wait_grows_until_a_session_brings_a_value(monkeypatch):
    """sigtap that ends with an E line right after its header (a stack reset) leaves the link down and the wait
    doubles; a session with a value line brings the link up and the next wait is the short one"""
    head = "H Replay.Seq\n"
    _FakeSsh.sessions = [head + "E open Replay.Seq: No such file or directory\n", head + "E open x\n",
                         head + "V 0 4\n", head + "E open x\n"]
    waits = []

    def sleep(s):
        waits.append(s)
        if len(waits) == 4:
            raise _Stop
    monkeypatch.setattr(bridge, "resolve_ip", lambda vm: "192.0.2.1")
    monkeypatch.setattr(bridge.subprocess, "Popen", _FakeSsh)
    monkeypatch.setattr(bridge.time, "sleep", sleep)
    hub = bridge.Hub(bridge.LiveState({}))
    _, q = hub.subscribe()
    with pytest.raises(_Stop):
        bridge.tap_loop(hub, "t9", "/tmp/samestop-bridge-x")
    assert waits == [2, 4, 1, 2]
    assert [f for f in _frames(q) if f["k"] == "link"] == [{"k": "link", "up": True}, {"k": "link", "up": False}]


def test_each_sigtap_session_is_the_master_of_its_own_connection(monkeypatch):
    """the kill-at watch shares the sigtap session's connection: each session gets a ControlPath of its own, which the
    hub knows while the session runs; when sigtap's output ends the link goes down before ssh is waited for (a watch
    still open keeps the connection until it stops)"""
    _FakeSsh.sessions = ["H Replay.Seq\nV 0 4\n", "H Replay.Seq\nV 0 5\n"]
    _FakeSsh.cmds = []
    seen = []
    hub = bridge.Hub(bridge.LiveState({}))
    _FakeSsh.on_wait = staticmethod(lambda: seen.append((hub.state.link, hub.mux, hub.ip)))
    waits = []

    def sleep(s):
        waits.append(s)
        if len(waits) == 2:
            raise _Stop
    monkeypatch.setattr(bridge, "resolve_ip", lambda vm: "192.0.2.1")
    monkeypatch.setattr(bridge.subprocess, "Popen", _FakeSsh)
    monkeypatch.setattr(bridge.time, "sleep", sleep)
    try:
        with pytest.raises(_Stop):
            bridge.tap_loop(hub, "t9", "/tmp/samestop-bridge-x")
    finally:
        _FakeSsh.on_wait = None
    assert _FakeSsh.cmds == [bridge.tap_command("192.0.2.1", "/tmp/samestop-bridge-x/tap1"),
                             bridge.tap_command("192.0.2.1", "/tmp/samestop-bridge-x/tap2")]
    assert seen == [(False, None, "192.0.2.1")] * 2


# ---------------------------------------------------------------- the page

# The TIMING and COMPARISON words of the claims rules, as data: whole words, a digit followed by a time unit,
# and phrases. Stricter than the claims lint (no subject word is needed), so host/live stays clean under it.
_B, _A = r"(?<![A-Za-z0-9_])", r"(?![A-Za-z0-9_])"
TIMING_WORDS = ["latency", "latencies", "jitter", "throughput", "delivered", "dropped", "skipped", "torn", "lag",
                "ms", "µs", "μs", "milliseconds?", "microseconds?", "nanoseconds?", "DDS", "rosbag"]
TIMING_PHRASES = ["frames evaluated", "restart time", "restart duration", "msg/s", "msgs/s", "messages/s", "frames/s",
                  "ros2 bag"]
TIMING_RE = re.compile("|".join([_B + "(?:" + "|".join(TIMING_WORDS) + ")" + _A,
                                 r"[0-9] ?(?:us|ns|ms|µs|μs)" + _A] + [re.escape(p) for p in TIMING_PHRASES]),
                       re.IGNORECASE)

V1_IDS = ("syn", "case", "rid", "rule", "link", "scene", "lamp", "stop", "toast", "seq", "bat", "spark", "spd", "dist",
          "qnx", "dbg")
V2_IDS = ("synsub", "casetitle", "tlbox", "timeline", "debounce", "debounce-txt", "debounce-bar", "debounce-peak",
          "scoreboard", "sb-batch", "sb-note", "sb-kill", "sb-rows")


def test_page_v2_static():
    page = (LIVE / "page.html").read_text(encoding="utf-8")
    for x in V1_IDS + ("app",) + V2_IDS:
        assert f'id="{x}"' in page, x
    for text in ('<span id="syn">SYNTHETIC RECORDING</span> – not customer data',
                 "Modelled on publicly reported failure mechanisms. Electrical figures are an illustrative model.",
                 '<div id="scoreboard" hidden>', "field: stopped here", "input sample", "expected #", "start #",
                 "below ", " s of ", "/timeline?rec=", "/case", "/summary", "internal batch – not published evidence",
                 "samestop-stoplogic killed mid-replay in ", "HOLD_SHOW_SECONDS = 3", "data-genmark", "data-lowcols",
                 "function minmaxColumns(", "function debounceSeconds(", "function claimText(", "function cellText(",
                 "function lowRunEnd(", "function peakSeconds(", "killed · restarted by SLM (gen ",
                 "'one reading < ' + thr + ' V → STOP #'", "grid-template-columns: max-content minmax(0, 1fr)",
                 "restarted by SLM while stopped – still stopped (gen ", "function atReplayEnd(", "function dipNote(",
                 "' s → no stop at this dip'", 'data-dip=""', "low > seq", "function liveSeconds(",
                 "const a = liveSeconds(), peak = peakSeconds();",
                 # R53: the restart's anchor (HOLD start or kill-at's KILL line), shown at the replay's end without one
                 "restarted by SLM during the run (gen ", "function onKill(", "function onLink(", "function settle(",
                 "function claim(", "o.k === 'kill'", "if (o.kill) onKill(o.kill);",
                 # R64: the tile is kept only for a stop logic that ran (the reset story is checked in the browser)
                 "v !== prev && (num(prev) ?? 0) > 0 && (num(gen) ?? 0) >= 1"):
        assert text in page, text
    assert "innerHTML" not in page


def test_live_sources_have_no_timing_words():
    for name in ("page.html", "bridge.py"):
        text = (LIVE / name).read_text(encoding="utf-8")
        m = TIMING_RE.search(text)
        assert m is None, f"{name}: {m.group(0)!r} in {text[max(0, m.start() - 60):m.end() + 60]!r}"


# ---------------------------------------------------------------- R53: kill-at's KILL line, the restart's anchor

ARM = "ARM requested=1500 policy=RR prio=20 runmask=0x2 target_pid=173000101\n"
KILL = "KILL requested=1500 actual=1500 pid=173000101\n"
NAMES = "H Replay.Seq Replay.FrameCount\n"


def _replaying(seq=1600, now=100.0):
    """a LiveState whose replay is running at Replay.Seq seq (the last change at page-independent clock now)"""
    st = bridge.LiveState({})
    st.on_line(NAMES)
    st.on_line("V 1 4499")
    st.on_line("V 0 1", now=now)
    st.on_line(f"V 0 {seq}", now=now)
    return st


def test_the_kill_line_is_read_only_while_a_replay_runs_and_until_it_is_seen():
    st = bridge.LiveState({})
    assert not st.kill_wanted(100.0)                       # no link, nothing known
    st.on_line(NAMES)
    st.on_line("V 1 4499")
    st.on_line("V 0 0", now=100.0)
    assert not st.kill_wanted(100.0)                       # before the replay's first input sample
    st.on_line("V 0 1", now=100.0)
    assert st.kill_wanted(100.0)
    assert not st.kill_wanted(100.0 + bridge.REPLAY_IDLE_S)   # Replay.Seq stood still: no replay running
    st.on_line("V 0 2", now=200.0)
    assert st.kill_wanted(200.5)
    st.set_link(False)
    assert not st.kill_wanted(200.5)
    st.set_link(True)
    st.on_line("V 0 4499", now=201.0)
    assert not st.kill_wanted(201.0)                       # the replay's last sample
    st = _replaying()
    assert st.kill_read(ARM) == [] and st.kill_wanted(100.0)
    assert st.kill_read(ARM + KILL) == [{"k": "kill", "requested": 1500, "actual": 1500}]
    assert not st.kill_wanted(100.0)
    assert st.kill_read(ARM + KILL) == []                  # sent once
    assert st.snapshot()["kill"] == {"requested": 1500, "actual": 1500}


@pytest.mark.parametrize("first", ["", ARM])
def test_a_kill_line_is_used_only_after_a_read_without_one(first):
    """a KILL line already there at the first read of this replay may be the previous run's: never used, and the log
    is not read again in this replay"""
    st = _replaying()
    if first:
        assert st.kill_read(first) == []
        assert st.kill_read(None) == []                    # a failed read changes nothing
        assert st.kill_read(first + KILL)[0]["actual"] == 1500
        return
    assert st.kill_read(ARM + KILL) == []
    assert not st.kill_wanted(100.0)
    assert st.kill_read(ARM) == [] and st.kill_read(ARM + KILL) == []
    assert st.snapshot()["kill"] is None


def test_a_kill_line_ahead_of_the_replay_or_a_nokill_line_is_never_used():
    st = _replaying(seq=1400)
    assert st.kill_read(ARM) == []
    assert st.kill_read(ARM + KILL) == []                  # actual 1500 > Replay.Seq 1400
    assert st.snapshot()["kill"] is None and st.kill_wanted(100.0)
    st.on_line("V 0 1501", now=100.0)
    assert st.kill_read(ARM + KILL)[0]["actual"] == 1500
    st = _replaying()
    assert st.kill_read(ARM) == []
    assert st.kill_read(ARM + "NOKILL requested=1500 last=1499 reason=no_process exe=x\n") == []
    assert not st.kill_wanted(100.0) and st.snapshot()["kill"] is None


def test_a_new_run_forgets_the_kill_line():
    st = _replaying()
    st.kill_read(ARM)
    st.kill_read(ARM + KILL)
    st.on_line("V 0 0", now=300.0)                         # Replay.Seq went back: a new run
    assert st.snapshot()["kill"] is None
    st.on_line("V 0 1600", now=300.0)
    assert st.kill_wanted(300.0)
    assert st.kill_read(ARM + KILL) == []                  # no read without a KILL line in this run yet


OK, FAIL = bridge.KILL_WATCH_OK + "\n", bridge.KILL_WATCH_FAIL + "\n"


class _Watch:
    """kill_loop's open_watch: hands out the given watches (lists of output lines; None: no watch possible now) and
    records which were opened and closed"""

    def __init__(self, hub, *watches):
        self.hub, self.watches, self.opened, self.closed = hub, list(watches), [], []

    def __call__(self, hub):
        assert hub is self.hub
        w = self.watches.pop(0)
        if w is None:
            return None
        n = len(self.opened)
        self.opened.append(n)
        return iter(w), lambda: self.closed.append(n)


def _kill_loop(monkeypatch, hub, watch, rounds):
    """runs kill_loop until it has waited rounds times; -> the waits"""
    waits = []

    def sleep(sec):
        waits.append(sec)
        if len(waits) == rounds:
            raise _Stop
    monkeypatch.setattr(bridge.time, "sleep", sleep)
    with pytest.raises(_Stop):
        bridge.kill_loop(hub, watch)
    return waits


def test_kill_loop_keeps_one_watch_open_until_the_line_is_known(monkeypatch):
    """one watch for the replay, not one ssh login per read: every read it reports goes to the state; it is closed
    once the KILL line is known, and no other is opened in this replay"""
    hub = bridge.Hub(_replaying(seq=1600, now=0.0))
    _, q = hub.subscribe()
    monkeypatch.setattr(bridge.time, "monotonic", lambda: 1.0)
    watch = _Watch(hub, [ARM, OK, ARM, OK, ARM, KILL, OK, ARM, KILL, OK])
    assert _kill_loop(monkeypatch, hub, watch, 3) == [bridge.KILL_POLL_S] * 3
    assert watch.opened == [0] and watch.closed == [0]
    assert [f for f in _frames(q) if f["k"] == "kill"] == [{"k": "kill", "requested": 1500, "actual": 1500}]


def test_kill_loop_closes_the_watch_when_no_replay_runs_and_opens_none_while_unwanted(monkeypatch):
    hub = bridge.Hub(_replaying(seq=1600, now=0.0))
    clock = {"t": 1.0}
    monkeypatch.setattr(bridge.time, "monotonic", lambda: clock["t"])

    def lines():
        yield ARM
        yield OK                                           # a read without the line: clean
        clock["t"] = 1.0 + bridge.REPLAY_IDLE_S            # Replay.Seq unchanged since: no replay runs
        yield ARM
        yield OK
        raise AssertionError("read on after the replay stopped")
    watch = _Watch(hub, lines())
    assert _kill_loop(monkeypatch, hub, watch, 4) == [bridge.KILL_POLL_S] * 4
    assert watch.opened == [0] and watch.closed == [0]
    assert hub.state.snapshot()["kill"] is None


def test_kill_loop_a_failed_read_changes_nothing_and_no_watch_waits(monkeypatch):
    hub = bridge.Hub(_replaying(seq=1600, now=0.0))
    _, q = hub.subscribe()
    monkeypatch.setattr(bridge.time, "monotonic", lambda: 1.0)
    watch = _Watch(hub, None, [ARM + KILL, FAIL, ARM, OK, ARM, KILL, OK])
    assert _kill_loop(monkeypatch, hub, watch, 2) == [bridge.KILL_POLL_S] * 2
    assert watch.opened == [0] and watch.closed == [0]
    assert [f for f in _frames(q) if f["k"] == "kill"] == [{"k": "kill", "requested": 1500, "actual": 1500}]


def test_the_kill_watch_runs_on_cpu1_through_the_sigtap_connection():
    """the watch is one ssh session on the sigtap session's own connection (no new ssh login, so no key exchange on
    the target during the replay); on the target a loop on CPU1 at priority 8 reads the log once per KILL_POLL_S"""
    mux = "/tmp/samestop-bridge-x/tap1"
    tap = bridge.tap_command("192.0.2.1", mux)
    assert "ControlMaster=yes" in tap and f"ControlPath={mux}" in tap and tap[-1] == bridge.SIGTAP_CMD
    cmd = bridge.kill_watch_command("192.0.2.1", mux)
    assert "ControlMaster=no" in cmd and f"ControlPath={mux}" in cmd and "root@192.0.2.1" in cmd
    assert cmd[cmd.index("ProxyCommand=false") - 1] == "-o"   # R65: without the master, ssh fails (no login)
    assert cmd[-1] == bridge.KILL_WATCH_CMD
    assert bridge.KILL_WATCH_CMD == (
        "on -C 1 -p 8r ksh -c 'while :; do if cat /tmp/samestop/logs/killat.log; then echo \"#ok\"; "
        "else echo \"#fail\"; fi; sleep 1; done'")
    assert bridge.KILL_POLL_S == 1
    check = bridge.master_check_command("192.0.2.1", mux)
    assert check[-3:] == ["-O", "check", "root@192.0.2.1"] and f"ControlPath={mux}" in check


# R60: a bridge process whose sigtap and kill-at loops only report the ControlPath folder and wait (no ssh, no VM)
_BRIDGE_CHILD = r"""
import importlib.util, sys, threading
spec = importlib.util.spec_from_file_location("bridge_child", sys.argv[1])
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)
def tap_loop(hub, vm, mux_dir):
    print("MUX " + mux_dir, flush=True)
    threading.Event().wait()
b.tap_loop = tap_loop
b.kill_loop = lambda hub, open_watch: threading.Event().wait()
sys.exit(b.main(["--vm", "t9", "--port", "0"]))
"""


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_the_bridge_removes_its_controlpath_folder_on_ctrl_c_and_on_sigterm(sig):
    p = subprocess.Popen([sys.executable, "-c", _BRIDGE_CHILD, str(LIVE / "bridge.py")], stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    mux = None
    try:
        line = p.stdout.readline()
        assert line.startswith("MUX "), (line, p.stderr.read() if p.poll() is not None else "")
        mux = Path(line[4:].strip())
        assert mux.is_dir() and mux.name.startswith("samestop-bridge-")
        for err in p.stderr:                                   # the server is up once main logs its address
            if err.startswith("bridge: http://"):
                break
        p.send_signal(sig)
        assert p.wait(timeout=10) == 0
        assert not mux.exists()
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
        p.stdout.close()
        p.stderr.close()
        if mux is not None:
            shutil.rmtree(mux, ignore_errors=True)


@pytest.mark.parametrize("master", [True, False])
def test_open_kill_watch_never_logs_in_on_its_own(monkeypatch, master):
    """without the sigtap connection's master there is no watch: ssh would otherwise log in again"""
    runs, started = [], []

    class _Proc:
        def __init__(self, cmd, **kw):
            started.append(cmd)
            self.stdout = io.BytesIO(("ARM x\n#ok\n").encode())

        def kill(self):
            pass

        def wait(self):
            return 0

    def run(cmd, **kw):
        runs.append(cmd)
        return subprocess.CompletedProcess(cmd, 0 if master else 255)
    monkeypatch.setattr(bridge.subprocess, "run", run)
    monkeypatch.setattr(bridge.subprocess, "Popen", _Proc)
    hub = bridge.Hub(bridge.LiveState({}))
    assert bridge.open_kill_watch(hub) is None and runs == []           # no sigtap session
    hub.ip, hub.mux = "192.0.2.1", "/tmp/samestop-bridge-x/tap1"
    w = bridge.open_kill_watch(hub)
    assert runs == [bridge.master_check_command(hub.ip, hub.mux)]
    if not master:
        assert w is None and started == []
        return
    lines, close = w
    assert started == [bridge.kill_watch_command(hub.ip, hub.mux)]
    assert list(lines) == ["ARM x\n", "#ok\n"]
    close()


def _without_option(cmd, opt):
    """cmd without the ssh option `-o opt`"""
    i = cmd.index(opt)
    assert cmd[i - 1] == "-o"
    return cmd[:i - 1] + cmd[i + 1:]


@pytest.mark.skipif(shutil.which("ssh") is None, reason="needs the OpenSSH client")
@pytest.mark.parametrize("proxy", [True, False], ids=["watch command", "without ProxyCommand=false"])
def test_the_kill_watch_fails_instead_of_logging_in_when_the_master_is_gone(tmp_path, proxy):
    """R65: with the sigtap connection's master gone (no ControlPath socket) ssh falls back to a login of its own;
    ProxyCommand=false makes that fallback fail at once (a session on a running master never uses it). Run with the
    real ssh client against a listener of this test, no VM: the watch command never connects to it, and the same
    command without the option does (so the listener would see a login)."""
    srv = socket.create_server(("127.0.0.1", 0))
    srv.settimeout(0.1)
    hits, done = [], threading.Event()

    def serve():
        while not done.is_set():
            try:
                conn, _ = srv.accept()
            except OSError:   # the timeout, or the listener closed
                continue
            hits.append(1)
            conn.close()
    t = threading.Thread(target=serve, daemon=True)
    t.start()
    cmd = bridge.kill_watch_command("127.0.0.1", str(tmp_path / "tap1"))
    if not proxy:
        cmd = _without_option(cmd, "ProxyCommand=false")
    cmd = [cmd[0], "-F", "/dev/null", "-p", str(srv.getsockname()[1]), *cmd[1:]]   # no ssh_config; this listener
    try:
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    finally:
        done.set()
        t.join()
        srv.close()
    assert r.returncode == 255, r
    assert (hits == []) is proxy, (hits, r.stderr)


HALF_KILL_LINES = ("KILL requested=1500 actual=15", "KILL requested=1500 actual=1500",
                   "KILL requested=1500 actual=1500 pid=1730")


@pytest.mark.parametrize("half", HALF_KILL_LINES)
def test_a_half_read_kill_line_completed_by_the_watch_mark_is_never_used(half):
    """R65: a read that caught kill-at's KILL line half-written gets the watch's own mark on the same line
    ("actual=15#ok"); that line never matches, and the whole line of a later read is used"""
    st = _replaying()
    assert st.kill_read(ARM) == []
    assert st.kill_read(ARM + half + OK) == []
    assert st.kill_wanted(100.0) and st.snapshot()["kill"] is None
    assert st.kill_read(ARM + half + OK + ARM + KILL) == [{"k": "kill", "requested": 1500, "actual": 1500}]


@pytest.mark.parametrize("half", HALF_KILL_LINES)
def test_kill_loop_a_half_read_kill_line_does_not_set_the_mark(monkeypatch, half):
    hub = bridge.Hub(_replaying(seq=1600, now=0.0))
    _, q = hub.subscribe()
    monkeypatch.setattr(bridge.time, "monotonic", lambda: 1.0)
    watch = _Watch(hub, [ARM, OK, ARM, half + OK, ARM, KILL, OK])
    assert _kill_loop(monkeypatch, hub, watch, 2) == [bridge.KILL_POLL_S] * 2
    assert watch.opened == [0] and watch.closed == [0]
    assert [f for f in _frames(q) if f["k"] == "kill"] == [{"k": "kill", "requested": 1500, "actual": 1500}]


def test_replay_killat_directive_reads_the_lines_given_so_far():
    lines = [NAMES, "V 1 4499\n", "V 0 1\n", "#killat " + ARM, "V 0 1500\n", "#killat " + KILL, "#killat " + KILL]
    hub = bridge.Hub(bridge.LiveState({}))
    _, q = hub.subscribe()
    bridge.replay(hub, lines)
    assert [f for f in _frames(q) if f["k"] == "kill"] == [{"k": "kill", "requested": 1500, "actual": 1500}]
    assert bridge.load_replay(R53["no_hold"])[0].startswith("H ")


R53 = {name: FIX / f"sigtap_r53_{name}.txt" for name in ("no_hold", "hold_late", "kill_first", "no_anchor", "reset")}


def _story(name):
    """the frames a client gets from the bridge fed fixture name (clients subscribed for every #wait client)"""
    lines = bridge.load_replay(R53[name])
    hub = bridge.Hub(bridge.LiveState(bridge.load_expected("SS-0001")))
    qs = [hub.subscribe()[1] for _ in range(1 + sum(1 for x in lines if x == "#wait client\n"))]
    bridge.replay(hub, lines)
    return lines, _frames(qs[0])


@pytest.mark.parametrize("name", list(R53))
def test_r53_fixtures(name):
    """every story: the v1 header, kill-at armed before 1500, the new generation (pid 173000303, gen 2) at or after
    1501 followed by a pause before anything that could anchor or show it, the stop at 2010, the last sample"""
    lines, frames = _story(name)
    texts = [x.rstrip("\n") for x in lines]
    assert texts[0] == V1_STREAM.read_text(encoding="utf-8").splitlines()[0]
    assert texts[-1] == "V 0 4499"
    gen = texts.index("V 19 2")
    assert texts[gen - 1] == "V 18 173000303"
    nxt = texts.index("#wait client", gen)
    hold = texts.index("V 17 HOLD") if "V 17 HOLD" in texts else None
    kill = texts.index("#killat " + KILL.rstrip("\n")) if "#killat " + KILL.rstrip("\n") in texts else None
    assert texts.index("#killat " + ARM.rstrip("\n")) < texts.index("V 0 1500")
    kills = [f for f in frames if f["k"] == "kill"]
    if name == "no_hold":       # (1) HOLD never published; the KILL line only after the pause
        assert hold is None and kill > nxt
    elif name == "hold_late":   # (2) Pid and Generation before HOLD; the KILL line after both
        assert gen < hold < kill < nxt
    elif name == "kill_first":  # (3) the KILL line, then a pause, then the new generation
        assert hold is None and kill < texts.index("#wait client") < gen
    elif name == "no_anchor":   # (4) neither HOLD nor a KILL line (kill-at armed; its KILL line never read)
        assert hold is None and kill is None
    else:                       # (5) R64: a reset after a previous run's end, as in no_hold from then on
        down = texts.index("#link down")
        assert "V 0 4499" in texts[:down] and texts[down - 1] == "#wait client"
        # the new sigtap session reads QPP's catalog defaults (stoplogic pid 0, generation 0) before the stop logic
        # publishes its pid and start #1, then pauses
        new = texts[texts.index(texts[0], down) + 1:texts.index("#wait client", down)]
        assert new.index("V 18 0") < new.index("V 18 173000101") and new.index("V 19 0") < new.index("V 19 1")
        assert hold is None and gen < kill < nxt
        assert [f["v"] for f in frames if f.get("n") == "Services.StopLogic.Pid"] == [172000101, 0, 173000101,
                                                                                     173000303]
        assert [f["v"] for f in frames if f.get("n") == "Services.StopLogic.Generation"] == [1, 0, 1, 2]
        assert [f for f in frames if f["k"] == "link"] == [{"k": "link", "up": True}, {"k": "link", "up": False},
                                                           {"k": "link", "up": True}]
    assert kills == ([] if name == "no_anchor" else [{"k": "kill", "requested": 1500, "actual": 1500}])
    stop = [f for f in frames if f.get("n") == "Model.State" and f["v"] == "STOPPED"]
    assert stop and [f for f in frames if f.get("n") == "Safety.StopSeq"][-1]["v"] == 2010
    if name in ("hold_late", "no_anchor"):   # a new sigtap session while STOPPED
        assert [f for f in frames if f["k"] == "link"] == [{"k": "link", "up": True}, {"k": "link", "up": False},
                                                           {"k": "link", "up": True}]
