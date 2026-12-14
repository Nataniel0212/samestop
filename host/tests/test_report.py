import copy
import json
import re
import shutil
from pathlib import Path

import pytest

from samestop import cli, verdict
from samestop.batch import BATCH_SCHEMA, batch_kind, plan_slots, slot_run_id, write_json
from samestop.casefile import CLASS_KEYS, load_case
from samestop.report import ReportError, build_summary, claim, render_md, validate_summary, write_report

ROOT = Path(__file__).resolve().parents[2]
CASE_REL = Path("cases/SS-0001-ramp-sag")
A, B, C, D = "rs-v1-k1500", "rs-v1-k2500", "rs-v2-k1500", "sl-v2-k1500"
PROV = {"git_commit": "0123456789abcdef0123456789abcdef01234567", "git_dirty": False, "tool": "samestop 0.1",
        "catalog_sha256": "3" * 64, "mapping_sha256": "9" * 64, "mapping_digest": "2" * 64, "expected_sha256": "e" * 64,
        "sessions": {"ramp_sag": {"sha256": "a" * 64, "recording_id": "ramp_sag.mcap#7da3153d", "synthetic": True},
                     "sustained_low": {"sha256": "5" * 64, "recording_id": "sustained_low.mcap#2ca21fad",
                                       "synthetic": True}}}
TOP_KEYS = ["schema", "case", "case_id", "case_title", "batch", "purpose", "synthetic", "git_commit", "git_dirty", "tool",
            "catalog_sha256", "mapping_sha256", "mapping_digest", "sessions", "vms", "complete", "totals", "headline",
            "classes"]
HEADLINE = ("ramp_sag v1 (as shipped): STOP at #2010 in 2/2 · ramp_sag v1, killed after the stop: still stopped at #2010 "
            "in 2/2 · ramp_sag v2 (fix): no stop in 1/2 (1 INVALID) · sustained_low v2 (truly low battery): STOP at #2103 "
            "in 1/2 (1 FAIL) · samestop-stoplogic killed mid-replay in 8/8 runs")
NOT_COUNTED = "– (INVALID, does not count)"   # the stop cell of an INVALID row in summary.md
CLOCK = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}:\d{2}|T\d{6}|\b(ms|seconds?|duration|elapsed)\b")


def real_classes():
    return [{k: c[k] for k in CLASS_KEYS} for c in load_case(ROOT / CASE_REL)["classes"]]


def plan_obj(batch="det-2", count=2, vms=("t1", "t2"), prov=PROV, smaller=None):
    """a planned batch.json object (contract 1.4), every slot pending"""
    classes = real_classes()
    return {"schema": BATCH_SCHEMA, "batch": batch, "purpose": "evidence" if batch_kind(batch) == "b" else "internal",
            "case": "SS-0001-ramp-sag", **copy.deepcopy(prov), "classes": classes, "count": count,
            "smaller_approved_by": smaller, "vms": list(vms), "slots": plan_slots(classes, count, list(vms))}


def pass_reason(e):
    return "no stop, as expected" if e is None else f"stopped at #{e}, as expected"


def write_run(batch_dir, obj, slot, cls, result, stop, killed, reason):
    """runs/<run_id>/stoplogic.log and verdict.json of a run, with the provenance of the batch.json object obj"""
    rid = slot["run_id"]
    out = Path(batch_dir) / "runs" / rid
    out.mkdir(parents=True)
    (out / "stoplogic.log").write_text(f"START run={rid} gen=1\n")
    v = {"result": result, "reason": reason, "case": obj["case"], "rec": cls["rec"], "rule": cls["rule"],
         "run_id": rid, "vm": slot["vm"], "speed": 1.0, "dev": False, "stop_seq_log": stop, "stop_seq_qpp": stop,
         "kill_requested": cls["kill_at"], "kill_actual": cls["kill_at"] if killed else None,
         "git_commit": obj["git_commit"], "git_dirty": obj["git_dirty"], "catalog_sha256": obj["catalog_sha256"],
         "mapping_sha256": obj["mapping_sha256"], "session_sha256": obj["sessions"][cls["rec"]]["sha256"]}
    (out / "verdict.json").write_text(json.dumps(v, indent=1) + "\n")
    return v


