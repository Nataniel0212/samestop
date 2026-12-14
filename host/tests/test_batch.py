import copy
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from samestop import TOOL, cli, runner, verdict
from samestop.batch import (BATCH_KEYS, BatchRefusal, batch_kind, load_batch, next_batch_id, plan_slots, provenance,
                            slot_run_id, validate_batch, write_json)
from samestop.runner import RunnerError
from samestop.util import sha256_file
from test_report import A, B, C, D, ROOT, CASE_REL, plan_obj, real_classes, write_run  # noqa: F401
from test_runner import DRIVE_LOG, SIGTAP_ABSENT, SIGTAP_RUNNING, FakeVM, repo, DEPLOYS  # noqa: F401 (fixture)


# ------------------------------------------------------------- 1. runner rows: explicit run ids, sealing


def test_run_with_an_explicit_run_id(repo):
    vm = FakeVM()
    vm.root = repo
    rid = "det-1-001-rs-v1-k1500-t4"
    rec = runner.run("ramp_sag", "v1", 1500, "t4", say=lambda s: None, root=repo, target=vm, run_id=rid)
    assert rec["run_id"] == rid and rec["result"] == "PASS", rec["reason"]
    assert (repo / CASE_REL / "evidence/dev/runs" / rid / "verdict.json").is_file()
    assert any(f"samestop.ksh reset {rid} v1" in c for c in vm.calls)


@pytest.mark.parametrize("where", ["archive", "run folder"])
def test_run_refuses_a_used_run_id(repo, where):
    vm = FakeVM()
    vm.root = repo
    rid = "det-1-001-rs-v1-k1500-t4"
    used = runner.ARCHIVE / rid if where == "archive" else repo / CASE_REL / "evidence/dev/runs" / rid
    used.mkdir(parents=True)
    with pytest.raises(runner.RunnerRefusal, match="already used"):
        runner.run("ramp_sag", "v1", 1500, "t4", say=lambda s: None, root=repo, target=vm, run_id=rid)
    assert vm.calls == [] and DEPLOYS == []
    if where == "archive":
        assert not (repo / CASE_REL / "evidence").exists()
    else:
        assert list(used.iterdir()) == []


def test_run_refuses_a_bad_explicit_run_id(repo):
    vm = FakeVM()
    vm.root = repo
    with pytest.raises(ValueError):
        runner.run("ramp_sag", "v1", 1500, "t4", say=lambda s: None, root=repo, target=vm, run_id="x y")
    assert vm.calls == []


def test_run_batch_problem(tmp_path):
    ev = tmp_path / CASE_REL / "evidence"
    ev.mkdir(parents=True)
    p = lambda b: runner.run_batch_problem(b, root=tmp_path)  # noqa: E731
    assert p("dev") is None and p("det-3") is None
    assert "use samestop batch" in p("b1")
    assert "use samestop test" in p("rt2")
    assert "dev or det-<n>" in p("foo") and "dev or det-<n>" in p("det-0")
    (ev / "det-4").mkdir()
    (ev / "det-4" / "batch.json").write_text("{}\n")
    assert "samestop batch" in p("det-4")


def test_cli_run_refuses_batch_and_test_ids(capsys, monkeypatch):
    def boom(*a, **kw):
        raise AssertionError("samestop run must refuse before anything else")
    for name in ("run", "Target", "vm_lock"):
        monkeypatch.setattr(runner, name, boom)
    for batch, words in (("b1", "use samestop batch"), ("rt1", "use samestop test"), ("x", "dev or det-<n>")):
        with pytest.raises(SystemExit) as e:
            cli.main(["run", "--rec", "ramp_sag", "--rule", "v1", "--batch", batch])
        assert e.value.code == 2
        assert words in capsys.readouterr().err


def test_seal_interrupted(repo):
    out = repo / CASE_REL / "evidence/det-1/runs/det-1-003-rs-v1-k1500-t1"
    out.mkdir(parents=True)
    (out / "stoplogic.log").write_text("START run=x gen=1\n")
    (out / "drive.log").write_text(DRIVE_LOG)
    facts = {k: None for k in runner.FACT_KEYS} | {
        "case": "SS-0001-ramp-sag", "rec": "ramp_sag", "rule": "v1", "run_id": out.name, "vm": "t1", "speed": 1.0,
        "dev": False, "kill_requested": 1500, "git_commit": "a" * 40, "git_dirty": False}
    rec = runner.seal_interrupted(out, facts)
    assert rec["result"] == "INVALID"
    assert rec["reason"] == runner.SEAL_REASON == "run interrupted on the host before its verdict was written"
    assert rec["expected"] == 2010
    assert json.loads((out / "verdict.json").read_text()) == rec
    assert not (out / "drive.log").exists()
    assert (runner.ARCHIVE / out.name / "drive.log").read_text() == DRIVE_LOG
    assert rec["withheld"] == ["drive.log: runner error"]
    assert "run interrupted" in (runner.ARCHIVE / out.name / "invalid-detail.txt").read_text()
    with pytest.raises(RunnerError, match="already has a verdict"):
        runner.seal_interrupted(out, facts)


# ------------------------------------------------------------- 2. the plan: ids, slots, provenance, batch.json


