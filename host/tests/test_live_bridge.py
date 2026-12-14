"""Tests of the live view bridge (host/live/bridge.py): sigtap line parsing, value conversion,
the expected stop sample, the state fed from a sigtap stream, SSE frames and the HTTP endpoints."""
import http.client
import importlib.util
import json
import re
import socket
import threading
from pathlib import Path

import pytest

LIVE = Path(__file__).resolve().parents[1] / "live"
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sigtap_v1_kill.txt"

_spec = importlib.util.spec_from_file_location("samestop_live_bridge", LIVE / "bridge.py")
bridge = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bridge)

NONE = {"rec": None, "rule": None, "stop": None}
EVENT_KEYS = {"k", "n", "v", "up", "rec", "rule", "stop"}


def test_parse_line():
    assert bridge.parse_line("V 2 ramp_sag.mcap#7da3153d\n") == ("V", 2, "ramp_sag.mcap#7da3153d")
    assert bridge.parse_line("V 7 two words") == ("V", 7, "two words")
    assert bridge.parse_line("V 5") == ("V", 5, "")
    assert bridge.parse_line("H Replay.Seq Model.State") == ("H", ["Replay.Seq", "Model.State"])
    assert bridge.parse_line("S policy=RR prio=8 runmask=0x2") == ("S", "policy=RR prio=8 runmask=0x2")
    assert bridge.parse_line("E read 4 Bad file descriptor") == ("E", "read", "4 Bad file descriptor")
    for bad in ("", "X 1", "V x 1", "V -1 2"):
        assert bridge.parse_line(bad) is None, bad


def test_convert():
    assert bridge.convert("true") is True
    assert bridge.convert("false") is False
    v = bridge.convert("2010")
    assert v == 2010 and type(v) is int
    assert bridge.convert("-3") == -3
    v = bridge.convert("41.900000")
    assert v == 41.9 and type(v) is float
    assert bridge.convert("1e3") == 1000.0
    for text in ("IDLE", "ramp_sag.mcap#7da3153d", "nan", "inf", ""):
        v = bridge.convert(text)
        assert v == text and type(v) is str, text


def test_expected_lookup():
    table = bridge.load_expected("SS-0001")
    ramp = "ramp_sag.mcap#7da3153d"
    assert bridge.expected_for(table, ramp, "v1") == {"rec": "ramp_sag", "rule": "v1", "stop": 2010}
    assert bridge.expected_for(table, ramp, "v2") == {"rec": "ramp_sag", "rule": "v2", "stop": None}
    assert bridge.expected_for(table, "sustained_low.mcap#2ca21fad", "v2") == {"rec": "sustained_low", "rule": "v2", "stop": 2103}
    assert bridge.expected_for(table, "sustained_low.mcap#2ca21fad", "v1") == {"rec": "sustained_low", "rule": "v1", "stop": 35}
    for rid, variant in (("none", "v1"), (ramp, "unknown"), ("other.mcap#1", "v1"), (None, None)):
        assert bridge.expected_for(table, rid, variant) == NONE, (rid, variant)
    with pytest.raises(SystemExit):
        bridge.load_expected("SS-9999")


def test_fixture_stream():
    state = bridge.LiveState(bridge.load_expected("SS-0001"))
    events = []
    for line in FIXTURE.read_text(encoding="utf-8").splitlines(keepends=True):
        events += state.on_line(line)
    assert len(events) == 49
    assert [e for e in events if e["k"] == "expected"] == [{"k": "expected", "rec": "ramp_sag", "rule": "v1", "stop": 2010}]
    assert all(set(e) <= EVENT_KEYS for e in events)
    snap = state.snapshot()
    assert set(snap) == {"k", "s", "link", "expected", "history", "connects", "kill"}
    assert snap["kill"] is None   # no kill-at log line was read
    s = snap["s"]
    assert s["Replay.Seq"] == 2010
    assert s["Safety.StopSeq"] == 2010
    assert s["Safety.StopActive"] is True
    assert s["Safety.StopReason"] == "BATTERY_CRITICAL"
    assert s["Services.StopLogic.Generation"] == 2
    assert s["Services.StopLogic.Pid"] == 159637525
    assert s["Model.State"] == "STOPPED"
    assert s["Model.Distance"] == 31.2
    assert s["Replay.Synthetic"] is True
    assert snap["history"] == [[0, 48.0], [1499, 46.21], [2010, 41.9]]
    assert snap["link"] is True
    assert snap["connects"] == 1


def test_history_window():
    state = bridge.LiveState(bridge.load_expected("SS-0001"))
    state.on_line("H Replay.Seq Replay.FrameCount Replay.RecordingId Replay.Synthetic Battery.Voltage")
    for k in range(1, 701):
        state.on_line(f"V 0 {k}")
        state.on_line(f"V 4 {40 + k / 1000:.3f}")
    history = state.snapshot()["history"]
    assert len(history) == 600
    assert history[0][0] == 101
    assert history[-1] == [700, 40.7]
    state.on_line("V 0 5")
    assert state.snapshot()["history"] == []
    state.on_line("V 4 47.5")
    assert state.snapshot()["history"] == [[5, 47.5]]