def make_batch(root, batch="det-2", count=2, vms=("t1", "t2"), outcome=None, prov=PROV):
    """root/cases/SS-0001-ramp-sag/evidence/<batch>/ with batch.json and the run folders outcome(n, slot, cls) gives:
    None (pending), "noverdict" (a folder without verdict.json) or (result, stop, killed, reason); default PASS"""
    case = root / CASE_REL
    (case / "sessions").mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / CASE_REL / "case.yaml", case)
    for rec in ("ramp_sag", "sustained_low"):
        (case / "sessions" / f"{rec}.jsonl").touch()
    obj = plan_obj(batch, count, vms, prov)
    bdir = case / "evidence" / batch
    bdir.mkdir(parents=True)
    classes = {c["id"]: c for c in obj["classes"]}
    for slot in obj["slots"]:
        cls = classes[slot["class"]]
        o = outcome(slot["n"], slot, cls) if outcome else "default"
        if o is None:
            continue
        slot["run_id"] = slot_run_id(batch, slot["n"], slot["class"], slot["vm"])
        if o == "noverdict":
            (bdir / "runs" / slot["run_id"]).mkdir(parents=True)
            continue
        if o == "default":
            o = ("PASS", cls["expect_stop"], True, pass_reason(cls["expect_stop"]))
        write_run(bdir, obj, slot, cls, *o)
    write_json(bdir / "batch.json", obj)
    return bdir


def example(n, slot, cls):
    """contract 4: all PASS and killed, but n 7 INVALID and n 8 FAIL"""
    if n == 7:
        return ("INVALID", None, True, verdict.INPUT_CHECK_REASON)   # R49: what new verdicts publish
    if n == 8:
        return ("FAIL", 2104, True, "stopped at #2104 (QPP #2104), expected #2103")
    return ("PASS", cls["expect_stop"], True, pass_reason(cls["expect_stop"]))


def by_id(s, cid):
    return next(c for c in s["classes"] if c["id"] == cid)


def test_summary_of_the_contract_example(tmp_path):
    s = build_summary(make_batch(tmp_path, outcome=example))
    assert s["headline"] == HEADLINE
    assert s["totals"] == {"planned": 8, "runs": 8, "pending": 0, "PASS": 6, "FAIL": 1, "INVALID": 1, "killed": 8}
    assert s["complete"] is True and s["vms"] == ["t1", "t2"]
    assert by_id(s, D)["stops"] == [{"stop": 2103, "count": 1}, {"stop": 2104, "count": 1}]
    assert by_id(s, C)["stops"] == [{"stop": None, "count": 1}]
    assert by_id(s, C)["counts"] == {"PASS": 1, "FAIL": 0, "INVALID": 1}
    a = by_id(s, A)
    assert [(r["n"], r["vm"]) for r in a["runs"]] == [(1, "t1"), (5, "t2")]
    assert a["runs"][0] == {"n": 1, "run_id": "det-2-001-rs-v1-k1500-t1", "vm": "t1", "result": "PASS", "stop": 2010,
                            "killed": True, "reason": "stopped at #2010, as expected",
                            "path": "runs/det-2-001-rs-v1-k1500-t1/"}
    assert list(a) == ["id", "label", "short", "rec", "rule", "kill_at", "expected_stop", "claim", "planned", "counts",
                       "stops", "killed", "runs"]
    assert a["planned"] == 2 and a["killed"] == 2 and a["claim"] == "STOP at #2010"
    assert by_id(s, B)["claim"] == "still stopped at #2010" and by_id(s, C)["claim"] == "no stop"
    assert list(s) == TOP_KEYS
    assert s["case_title"] == "Pallet robot stopped mid-aisle at 19% battery" and s["case_id"] == "SS-0001"
    assert s["purpose"] == "internal" and s["synthetic"] is True and s["mapping_digest"] == "2" * 64
    assert validate_summary(s) == []


def test_claim():
    assert claim(None, 1500) == "no stop"
    assert claim(2010, 2500) == "still stopped at #2010"
    assert claim(2010, 1500) == "STOP at #2010"