def git(root, *args):
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def commit_all(root, msg="change"):
    git(root, "add", "-A")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", msg)


@pytest.fixture
def brepo(tmp_path, monkeypatch):
    """a git repo holding the case (real case.yaml, mapping and sessions), the catalog and the real .gitignore"""
    root = tmp_path / "repo"
    case = root / CASE_REL
    (case / "sessions").mkdir(parents=True)
    for f in ("case.yaml", "mapping.approved.yaml"):
        shutil.copy(ROOT / CASE_REL / f, case)
    for f in ("ramp_sag.jsonl", "sustained_low.jsonl", "expected.json"):
        shutil.copy(ROOT / CASE_REL / "sessions" / f, case / "sessions")
    (root / "catalog").mkdir()
    shutil.copy(ROOT / "catalog/samestop-amr_v1.json", root / "catalog")
    shutil.copy(ROOT / ".gitignore", root)
    git(root, "init", "-q")
    commit_all(root, "init")
    monkeypatch.setattr(runner, "ARCHIVE", tmp_path / "archive")
    return root


def test_batch_ids():
    for b, kind in (("det-1", "det"), ("det-99", "det"), ("b1", "b"), ("b12", "b"), ("rt3", "rt")):
        assert batch_kind(b) == kind
    for b in ("dev", "det-0", "det-100", "b0", "B1", "rt", "det1", "b1 "):
        with pytest.raises(BatchRefusal):
            batch_kind(b)


def test_next_batch_id(brepo):
    case = brepo / CASE_REL
    for b in ("det-1", "det-3", "b1", "rt2"):
        (case / "evidence" / b).mkdir(parents=True)
    (runner.ARCHIVE / "_batches" / "det-7").mkdir(parents=True)
    assert next_batch_id(case, "det") == "det-8"
    assert next_batch_id(case, "b") == "b2"
    assert next_batch_id(case, "rt") == "rt3"


def test_plan_follows_the_contract():
    classes = real_classes()
    assert [c["id"] for c in classes] == [A, B, C, D]
    letter = dict(zip([A, B, C, D], "ABCD"))
    slots = plan_slots(classes, 5, ["t1", "t2"])
    per_vm = {vm: " ".join(f"{s['n']}{letter[s['class']]}" for s in slots if s["vm"] == vm) for vm in ("t1", "t2")}
    assert per_vm == {"t1": "1A 3C 6B 8D 9A 11C 14B 16D 17A 19C", "t2": "2B 4D 5A 7C 10B 12D 13A 15C 18B 20D"}
    assert all(list(s) == ["n", "class", "vm", "run_id"] for s in slots)
    slots = plan_slots(classes, 20, ["t1", "t2"])
    assert [s["n"] for s in slots] == list(range(1, 81))
    for c in (A, B, C, D):
        for vm in ("t1", "t2"):
            assert sum(1 for s in slots if s["class"] == c and s["vm"] == vm) == 10
    assert all(s["run_id"] is None for s in slots)
    slots = plan_slots(classes, 1, ["t4"])
    assert len(slots) == 4 and {s["vm"] for s in slots} == {"t4"}


def test_slot_run_ids():
    assert slot_run_id("b1", 7, A, "t1") == "b1-007-rs-v1-k1500-t1"
    rid = slot_run_id("det-99", 999, B, "t10")
    assert len(rid) == 26 and runner.RUN_ID_RE.fullmatch(rid)


def test_provenance(brepo):
    case = brepo / CASE_REL
    p = provenance(case, root=brepo)
    assert list(p) == ["git_commit", "git_dirty", "tool", "catalog_sha256", "mapping_sha256", "mapping_digest",
                       "expected_sha256", "sessions"]
    assert p["git_commit"] == git(brepo, "rev-parse", "HEAD") and p["git_dirty"] is False
    assert p["tool"] == TOOL
    assert p["catalog_sha256"] == sha256_file(brepo / "catalog/samestop-amr_v1.json")
    assert p["mapping_sha256"] == sha256_file(case / "mapping.approved.yaml")
    assert p["mapping_digest"] == yaml.safe_load((case / "mapping.approved.yaml").read_text())["approval"]["digest"]
    assert p["expected_sha256"] == sha256_file(case / "sessions/expected.json")
    assert p["sessions"] == {
        "ramp_sag": {"sha256": sha256_file(case / "sessions/ramp_sag.jsonl"),
                     "recording_id": "ramp_sag.mcap#7da3153d", "synthetic": True},
        "sustained_low": {"sha256": sha256_file(case / "sessions/sustained_low.jsonl"),
                          "recording_id": "sustained_low.mcap#2ca21fad", "synthetic": True}}
    text = (case / "mapping.approved.yaml").read_text()
    (case / "mapping.approved.yaml").write_text(re.sub(r"(?m)^  digest: .*\n", "", text))
    with pytest.raises(BatchRefusal, match="approval.digest"):
        provenance(case, root=brepo)


def swap_first_keys(obj):
    keys = list(obj)
    keys[4], keys[5] = keys[5], keys[4]
    return {k: obj[k] for k in keys}


def drop(k):
    def f(o):
        del o[k]
        return o
    return f


def put(k, v):
    def f(o):
        o[k] = v
        return o
    return f