def test_link_and_connects():
    """The link is up from the first value line after a header line: a sigtap session that ends with an E line after its
    header (a stack reset) never brings the link up"""
    state = bridge.LiveState(bridge.load_expected("SS-0001"))
    assert state.set_link(False) == []
    assert state.on_line("H a") == []
    assert state.on_line("E open /dev/signal: No such file or directory") == []
    assert state.snapshot()["connects"] == 0 and state.link is False
    assert state.on_line("H a") == []
    assert state.on_line("V 0 5") == [{"k": "link", "up": True}, {"k": "v", "n": "a", "v": 5}]
    assert state.snapshot()["connects"] == 1
    assert state.on_line("V 0 6") == [{"k": "v", "n": "a", "v": 6}]
    assert state.on_line("H a") == [] and state.on_line("V 0 7") == [{"k": "v", "n": "a", "v": 7}]
    assert state.snapshot()["connects"] == 2
    assert state.set_link(False) == [{"k": "link", "up": False}]
    assert state.set_link(False) == []


def test_sse_frames():
    assert bridge.sse_frame({"k": "v", "n": "Replay.Seq", "v": 5}) == b'data: {"k":"v","n":"Replay.Seq","v":5}\n\n'
    assert bridge.KEEPALIVE == b": ka\n\n"
    with pytest.raises(ValueError):
        bridge.sse_frame({"v": float("nan")})


def test_tap_command():
    cmd = bridge.tap_command("192.0.2.38")
    assert cmd[0] == "ssh"
    assert "/root/.ssh/id_ed25519" in cmd
    assert "BatchMode=yes" in cmd
    assert "root@192.0.2.38" in cmd
    assert cmd[-1] == bridge.SIGTAP_CMD


def _get(host, port, path):
    conn = http.client.HTTPConnection(host, port, timeout=10)
    conn.request("GET", path)
    resp = conn.getresponse()
    body = resp.read()
    conn.close()
    return resp, body


def _next_frame(fp):
    """The next SSE data event as an object (keep-alive comments are passed over)."""
    data = []
    while True:
        line = fp.readline()
        assert line, "event stream closed"
        line = line.rstrip(b"\r\n")
        if line == b"":
            if data:
                return json.loads(b"\n".join(data))
            continue
        if line.startswith(b"data: "):
            data.append(line[len(b"data: "):])


def _ipv6():
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s:
            s.bind(("::1", 0))
        return True
    except OSError:
        return False


def test_the_server_listens_on_the_loopback_address_by_default():
    """127.0.0.1 unless --host says otherwise; --host :: takes IPv6 and IPv4 clients"""
    assert bridge.make_parser().parse_args([]).host == "127.0.0.1"
    assert bridge.make_parser().parse_args(["--host", "0.0.0.0"]).host == "0.0.0.0"
    hub = bridge.Hub(bridge.LiveState({}))
    srv = bridge.make_server(hub, 0)
    assert srv.server_address[0] == "127.0.0.1" and srv.socket.family == socket.AF_INET
    srv.server_close()
    if not _ipv6():
        pytest.skip("no IPv6 loopback here")
    srv = bridge.make_server(hub, 0, host="::")
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        for host in ("::1", "127.0.0.1"):
            assert _get(host, port, "/snapshot")[0].status == 200, host
    finally:
        srv.shutdown()
        srv.server_close()


def test_http_endpoints():
    hub = bridge.Hub(bridge.LiveState(bridge.load_expected("SS-0001")))
    srv = bridge.make_server(hub, 0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        resp, body = _get("127.0.0.1", port, "/")
        assert resp.status == 200
        assert resp.getheader("Content-Type").startswith("text/html")
        assert b'id="syn"' in body
        resp, body = _get("127.0.0.1", port, "/snapshot")
        assert resp.status == 200
        assert json.loads(body)["k"] == "snap"
        if _ipv6():   # not on the IPv6 loopback by default
            with pytest.raises(OSError):
                socket.create_connection(("::1", port), timeout=5).close()
        for path in ("/now", "/stats"):
            resp, _ = _get("127.0.0.1", port, path)
            assert resp.status == 404, path

        sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        try:
            sock.sendall(b"GET /events HTTP/1.1\r\nHost: localhost\r\n\r\n")
            fp = sock.makefile("rb")
            status = fp.readline()
            assert b" 200 " in status
            while fp.readline() not in (b"\r\n", b"\n", b""):
                pass
            assert _next_frame(fp)["k"] == "snap"
            assert hub.first_client.is_set()
            hub.feed("H Replay.Seq")
            hub.feed("V 0 7")
            assert _next_frame(fp) == {"k": "link", "up": True}
            assert _next_frame(fp) == {"k": "v", "n": "Replay.Seq", "v": 7}
        finally:
            sock.close()
    finally:
        srv.shutdown()
        srv.server_close()


def test_page_static():
    page = (LIVE / "page.html").read_text(encoding="utf-8")
    for x in ("syn", "case", "rid", "rule", "link", "scene", "lamp", "stop", "toast", "seq", "bat", "spark", "spd", "dist",
              "qnx", "dbg"):
        assert f'id="{x}"' in page, x
    for text in ("SYNTHETIC RECORDING", "#dc3c3d", "#fbb315", "#0aac23", "#777"):
        assert text in page, text
    low = page.lower()
    for word in ("/now", "/stats", "latency", "jitter", "keydown"):
        assert word not in low, word
    assert re.search(r"\bpose\b", low) is None