def test_incomplete_batch(tmp_path):
    s = build_summary(make_batch(tmp_path, outcome=lambda n, slot, cls: None if n == 8 else example(n, slot, cls)))
    assert s["complete"] is False and s["totals"]["pending"] == 1 and s["totals"]["runs"] == 7
    assert s["headline"].endswith(" · batch incomplete: 7 of 8 planned runs")
    d = by_id(s, D)
    assert len(d["runs"]) == 1 and d["planned"] == 2
    assert validate_summary(s) == []


def test_report_files_are_deterministic(tmp_path):
    bdir = make_batch(tmp_path, outcome=example)
    s = write_report(bdir)
    first = [(bdir / f).read_bytes() for f in ("summary.json", "summary.md")]
    write_report(bdir)
    assert [(bdir / f).read_bytes() for f in ("summary.json", "summary.md")] == first
    assert (bdir / "summary.json").read_text(encoding="utf-8") == json.dumps(s, indent=1, ensure_ascii=False) + "\n"
    for f in ("summary.json", "summary.md", "batch.json"):
        assert not CLOCK.search((bdir / f).read_text(encoding="utf-8")), f
    assert list(bdir.glob("*.tmp")) == []


def md_lines(bdir, s=None, with_dir=True):
    s = s or build_summary(bdir)
    text = render_md(s, bdir if with_dir else None)
    assert text.endswith("\n") and not text.endswith("\n\n")
    return text.split("\n")[:-1], s


def test_summary_md(tmp_path):
    bdir = make_batch(tmp_path, outcome=example)
    lines, s = md_lines(bdir)
    assert lines[0] == "# SameStop evidence: batch det-2, case SS-0001"
    assert lines[2] == ("**SYNTHETIC RECORDING – not customer data.** Modelled on publicly reported failure mechanisms. "
                        "Electrical figures are an illustrative model.")
    assert "Internal batch – not published evidence." in lines
    assert "Case SS-0001: Pallet robot stopped mid-aisle at 19% battery" in lines
    (bold,) = [x for x in lines if x.startswith("**") and x.endswith("**") and "killed mid-replay" in x]
    assert re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", bold)[2:-2] == s["headline"]
    assert "[2/2](#class-rs-v1-k1500)" in bold and "[8/8](#all-runs)" in bold and "([1 FAIL](#class-sl-v2-k1500))" in bold
    for want in (
            "| [ramp_sag v1 (as shipped)](#class-rs-v1-k1500) | ramp_sag | v1 | 1500 | #2010 | [2 of 2](#class-rs-v1-k1500) "
            "| [2](#class-rs-v1-k1500) | [0](#class-rs-v1-k1500) | [0](#class-rs-v1-k1500) | [#2010 × 2](#class-rs-v1-k1500) |",
            "| [ramp_sag v2 (fix)](#class-rs-v2-k1500) | ramp_sag | v2 | 1500 | no stop | [2 of 2](#class-rs-v2-k1500) "
            "| [1](#class-rs-v2-k1500) | [0](#class-rs-v2-k1500) | [1](#class-rs-v2-k1500) | [no stop × 1](#class-rs-v2-k1500) |",
            "| [sustained_low v2 (truly low battery)](#class-sl-v2-k1500) | sustained_low | v2 | 1500 | #2103 "
            "| [2 of 2](#class-sl-v2-k1500) | [1](#class-sl-v2-k1500) | [1](#class-sl-v2-k1500) | [0](#class-sl-v2-k1500) "
            "| [#2103 × 1, #2104 × 1](#class-sl-v2-k1500) |",
            "| **All** | | | | | [8 of 8](#all-runs) | [6](#all-runs) | [1](#all-runs) | [1](#all-runs) | |",
            "Plan and provenance: [batch.json](batch.json) · machine-readable: [summary.json](summary.json)",
            f"| Commit | `{'0123456789abcdef0123456789abcdef01234567'}` |",
            f"| Mapping approval digest | `{'2' * 64}` |",
            f"| Session ramp_sag | `ramp_sag.mcap#7da3153d` · sha256 `{'a' * 64}` |",
            f"| Catalog sha256 | `{'3' * 64}` |",
            "| VMs | t1, t2 |",
            "| Tool | samestop 0.1 |",
            "## All runs",
            "### Class sl-v2-k1500",
            "v2 fix – sustained_low, a truly low battery – stop logic killed at input sample 1500. Expected: STOP at #2103.",
            "| # | Run | VM | Result | Stop sample | Reason |",
            "| [8](runs/det-2-008-sl-v2-k1500-t1/) | [det-2-008-sl-v2-k1500-t1](runs/det-2-008-sl-v2-k1500-t1/) | t1 "
            "| [FAIL](runs/det-2-008-sl-v2-k1500-t1/verdict.json) | [#2104](runs/det-2-008-sl-v2-k1500-t1/stoplogic.log) "
            "| stopped at #2104 (QPP #2104), expected #2103 |"):
        assert want in lines, want
    assert "Every run of the batch is listed below, FAIL and INVALID included; none is left out. INVALID = the run does " \
           "not count; its verdict.json says why." in lines
    assert not any(x.startswith("Pending:") for x in lines)
    assert "" not in [lines[i] for i in range(len(lines)) if i and lines[i - 1] == "" and lines[i] == ""]
    run7 = "runs/det-2-007-rs-v2-k1500-t2/"
    assert any(f"| [{NOT_COUNTED}]({run7}stoplogic.log) |" in x for x in lines)
    # R49: the reasons copied from the verdicts name no frame, gap or tripwire
    assert not re.search(r"frame|gap|tripwire", "\n".join(lines), re.I)
    assert not re.search(r"frame|gap|tripwire", json.dumps(s), re.I)
    (bdir / run7 / "stoplogic.log").unlink()
    lines, _ = md_lines(bdir)
    assert any(f"| [{NOT_COUNTED}]({run7}) |" in x for x in lines)
    lines, _ = md_lines(bdir, with_dir=False)
    assert any(f"| [{NOT_COUNTED}]({run7}stoplogic.log) |" in x for x in lines)