def bad_slot_id(o):
    o["slots"][0]["run_id"] = slot_run_id(o["batch"], 1, A, "t9")
    return o


def drop_slot(o):
    o["slots"].pop()
    return o


def wrong_class(o):
    o["slots"][0]["class"] = B
    return o


@pytest.mark.parametrize("change", [put("started", "x"), drop("tool"), swap_first_keys, put("purpose", "evidence"),
                                    bad_slot_id, drop_slot, put("count", 0), put("catalog_sha256", "3" * 63),
                                    put("vms", ["t1", "t1"]), wrong_class, put("git_dirty", "no")])
def test_batch_json_text_and_schema(tmp_path, change):
    obj = plan_obj()
    obj["slots"][0]["run_id"] = slot_run_id("det-2", 1, A, "t1")
    path = tmp_path / "det-2" / "batch.json"
    path.parent.mkdir()
    write_json(path, obj)
    assert path.read_text(encoding="utf-8") == json.dumps(obj, indent=1, ensure_ascii=False) + "\n"
    assert "–" in path.read_text(encoding="utf-8")   # the labels' en dashes stay as they are
    assert list(path.parent.glob("*.tmp")) == []
    assert validate_batch(obj) == [] and validate_batch(obj, path.parent) == []
    assert load_batch(path.parent) == obj
    assert list(obj) == list(BATCH_KEYS) and len(BATCH_KEYS) == 17
    assert validate_batch(obj, tmp_path / "det-3") != []
    bad = change(copy.deepcopy(obj))
    assert validate_batch(bad) != []
    write_json(path, bad)
    with pytest.raises(BatchRefusal):
        load_batch(path.parent)


def test_load_batch_without_batch_json(tmp_path):
    with pytest.raises(BatchRefusal, match="batch.json"):
        load_batch(tmp_path / "det-2")


# ------------------------------------------------------------- 3. running a batch, resume, samestop test

import contextlib  # noqa: E402
import os  # noqa: E402
import signal  # noqa: E402
import threading  # noqa: E402

from samestop import batch as batchmod  # noqa: E402
from samestop.batch import batch_lock, run_batch, run_test  # noqa: E402
from test_report import pass_reason  # noqa: E402

CLOCK_LINE = re.compile(r"\d{1,2}:\d{2}|\b\d+(\.\d+)? ?(s|ms|min)\b")


class FakeTarget:
    """What refuse_observer reads on a VM (R37: the one R33 probe): no samestop-sigtap, one (sigtap), or no ssh (dead)"""

    def __init__(self, vm, sigtap=0, dead=False):
        self.vm, self.sigtap, self.dead, self.calls = vm, sigtap, dead, []

    def read(self, cmd, timeout=60):
        self.calls.append(cmd)
        if self.dead:
            return 255, "", "ssh: connect to host 192.0.2.1 port 22: Connection refused\n"
        assert cmd == runner.OBSERVER_CMD
        return 0, SIGTAP_RUNNING if self.sigtap else SIGTAP_ABSENT, ""


def targets(**per_vm):
    return lambda vm: FakeTarget(vm, **per_vm.get(vm, {}))


def slot_n(run_id):
    return int(re.match(r"(?:det-\d+|b\d+|rt\d+)-(\d{3})-", run_id).group(1))


def fake_run(script=None, hook=None):
    """(fn, calls): fn stands in for runner.run and writes the run folder from batch.json's provenance (write_run);
    script(n, run_id) -> PASS | FAIL | INVALID | raise (no folder) | raise-after-folder (an INVALID runner error)"""
    calls = []

    def fn(rec, rule, kill_at=None, vm="t4", speed=1.0, case="SS-0001", batch="dev", do_deploy=True, dev=False,
           say=print, root=None, target=None, run_id=None):
        calls.append((vm, run_id, {"rec": rec, "rule": rule, "kill_at": kill_at, "speed": speed, "case": case,
                                   "batch": batch, "do_deploy": do_deploy, "dev": dev}))
        say(f"run {run_id}: {rec} rule {rule}")
        if hook:
            hook(vm, run_id)
        what = script(slot_n(run_id), run_id) if script else "PASS"
        if what == "raise":
            raise RunnerError("ssh went away")
        bdir = Path(root) / CASE_REL / "evidence" / batch
        obj = json.loads((bdir / "batch.json").read_text(encoding="utf-8"))
        slot = next(s for s in obj["slots"] if s["run_id"] == run_id)
        cls = next(c for c in obj["classes"] if c["id"] == slot["class"])
        e = cls["expect_stop"]
        if what == "raise-after-folder":
            write_run(bdir, obj, slot, cls, "INVALID", None, False, "runner error (RuntimeError)")
            raise RunnerError(f"run {run_id}: RuntimeError: ssh went away")
        if what == "PASS":
            return write_run(bdir, obj, slot, cls, "PASS", e, True, pass_reason(e))
        if what == "FAIL":
            stop = (e or 2000) + 1
            return write_run(bdir, obj, slot, cls, "FAIL", stop, True, f"stopped at #{stop}, expected #{e}")
        return write_run(bdir, obj, slot, cls, "INVALID", None, True, verdict.INPUT_CHECK_REASON)
    return fn, calls


