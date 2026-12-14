import json
from pathlib import Path

from samestop.catalog import cmd_catalog, load_catalog
from samestop.cli import main

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "host" / "catalog_spec.yaml"
COMMITTED = ROOT / "catalog" / "samestop-amr_v1.json"

NEW_PATHS = [
    "Robot.Replay.SeqBegin", "Robot.Replay.FrameCount", "Robot.Safety.LowSinceSeq",
    "Robot.Model.State", "Robot.Services.Drive.Pid",
]
SPIKE_PATHS = [
    "Robot.Replay.Seq", "Robot.Replay.FramePeriodMs", "Robot.Replay.RecordingId", "Robot.Replay.Synthetic",
    "Robot.Pose.X", "Robot.Pose.Y", "Robot.Pose.Yaw",
    "Robot.Drive.CmdSpeed", "Robot.Drive.CmdYawRate", "Robot.Drive.Speed", "Robot.Drive.YawRate",
    "Robot.Drive.MotorCurrentLeft", "Robot.Drive.MotorCurrentRight",
    "Robot.Battery.Voltage", "Robot.Battery.Current", "Robot.Battery.StateOfCharge", "Robot.Battery.Temperature",
    "Robot.Payload.Mass", "Robot.Fork.Height", "Robot.Fork.PalletDetected", "Robot.Fork.LiftCurrent",
    "Robot.Safety.FieldSet", "Robot.Safety.ProtectiveFieldViolated", "Robot.Safety.WarningFieldViolated",
    "Robot.Safety.EStopPressed", "Robot.Safety.ScannerState", "Robot.Mission.Phase",
    "Robot.Field.DriveFaultCode", "Robot.Field.BrakeEngaged",
    "Robot.Safety.StopActive", "Robot.Safety.StopReason", "Robot.Safety.StopSeq",
    "Robot.Drive.SpeedLimit", "Robot.Drive.TargetSpeed", "Robot.Model.Distance", "Robot.Model.Speed",
    "Robot.Services.StopLogic.Pid", "Robot.Services.StopLogic.Generation", "Robot.Services.StopLogic.Variant",
]


def test_paths_and_types(tmp_path):
    out = tmp_path / "samestop-amr_v1.json"
    assert main(["catalog", str(SPEC), str(out)]) in (None, 0)
    cat = json.loads(out.read_text(encoding="utf-8"))
    assert list(cat) == ["Robot"]
    leaves = load_catalog(str(out))
    for p in NEW_PATHS + SPIKE_PATHS:
        assert p in leaves, p
    for p in leaves:
        for seg in p.split("."):
            assert seg and "." not in seg and "?" not in seg
    assert leaves["Robot.Replay.Seq"]["datatype"] == "uint32"
    assert leaves["Robot.Replay.SeqBegin"]["datatype"] == "uint32"
    assert leaves["Robot.Model.State"]["allowed"] == ["IDLE", "DRIVE", "STOPPED", "HOLD"]
    assert leaves["Robot.Services.StopLogic.Variant"]["allowed"] == ["unknown", "v1", "v2"]
    assert leaves["Robot.Drive.TargetSpeed"]["type"] == "sensor"
    assert leaves["Robot.Safety.LowSinceSeq"]["owner"] == "stop_logic"
    assert leaves["Robot.Replay.Seq"]["owner"] == "replay"
    assert leaves["Robot.Services.Drive.Pid"]["owner"] == "drive_model"


def test_committed_catalog_is_current(tmp_path):
    out = tmp_path / "c.json"
    cmd_catalog(str(SPEC), str(out))
    assert out.read_bytes() == COMMITTED.read_bytes()


def test_bad_spec_is_refused_not_asserted(tmp_path, capsys):
    import pytest
    spec = tmp_path / "s.yaml"
    spec.write_text("root: Robot\ndescription: x\nsignals:\n  A.B: {type: sensor, datatype: nope, owner: replay, description: d}\n")
    with pytest.raises(SystemExit) as ex:
        cmd_catalog(str(spec), str(tmp_path / "o.json"))
    assert ex.value.code == 2
    assert "unsupported datatype" in capsys.readouterr().err