def test_an_invalid_row_never_reads_as_a_stop_or_no_stop(tmp_path):
    """b1 showed "no stop" for INVALID rows whose logs show a STOP: an INVALID row's stop cell says it does not count,
    whatever the verdict recorded; the class's Stop samples column still lists PASS and FAIL runs only."""
    def outcome(n, slot, cls):
        if n == 1:
            return ("INVALID", 2010, True, verdict.INPUT_CHECK_REASON)   # the logs show a stop
        if n == 3:
            return ("INVALID", None, True, verdict.INPUT_CHECK_REASON)
        return "default"
    bdir = make_batch(tmp_path, outcome=outcome)
    lines, s = md_lines(bdir)
    rows = {x.split("|")[2].strip(): x for x in lines if x.startswith("| [") and "/verdict.json)" in x}
    for n, cid in ((1, A), (3, C)):
        rid = f"det-2-{n:03d}-{cid}-t1"
        row = rows[f"[{rid}](runs/{rid}/)"]
        assert f"| [{NOT_COUNTED}](runs/{rid}/stoplogic.log) |" in row, row
        assert "no stop" not in row and "#2010" not in row, row
    assert "| [#2010 × 1](#class-rs-v1-k1500) |" in lines[[i for i, x in enumerate(lines)
                                                         if x.startswith("| [ramp_sag v1 (as shipped)]")][0]]
    assert "| [no stop × 1](#class-rs-v2-k1500) |" in "\n".join(lines)
    passing = rows["[det-2-005-rs-v1-k1500-t2](runs/det-2-005-rs-v1-k1500-t2/)"]
    assert "| [#2010](runs/det-2-005-rs-v1-k1500-t2/stoplogic.log) |" in passing
    assert by_id(s, A)["runs"][0]["stop"] == 2010   # summary.json keeps what the verdict recorded


def test_summary_md_evidence_pending_and_dirty(tmp_path):
    bdir = make_batch(tmp_path, batch="b1", outcome=lambda n, slot, cls: None if n == 8 else "default",
                      prov={**PROV, "git_dirty": True})
    lines, s = md_lines(bdir)
    assert lines[0] == "# SameStop evidence: batch b1, case SS-0001"
    assert not any("Internal batch" in x for x in lines)
    assert "Pending: 1 planned runs not run." in lines
    assert f"| Commit | `{PROV['git_commit']}` (uncommitted changes) |" in lines
    (bold,) = [x for x in lines if x.startswith("**") and "killed mid-replay" in x]
    assert bold.endswith(" · batch incomplete: [7 of 8](#all-runs) planned runs**")