def go_batch(root, batch="det-1", fn=None, factory=None, **kw):
    if not kw.get("resume"):
        kw.setdefault("count", 2)
        kw.setdefault("vms", ["t1", "t2"])
    lines = []
    code = run_batch(batch, "SS-0001", root=root, run_fn=fn, target_factory=factory or targets(), out=lines.append, **kw)
    return code, lines


def bdir_of(root, batch="det-1"):
    return root / CASE_REL / "evidence" / batch


def test_new_batch_runs_every_slot_and_reports(brepo):
    fn, calls = fake_run()
    code, lines = go_batch(brepo, fn=fn)
    assert code == 0 and len(calls) == 8
    bdir = bdir_of(brepo)
    obj = load_batch(bdir)
    for vm, rid, kw in calls:
        slot = next(s for s in obj["slots"] if s["run_id"] == rid)
        cls = next(c for c in obj["classes"] if c["id"] == slot["class"])
        assert kw == {"rec": cls["rec"], "rule": cls["rule"], "kill_at": cls["kill_at"], "speed": 1.0, "case": "SS-0001",
                      "batch": "det-1", "do_deploy": True, "dev": False}
        assert slot["vm"] == vm and rid == slot_run_id("det-1", slot["n"], slot["class"], vm)
    assert [slot_n(r) for vm, r, _ in calls if vm == "t1"] == [1, 3, 6, 8]
    assert all(s["run_id"] for s in obj["slots"])
    assert obj["git_commit"] == git(brepo, "rev-parse", "HEAD") and obj["purpose"] == "internal"
    assert (bdir / "summary.json").is_file() and (bdir / "summary.md").is_file()
    assert lines[0] == "batch det-1: 8 runs planned (4 classes × 2) on t1, t2; 0 done, 8 pending"
    assert "[t1] 001/008 rs-v1-k1500 det-1-001-rs-v1-k1500-t1 PASS stopped at #2010, as expected" in lines
    assert "[t1] run det-1-001-rs-v1-k1500-t1: ramp_sag rule v1" in lines
    assert "written cases/SS-0001-ramp-sag/evidence/det-1/summary.json, summary.md" in lines
    assert lines[-1] == "batch det-1: 8/8 runs done · PASS 8 · FAIL 0 · INVALID 0"
    assert (runner.ARCHIVE / "_batches/det-1/batch.log").read_text(encoding="utf-8").splitlines() == lines
    assert not [x for x in lines if CLOCK_LINE.search(x)]


@pytest.mark.parametrize("what,want", [("FAIL", 1), ("INVALID", 3)])
def test_exit_codes_follow_the_results(brepo, what, want):
    fn, calls = fake_run(script=lambda n, rid: what if n == 3 else "PASS")
    code, lines = go_batch(brepo, fn=fn)
    assert code == want and len(calls) == 8
    assert lines[-1] == f"batch det-1: 8/8 runs done · PASS 7 · FAIL {int(what == 'FAIL')} · INVALID {int(what == 'INVALID')}"


def dirty(root, stack):
    (root / ".gitignore").write_text((root / ".gitignore").read_text() + "# a local change\n")


def mkdir(rel):
    def prep(root, stack):
        (root / rel).mkdir(parents=True)
    return prep


def archive_batch(root, stack):
    (runner.ARCHIVE / "_batches" / "det-1").mkdir(parents=True)


def edit_case(*pairs):
    def prep(root, stack):
        p = root / CASE_REL / "case.yaml"
        text = p.read_text(encoding="utf-8")
        for old, new in pairs:
            assert old in text
            text = text.replace(old, new, 1)
        p.write_text(text, encoding="utf-8")
        commit_all(root)
    return prep


def no_digest(root, stack):
    p = root / CASE_REL / "mapping.approved.yaml"
    p.write_text(re.sub(r"(?m)^  digest: .*\n", "", p.read_text()))
    commit_all(root)


def edited_mapping(root, stack):
    """an entry of the approved mapping edited after approval (and committed): its digest no longer matches"""
    p = root / CASE_REL / "mapping.approved.yaml"
    text = p.read_text(encoding="utf-8")
    assert text.count("  confidence: 0.98\n") >= 1
    p.write_text(text.replace("  confidence: 0.98\n", "  confidence: 0.97\n", 1), encoding="utf-8")
    commit_all(root)


