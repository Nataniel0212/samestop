import json
from pathlib import Path

from samestop.oracle import expected

ROOT = Path(__file__).resolve().parents[2]
SESS = ROOT / "cases" / "SS-0001-ramp-sag" / "sessions"
KILLS = (1500, 2500)


def inside(ranges, x):
    return any(a <= x <= b for a, b in ranges)


def test_expected_values():
    r = expected(str(SESS / "ramp_sag.jsonl"))
    assert r["v1"] == 2010 and r["v2"] is None
    assert r["decision_frames"] == {"v1": 2010, "v2": None}
    assert all(inside(r["sensitive_ranges"], s) for s in range(2010, 2017))
    s = expected(str(SESS / "sustained_low.jsonl"))
    assert s["v1"] == 35 and s["v2"] == 2103
    assert s["decision_frames"] == {"v1": 35, "v2": 2103}
    assert inside(s["sensitive_ranges"], 35) and inside(s["sensitive_ranges"], 2103)
    for res in (r, s):
        for kp in KILLS:
            assert kp not in res["decision_frames"].values()
            assert not inside(res["sensitive_ranges"], kp), kp


def test_expected_json_matches_oracle():
    for name in ("ramp_sag", "sustained_low"):
        want = json.load(open(SESS / "expected.json", encoding="utf-8"))[name]
        assert expected(str(SESS / f"{name}.jsonl")) == want


def test_seq_zero_and_prelude_never_decide(tmp_path):
    p = tmp_path / "s.jsonl"
    rows = [("Robot.Replay.SeqBegin", 0), ("Robot.Battery.Voltage", 30.0), ("Robot.Replay.Seq", 0),
            ("Robot.Replay.SeqBegin", 1), ("Robot.Battery.Voltage", 50.0), ("Robot.Replay.Seq", 1)]
    p.write_text("".join(json.dumps({"path": a, "value": b, "ts": 0}) + "\n" for a, b in rows))
    r = expected(str(p))
    assert r["v1"] is None and r["v2"] is None