def test_a_bar_in_a_reason_is_escaped(tmp_path):
    bdir = make_batch(tmp_path, outcome=lambda n, slot, cls: ("INVALID", None, False, "a | b") if n == 1 else "default")
    lines, s = md_lines(bdir)
    assert any(x.endswith("| a \\| b |") for x in lines)
    assert by_id(s, A)["killed"] == 1 and s["totals"]["killed"] == 7
    assert s["headline"].endswith("samestop-stoplogic killed mid-replay in 7/8 runs")


VERDICT_CHANGES = {"case": "SS-0002-x", "rec": "sustained_low", "rule": "v2", "run_id": "det-2-001-rs-v1-k1500-t9",
                   "vm": "t9", "kill_requested": 1501, "speed": 0.5, "dev": True, "git_commit": "f" * 40,
                   "git_dirty": True, "catalog_sha256": "f" * 64, "mapping_sha256": "f" * 64, "session_sha256": "f" * 64}


def change_verdict(key, value):
    def f(bdir):
        p = bdir / "runs/det-2-001-rs-v1-k1500-t1/verdict.json"
        v = json.loads(p.read_text())
        v[key] = value
        p.write_text(json.dumps(v, indent=1) + "\n")
    return f


def stray_folder(bdir):
    (bdir / "runs/x").mkdir()


def no_verdict(bdir):
    (bdir / "runs/det-2-003-rs-v2-k1500-t1/verdict.json").unlink()


def no_batch_json(bdir):
    (bdir / "batch.json").unlink()


def bad_batch_json(bdir):
    obj = json.loads((bdir / "batch.json").read_text())
    obj["count"] = 0
    write_json(bdir / "batch.json", obj)


@pytest.mark.parametrize("change,code,words", [
    (no_verdict, 1, r"det-2-003-rs-v2-k1500-t1.*--resume"), (stray_folder, 1, r"runs/x/"),
    *[(change_verdict(k, v), 1, rf"det-2-001-rs-v1-k1500-t1.*{k}") for k, v in VERDICT_CHANGES.items()],
    (no_batch_json, 2, "batch.json"), (bad_batch_json, 2, "count")])
def test_report_refuses(tmp_path, change, code, words):
    bdir = make_batch(tmp_path, outcome=example)
    write_report(bdir)
    before = [(bdir / f).read_bytes() for f in ("summary.json", "summary.md")]
    change(bdir)
    with pytest.raises(ReportError, match=words) as e:
        write_report(bdir)
    assert e.value.code == code
    assert [(bdir / f).read_bytes() for f in ("summary.json", "summary.md")] == before


def test_report_writes_nothing_when_it_refuses(tmp_path):
    bdir = make_batch(tmp_path, outcome=lambda n, slot, cls: "noverdict" if n == 2 else "default")
    with pytest.raises(ReportError, match="--resume") as e:
        write_report(bdir)
    assert e.value.code == 1
    assert not (bdir / "summary.json").exists() and not (bdir / "summary.md").exists()


def test_rt_batch_may_be_dirty(tmp_path):
    bdir = make_batch(tmp_path, batch="rt1", count=1, vms=("t4",))
    change_rt = bdir / "runs/rt1-001-rs-v1-k1500-t4/verdict.json"
    v = json.loads(change_rt.read_text())
    v["git_dirty"] = True
    change_rt.write_text(json.dumps(v, indent=1) + "\n")
    s = write_report(bdir)
    assert s["complete"] is True and s["totals"]["PASS"] == 4 and s["vms"] == ["t4"]


def mutate(path, value=None, delete=False):
    def f(s):
        *head, last = path
        d = s
        for k in head:
            d = d[k]
        if delete:
            del d[last]
        else:
            d[last] = value
        return s
    return f


def swap_stops(s):
    by_id(s, D)["stops"].reverse()
    return s