def changed_catalog(root, stack):
    """the catalog changed since the mapping was approved (and committed)"""
    p = root / "catalog/samestop-amr_v1.json"
    p.write_text(p.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    commit_all(root)


def hold(ctx):
    def prep(root, stack):
        stack.enter_context(ctx())
    return prep


@pytest.mark.parametrize("batch,kw,prep,words", [
    ("dev", {}, None, "not det-<n>, b<n> or rt<n>"),
    ("det-0", {}, None, "not det-<n>, b<n> or rt<n>"),
    ("det-1", {}, mkdir(CASE_REL / "evidence/det-1"), "exists"),
    ("det-1", {}, archive_batch, "exists"),
    ("det-2", {}, dirty, "uncommitted changes"),
    ("b1", {"count": 20}, dirty, "uncommitted changes"),
    ("b1", {}, None, "--smaller-approved-by"),
    ("b1", {"count": 20, "smaller_approved_by": "X"}, None, "only for a b<n> batch smaller"),
    ("det-2", {"smaller_approved_by": "X"}, None, "only for a b<n> batch smaller"),
    ("det-2", {}, hold(lambda: runner.vm_lock("t1")), "VM t1 is in use by another samestop process"),
    ("det-2", {}, hold(lambda: batch_lock("det-2")), "batch det-2 is in use by another samestop process"),
    ("det-2", {"factory": targets(t2={"sigtap": 1})}, None,
     r"samestop-sigtap is running on t2; batch runs refuse an observer \(R33\)"),
    ("det-2", {"factory": targets(t1={"dead": True})}, None, "VM t1 does not answer ssh"),
    ("det-2", {}, edit_case(("expect_stop: 2010", "expect_stop: 2011")), "oracle"),
    ("det-2", {}, edit_case(("id: rs-v1-k1500", "id: rs-v1-k2012"), ("kill_at: 1500", "kill_at: 2012")),
     "sensitive range"),
    ("det-2", {}, no_digest, "approval.digest"),
    ("det-2", {}, edited_mapping, "edited after approval"),
    ("det-2", {}, changed_catalog, "catalog changed since the mapping was approved"),
    ("det-2", {"count": 0}, None, "count"),
    ("det-2", {"count": 100}, None, "count"),
    ("det-2", {"vms": ["t1", "t1"]}, None, "twice"),
    ("det-2", {"vms": ["x"]}, None, "t<n>"),
    ("det-2", {"classes": "nope"}, None, "unknown class"),
    ("det-2", {"resume": True, "count": 2}, None, "--resume takes no"),
    ("det-2", {"resume": True, "classes": "all"}, None, "--resume takes no"),
    ("det-2", {"resume": True, "smaller_approved_by": "X"}, None, "--resume takes no"),
])
def test_refusals(brepo, capsys, batch, kw, prep, words):
    fn, calls = fake_run()
    kw = dict(kw)
    factory = kw.pop("factory", None)
    with contextlib.ExitStack() as stack:
        if prep:
            prep(brepo, stack)
        existed = bdir_of(brepo, batch).exists()
        logged = (runner.ARCHIVE / "_batches" / batch).exists()
        code, lines = go_batch(brepo, batch=batch, fn=fn, factory=factory, **kw)
    assert code == 2 and calls == [] and lines == []
    err = capsys.readouterr().err
    assert err.startswith("samestop batch: REFUSED: ") and re.search(words, err), err
    assert bdir_of(brepo, batch).exists() == existed
    assert (runner.ARCHIVE / "_batches" / batch).exists() == logged


def test_rt_may_run_on_a_dirty_tree(brepo):
    dirty(brepo, None)
    fn, calls = fake_run()
    code, _ = go_batch(brepo, batch="rt1", fn=fn, count=1, vms=["t4"])
    assert code == 0 and len(calls) == 4 and load_batch(bdir_of(brepo, "rt1"))["git_dirty"] is True


def test_smaller_evidence_batch_needs_a_name(brepo):
    fn, calls = fake_run()
    code, _ = go_batch(brepo, batch="b1", fn=fn, smaller_approved_by="X")
    obj = load_batch(bdir_of(brepo, "b1"))
    assert code == 0 and len(calls) == 8
    assert obj["smaller_approved_by"] == "X" and obj["purpose"] == "evidence" and obj["count"] == 2


def test_runner_error_stops_only_that_vm(brepo):
    fn, calls = fake_run(script=lambda n, rid: "raise" if n == 2 else "PASS")
    code, lines = go_batch(brepo, fn=fn)
    assert code == 4
    assert [slot_n(r) for vm, r, _ in calls if vm == "t1"] == [1, 3, 6, 8]
    assert [slot_n(r) for vm, r, _ in calls if vm == "t2"] == [2]
    assert "[t2] 002/008 rs-v1-k2500 not run: RunnerError: ssh went away; stopping t2" in lines
    assert lines[-1] == ("batch det-1: 4/8 runs done · PASS 4 · FAIL 0 · INVALID 0 · 4 pending "
                         "(resume: samestop batch det-1 --resume)")
    bdir = bdir_of(brepo)
    assert json.loads((bdir / "summary.json").read_text())["complete"] is False
    had = {p.name for p in (bdir / "runs").iterdir()}
    fn2, calls2 = fake_run()
    code, lines = go_batch(brepo, fn=fn2, resume=True)
    assert code == 0
    assert lines[0] == "batch det-1: 8 runs planned (4 classes × 2) on t1, t2; 4 done, 4 pending"
    assert sorted(slot_n(r) for _, r, _ in calls2) == [2, 4, 5, 7]
    assert "det-1-002-rs-v1-k2500-t2" in [r for _, r, _ in calls2]
    assert not had & {r for _, r, _ in calls2}
    assert json.loads((bdir / "summary.json").read_text())["complete"] is True


def test_runner_error_after_the_folder_is_a_done_invalid_row(brepo):
    fn, calls = fake_run(script=lambda n, rid: "raise-after-folder" if n == 2 else "PASS")
    code, lines = go_batch(brepo, fn=fn)
    assert code == 4
    assert ("[t2] 002/008 rs-v1-k2500 det-1-002-rs-v1-k2500-t2 INVALID runner error (RuntimeError); stopping t2"
            in lines)
    fn2, calls2 = fake_run()
    code, lines = go_batch(brepo, fn=fn2, resume=True)
    assert sorted(slot_n(r) for _, r, _ in calls2) == [4, 5, 7]
    assert code == 3
    assert lines[-1] == "batch det-1: 8/8 runs done · PASS 7 · FAIL 0 · INVALID 1"


def test_resume_seals_an_interrupted_folder(brepo):
    fn, _ = fake_run()
    assert go_batch(brepo, fn=fn)[0] == 0
    out = bdir_of(brepo) / "runs/det-1-003-rs-v2-k1500-t1"
    (out / "verdict.json").unlink()
    fn2, calls2 = fake_run()
    code, lines = go_batch(brepo, fn=fn2, resume=True)
    assert code == 3 and calls2 == []
    v = json.loads((out / "verdict.json").read_text())
    assert v["result"] == "INVALID" and v["reason"] == runner.SEAL_REASON and v["observer_forbidden"] is True
    assert ("batch det-1: sealed det-1-003-rs-v2-k1500-t1 as INVALID (run interrupted on the host before its verdict "
            "was written)") in lines
    assert json.loads((bdir_of(brepo) / "summary.json").read_text())["totals"]["INVALID"] == 1


def stop_after_both_start(stop):
    bar = threading.Barrier(2, timeout=20)

    def hook(vm, rid):
        bar.wait()
        stop.set()
    return hook


def test_stop_request_lets_runs_finish(brepo):
    stop = threading.Event()
    fn, calls = fake_run(hook=stop_after_both_start(stop))
    code, lines = go_batch(brepo, fn=fn, stop_event=stop)
    assert code == 4
    assert sorted((vm, slot_n(r)) for vm, r, _ in calls) == [("t1", 1), ("t2", 2)]
    assert sorted(p.name for p in (bdir_of(brepo) / "runs").iterdir()) == ["det-1-001-rs-v1-k1500-t1",
                                                                          "det-1-002-rs-v1-k2500-t2"]
    assert any(x.startswith("batch det-1: stop requested: no new runs; runs in progress finish") for x in lines)
    assert json.loads((bdir_of(brepo) / "summary.json").read_text())["complete"] is False


def test_sigterm_stops_new_runs_and_handlers_come_back(brepo):
    """A real SIGTERM to this process: a placeholder handler is installed first, so if the batch ever stopped
    installing its own, this test fails (the placeholder records the signal) instead of the whole pytest run dying."""
    caught = []

    def placeholder(signum, frame):
        caught.append(signum)
    original = signal.signal(signal.SIGTERM, placeholder)
    try:
        bar = threading.Barrier(2, timeout=20)
        stop = threading.Event()   # the batch's own SIGTERM handler sets it

        def hook(vm, rid):
            bar.wait()
            if vm == "t1":
                os.kill(os.getpid(), signal.SIGTERM)
                stop.wait(timeout=20)   # the main thread ran the handler before either run goes on (no race)
            bar.wait()
        fn, calls = fake_run(hook=hook)
        code, lines = go_batch(brepo, fn=fn, handle_signals=True, stop_event=stop)
        assert caught == []
        assert code == 4 and len(calls) == 2
        assert any(x.startswith("batch det-1: stop requested") for x in lines)
        assert signal.getsignal(signal.SIGTERM) is placeholder
    finally:
        signal.signal(signal.SIGTERM, original)


def partial(brepo):
    stop = threading.Event()
    fn, _ = fake_run(hook=stop_after_both_start(stop))
    assert go_batch(brepo, fn=fn, stop_event=stop)[0] == 4


def test_resume_moves_pending_slots(brepo):
    partial(brepo)
    fn, calls = fake_run()
    code, lines = go_batch(brepo, fn=fn, resume=True, vms=["t3"])
    assert code == 0
    obj = load_batch(bdir_of(brepo))
    assert obj["vms"] == ["t3"]
    assert [(s["vm"], s["run_id"]) for s in obj["slots"][:2]] == [("t1", "det-1-001-rs-v1-k1500-t1"),
                                                                 ("t2", "det-1-002-rs-v1-k2500-t2")]
    for s in obj["slots"][2:]:
        assert s["vm"] == "t3" and s["run_id"] == slot_run_id("det-1", s["n"], s["class"], "t3")
    assert [(vm, slot_n(r)) for vm, r, _ in calls] == [("t3", n) for n in range(3, 9)]


def follow_head(root):
    """batch.json's git_commit set to HEAD, so that only the change under test differs"""
    p = bdir_of(root) / "batch.json"
    obj = json.loads(p.read_text(encoding="utf-8"))
    obj["git_commit"] = git(root, "rev-parse", "HEAD")
    write_json(p, obj)


def new_commit(root):
    (root / "x.txt").write_text("x\n")
    commit_all(root)


def expected_newline(root):
    p = root / CASE_REL / "sessions/expected.json"
    p.write_text(p.read_text() + "\n")
    commit_all(root)
    follow_head(root)


def edited_short(root):
    edit_case(("short: ramp_sag v2 (fix)", "short: ramp_sag v2 (the fix)"))(root, None)
    follow_head(root)


def stray(root):
    (bdir_of(root) / "runs/zzz").mkdir()


@pytest.mark.parametrize("batch,change,words", [
    ("det-1", new_commit, "HEAD"), ("det-1", expected_newline, "expected_sha256"),
    ("det-1", edited_short, "class list"), ("det-1", stray, "zzz"), ("det-9", None, "batch.json")])
def test_resume_refuses_changes(brepo, capsys, batch, change, words):
    partial(brepo)
    if change:
        change(brepo)
    capsys.readouterr()
    fn, calls = fake_run()
    code, lines = go_batch(brepo, batch=batch, fn=fn, resume=True)
    assert code == 2 and calls == [] and lines == []
    assert words in capsys.readouterr().err


def test_head_change_stops_the_worker(brepo):
    first, second = threading.Barrier(2, timeout=20), threading.Barrier(2, timeout=20)

    def hook(vm, rid):
        first.wait()
        if vm == "t1":
            new_commit(brepo)
        second.wait()
    fn, calls = fake_run(hook=hook)
    code, lines = go_batch(brepo, fn=fn)
    assert code == 4 and len(calls) == 2
    for vm in ("t1", "t2"):
        assert any(x.startswith(f"[{vm}] HEAD or working tree differs from batch.json (git_commit ") and
                   x.endswith(f": stopping {vm}") for x in lines), lines


def test_samestop_test(brepo, capsys):
    case = brepo / CASE_REL
    fn, calls = fake_run()
    assert run_test(case, "t4", root=brepo, run_fn=fn, target_factory=targets()) == 0
    out = capsys.readouterr().out.splitlines()
    rel = "cases/SS-0001-ramp-sag/evidence/rt1/runs"
    assert out[-5:] == [f"{A}  PASS  stopped at #2010, as expected  -> {rel}/rt1-001-{A}-t4",
                        f"{B}  PASS  stopped at #2010, as expected  -> {rel}/rt1-002-{B}-t4",
                        f"{C}  PASS  no stop, as expected  -> {rel}/rt1-003-{C}-t4",
                        f"{D}  PASS  stopped at #2103, as expected  -> {rel}/rt1-004-{D}-t4",
                        "samestop test SS-0001: 4/4 expectations met"]
    assert {vm for vm, _, _ in calls} == {"t4"}
    obj = load_batch(case / "evidence/rt1")
    assert obj["purpose"] == "internal" and obj["count"] == 1 and obj["vms"] == ["t4"]
    fn, _ = fake_run(script=lambda n, rid: "FAIL" if n == 4 else "PASS")
    assert run_test(case, "t4", root=brepo, run_fn=fn, target_factory=targets()) == 1
    assert capsys.readouterr().out.splitlines()[-1] == "samestop test SS-0001: 3/4 expectations met (1 FAIL, 0 INVALID)"
    dirty(brepo, None)   # a dirty tree is allowed
    fn, _ = fake_run(script=lambda n, rid: "INVALID" if n == 1 else "PASS")
    assert run_test(case, "t4", root=brepo, run_fn=fn, target_factory=targets()) == 3
    out = capsys.readouterr().out.splitlines()
    assert out[-1] == "samestop test SS-0001: 3/4 expectations met (0 FAIL, 1 INVALID)"
    assert out[-5].startswith(f"{A}  INVALID  {verdict.INPUT_CHECK_REASON}") and "/rt3/runs/rt3-001-" in out[-5]
    elsewhere = brepo.parent / "elsewhere" / "SS-0001-ramp-sag"
    shutil.copytree(case, elsewhere)
    assert run_test(elsewhere, "t4", root=brepo, run_fn=fn, target_factory=targets()) == 2


def test_samestop_test_a_fail_beats_an_incomplete_batch(brepo, capsys):
    """a class FAILed and a later one could not run: exit 1 (the field bug is back), the incomplete note still printed"""
    fn, _ = fake_run(script=lambda n, rid: "FAIL" if n == 2 else "raise" if n == 3 else "PASS")
    assert run_test(brepo / CASE_REL, "t4", root=brepo, run_fn=fn, target_factory=targets()) == 1
    out = capsys.readouterr().out.splitlines()
    assert any(x.startswith("batch rt1: 2/4 runs done · PASS 1 · FAIL 1 · INVALID 0 · 2 pending ") and
               x.endswith("(resume: samestop batch rt1 --resume)") for x in out), out
    assert out[-3:] == [f"{C}  not run", f"{D}  not run",
                        "samestop test SS-0001: 1/4 expectations met (1 FAIL, 0 INVALID, 2 not run)"]
    fn, _ = fake_run(script=lambda n, rid: "INVALID" if n == 2 else "raise" if n == 3 else "PASS")
    assert run_test(brepo / CASE_REL, "t4", root=brepo, run_fn=fn, target_factory=targets()) == 4


@pytest.mark.parametrize("prep,words", [(edited_mapping, "edited after approval"),
                                        (changed_catalog, "catalog changed since the mapping was approved")])
def test_samestop_test_refuses_a_mapping_whose_approval_no_longer_holds(brepo, capsys, prep, words):
    prep(brepo, None)
    fn, calls = fake_run()
    assert run_test(brepo / CASE_REL, "t4", root=brepo, run_fn=fn, target_factory=targets()) == 2
    err = capsys.readouterr().err
    assert calls == [] and err.startswith("samestop batch: REFUSED: ") and words in err, err


def test_samestop_test_runner_error(brepo, capsys):
    fn, _ = fake_run(script=lambda n, rid: "raise" if n == 3 else "PASS")
    assert run_test(brepo / CASE_REL, "t4", root=brepo, run_fn=fn, target_factory=targets()) == 4
    out = capsys.readouterr().out.splitlines()
    assert out[-3:] == [f"{C}  not run", f"{D}  not run",
                        "samestop test SS-0001: 2/4 expectations met (0 FAIL, 0 INVALID, 2 not run)"]


# ------------------------------------------------------------- Task 13 minors: never exit 1 (FAIL) on an unexpected error


def test_an_unexpected_error_before_any_run_is_a_refusal(brepo, monkeypatch, capsys):
    def boom(*a, **kw):
        raise FileExistsError("evidence/det-1 appeared meanwhile")
    monkeypatch.setattr(batchmod, "provenance", boom)
    fn, calls = fake_run()
    code, lines = go_batch(brepo, fn=fn)
    assert code == 2 and calls == [] and lines == []
    err = capsys.readouterr().err
    assert "samestop batch: REFUSED: FileExistsError: evidence/det-1 appeared meanwhile" in err
    assert not bdir_of(brepo).exists()


def test_an_unexpected_error_after_the_batch_started_is_incomplete(brepo, monkeypatch, capsys):
    from samestop import report as reportmod

    def boom(bdir):
        raise OSError("disk full")
    monkeypatch.setattr(reportmod, "write_report", boom)
    fn, calls = fake_run()
    code, lines = go_batch(brepo, fn=fn)
    assert code == 4 and len(calls) == 8
    err = capsys.readouterr().err
    assert "samestop batch: OSError: disk full" in err and "samestop batch det-1 --resume" in err


def test_the_slot_write_failing_stops_that_vm_with_a_line(brepo, monkeypatch):
    real = batchmod.write_json
    n = []

    def flaky(path, obj):
        n.append(path)
        if len(n) == 2:    # the first write of a slot's run id (the first write is the new batch.json)
            raise OSError("no space left")
        return real(path, obj)
    monkeypatch.setattr(batchmod, "write_json", flaky)
    fn, calls = fake_run()
    code, lines = go_batch(brepo, fn=fn, vms=["t1"], count=1)
    assert code == 4 and calls == []
    assert "[t1] 001/004 rs-v1-k1500 not run: OSError: no space left; stopping t1" in lines
    assert lines[-1].startswith("batch det-1: 0/4 runs done") and "4 pending" in lines[-1]


def test_samestop_test_unexpected_errors(brepo, monkeypatch, capsys):
    case = brepo / CASE_REL

    def boom(*a, **kw):
        raise PermissionError("evidence not readable")
    monkeypatch.setattr(batchmod, "next_batch_id", boom)
    assert run_test(case, "t4", root=brepo, run_fn=fake_run()[0], target_factory=targets()) == 2
    assert "samestop test: REFUSED: PermissionError: evidence not readable" in capsys.readouterr().err
    monkeypatch.undo()
    monkeypatch.setattr(runner, "ARCHIVE", brepo.parent / "archive")
    real_verdict = batchmod._verdict
    monkeypatch.setattr(batchmod, "_verdict", lambda folder: real_verdict(folder) and {"result": "PASS"})
    fn, calls = fake_run()
    code = run_test(case, "t4", root=brepo, run_fn=fn, target_factory=targets())
    assert code == 4 and len(calls) == 4
    assert "samestop test: KeyError" in capsys.readouterr().err


@pytest.mark.parametrize("cmd,argv", [("run_batch", ["batch", "det-5"]), ("run_test", ["test", "../cases/x"])])
def test_cli_batch_and_test_catch_all(monkeypatch, capsys, cmd, argv):
    def boom(*a, **kw):
        raise RuntimeError("unexpected")
    monkeypatch.setattr(batchmod, cmd, boom)
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    assert e.value.code == 4
    assert "RuntimeError: unexpected" in capsys.readouterr().err


def test_cli_batch_and_test(monkeypatch, capsys):
    got = []
    monkeypatch.setattr(batchmod, "run_batch", lambda *a, **kw: got.append(("batch", a, kw)) or 0)
    monkeypatch.setattr(batchmod, "run_test", lambda *a, **kw: got.append(("test", a, kw)) or 3)
    for argv, code in ((["batch", "det-5", "--count", "1", "--vms", "t1,t2"], 0), (["batch", "b2", "--resume"], 0),
                       (["test", "../cases/SS-0001-ramp-sag"], 3)):
        with pytest.raises(SystemExit) as e:
            cli.main(argv)
        assert e.value.code == code
    assert got == [("batch", ("det-5", "SS-0001", None, 1, ["t1", "t2"], None, False), {"handle_signals": True}),
                   ("batch", ("b2", "SS-0001", None, None, None, None, True), {"handle_signals": True}),
                   ("test", ("../cases/SS-0001-ramp-sag", "t4", "all"), {"handle_signals": True})]
