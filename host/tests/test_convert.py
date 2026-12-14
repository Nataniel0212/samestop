import copy
import json
from pathlib import Path

import pytest
import yaml

from samestop.catalog import coerce, load_catalog
from samestop.cli import main
from samestop.convert import MAX_LINE_BYTES
from samestop.mapping import structural_checks
from samestop.mcapio import inventory

ROOT = Path(__file__).resolve().parents[2]
CATALOG = str(ROOT / "catalog" / "samestop-amr_v1.json")
CASE = ROOT / "cases" / "SS-0001-ramp-sag"
MAPPING = str(CASE / "mapping.approved.yaml")
MCAP = str(ROOT / "recordings" / "ramp_sag.mcap")
RAMP = CASE / "sessions" / "ramp_sag.jsonl"
LEAVES = load_catalog(CATALOG)


def read_frames(path):
    """split a session into frames, a frame ends at its Replay.Seq line"""
    frames, cur = [], []
    for line in open(path, encoding="utf-8"):
        ev = json.loads(line)
        cur.append(ev)
        if ev["path"] == "Robot.Replay.Seq":
            frames.append(cur)
            cur = []
    assert not cur, "trailing lines after the last Replay.Seq"
    return frames


def test_frame_order():
    frames = read_frames(RAMP)
    assert frames[0][-1]["value"] == 0  # prelude is frame Seq 0
    prelude = {e["path"]: e["value"] for e in frames[0]}
    assert 45 <= prelude["Robot.Battery.Voltage"] <= 55
    assert prelude["Robot.Replay.FrameCount"] == len(frames) - 1
    for k, fr in enumerate(frames):
        assert fr[0]["path"] == "Robot.Replay.SeqBegin" and fr[0]["value"] == k, k
        assert fr[-1]["path"] == "Robot.Replay.Seq" and fr[-1]["value"] == k, k
        assert all(e["path"] not in ("Robot.Replay.SeqBegin", "Robot.Replay.Seq") for e in fr[1:-1])
        assert all(e["ts"] == k * 20 for e in fr)


@pytest.mark.parametrize("name", ["ramp_sag", "sustained_low"])
def test_lines_under_4k_and_int_ts(name):
    n = 0
    for raw in open(CASE / "sessions" / f"{name}.jsonl", "rb"):
        assert len(raw) <= MAX_LINE_BYTES
        ev = json.loads(raw)
        assert type(ev["ts"]) is int
        assert ev["path"] in LEAVES
        n += 1
    assert n > 1000


def test_rejects_type_mismatch():
    assert coerce(LEAVES["Robot.Battery.Voltage"], "41.0")[0] is False
    assert coerce(LEAVES["Robot.Battery.Voltage"], float("nan"))[0] is False
    assert coerce(LEAVES["Robot.Replay.Seq"], 1.5)[0] is False
    assert coerce(LEAVES["Robot.Replay.Seq"], -1)[0] is False
    assert coerce(LEAVES["Robot.Safety.EStopPressed"], "yes")[0] is False
    assert coerce(LEAVES["Robot.Mission.Phase"], 7)[0] is False
    assert coerce(LEAVES["Robot.Mission.Phase"], "FLYING")[0] is False
    # a mapping that routes a string field into a float signal is an ERROR in the structural checks
    m = yaml.safe_load(open(MAPPING, encoding="utf-8"))
    for e in m["entries"]:
        if e["source"] == "/mission_phase.data":
            e["target"] = "Robot.Battery.Voltage"
    msgs = [f for f in structural_checks(m, inventory(MCAP), LEAVES) if f[0] == "ERROR"]
    assert any("not compatible" in f[2] for f in msgs)


def _draft(tmp_path):
    out = tmp_path / "draft.yaml"
    assert main(["draft", MCAP, CATALOG, str(out), "--provider", "cached"]) in (None, 0)
    return out


def test_refuses_unapproved(tmp_path, capsys):
    draft = _draft(tmp_path)
    with pytest.raises(SystemExit) as ex:
        main(["convert", MCAP, str(draft), CATALOG, str(tmp_path / "o.jsonl")])
    assert ex.value.code == 2
    assert not (tmp_path / "o.jsonl").exists()
    assert "no approval block" in capsys.readouterr().err


def test_refuses_service_owned_target(tmp_path, capsys):
    m = yaml.safe_load(open(MAPPING, encoding="utf-8"))
    m = copy.deepcopy(m)
    for e in m["entries"]:
        if e["source"] == "/safety_status.estop_pressed":
            e["target"] = "Robot.Safety.StopActive"
    bad = tmp_path / "bad.yaml"
    yaml.safe_dump(m, open(bad, "w", encoding="utf-8"), sort_keys=False)
    with pytest.raises(SystemExit) as ex:
        main(["convert", MCAP, str(bad), CATALOG, str(tmp_path / "o.jsonl")])
    assert ex.value.code == 2
    assert "Robot.Safety.StopActive is owned by 'stop_logic'" in capsys.readouterr().err


def test_convert_is_reproducible(tmp_path):
    out = tmp_path / "again.jsonl"
    assert main(["convert", MCAP, MAPPING, CATALOG, str(out)]) in (None, 0)
    assert out.read_bytes() == RAMP.read_bytes()