@pytest.mark.parametrize("change", [
    mutate(["duration"], 1), mutate(["classes", 0, "duration"], 1), mutate(["classes", 0, "runs", 0, "duration"], 1),
    mutate(["headline"], "ramp_sag v1 (as shipped): STOP at #2010 in 2/2"), mutate(["classes", 0, "counts", "PASS"], 1),
    swap_stops, mutate(["classes", 0, "runs", 0, "path"], "runs/other/"), mutate(["vms"], ["t2", "t1"]),
    mutate(["classes", 0, "claim"], "no stop"), mutate(["totals", "killed"], 7), mutate(["classes", 0, "killed"], 1),
    mutate(["classes", 0, "runs", 0, "run_id"], "det-2-001-rs-v1-k1500-t2"), mutate(["case_title"], 7),
    mutate(["git_commit"], "x" * 40), mutate(["synthetic"], "yes"), mutate(["classes", 0, "runs", 0, "result"], "OK")])
def test_validate_summary_catches(tmp_path, change):
    s = build_summary(make_batch(tmp_path, outcome=example))
    assert validate_summary(s) == []
    assert validate_summary(change(copy.deepcopy(s))) != []


def test_validate_summary_catches_complete_while_pending(tmp_path):
    s = build_summary(make_batch(tmp_path, outcome=lambda n, slot, cls: None if n == 8 else "default"))
    assert validate_summary(s) == []
    s["complete"] = True
    assert validate_summary(s) != []


def test_summary_fixtures_follow_the_schema():
    for f in sorted((ROOT / "host/tests/fixtures").glob("summary_*.json")):
        assert validate_summary(json.loads(f.read_text(encoding="utf-8"))) == [], f.name


def test_cli_report_from_inside_the_batch_folder(tmp_path, monkeypatch, capsys):
    """Task 13 M2: the path is resolved before its parents are read: `samestop report .` from the batch folder and a
    one-component path from the evidence folder work; a one-component path that is no batch is a clean refusal."""
    bdir = make_batch(tmp_path, outcome=example)
    monkeypatch.chdir(bdir)
    with pytest.raises(SystemExit) as e:
        cli.main(["report", "."])
    assert e.value.code == 0 and capsys.readouterr().out.splitlines()[0] == HEADLINE
    monkeypatch.chdir(bdir.parent)
    with pytest.raises(SystemExit) as e:
        cli.main(["report", "det-2"])
    assert e.value.code == 0
    capsys.readouterr()
    for where in (tmp_path, Path("/")):
        monkeypatch.chdir(where)
        with pytest.raises(SystemExit) as e:
            cli.main(["report", "nothing-here"])
        assert e.value.code == 2
        err = capsys.readouterr().err
        assert err.startswith("samestop report: ") and "Traceback" not in err


def test_report_refuses_a_folder_too_near_the_root(tmp_path, monkeypatch):
    bdir = make_batch(tmp_path, outcome=example)
    monkeypatch.setattr("samestop.batch.load_batch", lambda d: json.loads((bdir / "batch.json").read_text()))
    with pytest.raises(ReportError, match="not a batch folder") as e:
        build_summary(Path("/det-2"))
    assert e.value.code == 2


def test_cli_report_catch_all(tmp_path, monkeypatch, capsys):
    from samestop import report as reportmod

    def boom(d):
        raise OSError("disk full")
    monkeypatch.setattr(reportmod, "write_report", boom)
    with pytest.raises(SystemExit) as e:
        cli.main(["report", str(tmp_path)])
    assert e.value.code == 2
    assert "samestop report: OSError: disk full" in capsys.readouterr().err


def test_cli_report(tmp_path, capsys):
    bdir = make_batch(tmp_path, outcome=example)
    with pytest.raises(SystemExit) as e:
        cli.main(["report", str(bdir)])
    assert e.value.code == 0
    assert capsys.readouterr().out.splitlines() == [HEADLINE, f"written {bdir}/summary.json, summary.md"]
    (bdir / "batch.json").unlink()
    with pytest.raises(SystemExit) as e:
        cli.main(["report", str(bdir)])
    assert e.value.code == 2
    assert capsys.readouterr().err.startswith("samestop report: ")
