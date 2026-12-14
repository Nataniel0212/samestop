"""samestop batch: every class of a case, count times, on one or more VMs; samestop test: every class once on one VM.

  samestop batch BATCH [--case SS-0001] [--classes all|ID[,ID...]] [--count 20] [--vms t1,t2] [--smaller-approved-by NAME]
  samestop batch BATCH [--case SS-0001] --resume [--vms tA[,tB...]]
  samestop test <case dir> [--vm t4] [--classes all|ID[,ID...]]

Batch ids: det-<n> (internal checks), b<n> (evidence), rt<n> (one samestop test); n is 1..99 and an id is never used
twice (next_batch_id counts the case's evidence folders and ARCHIVE/_batches). The plan is pinned: classes in
case.yaml order (c = 0..C-1), rounds r = 0..count-1, slot n = r*C + c + 1 on VM vms[(r + c) mod len(vms)]. Each slot
runs as <batch>-<nnn>-<class id>-<vm> (no clock value in it). cases/<case>/evidence/<batch>/batch.json holds the plan
and its provenance (commit, catalog, mapping, approval digest, expected.json, sessions); a slot's run id is written
into it before its run starts.

One worker thread per VM runs that VM's slots in ascending n through runner.run (speed 1, deploy, never --dev). A run
that returns marks its slot done, whatever its result; any exception stops that VM's worker (its slot stays pending
unless a run folder exists, which then holds the run's INVALID verdict). Before each run the worker checks that HEAD
(and, for det and b, a clean tree) is still what batch.json records. The first SIGINT or SIGTERM starts no new run and
lets runs in progress finish; a second SIGINT exits at once (resume seals what it left). At the end the batch writes
its report (samestop report) when at least one slot is done.

Refused before any run, and for a new batch before any file is written (exit 2): an id that is not det-<n>, b<n> or
rt<n>; a new batch whose folder or archive entry exists; resume without a valid batch.json; the batch lock or a VM lock
held by another samestop process; HEAD unresolvable; det or b on a dirty tree (rt may be dirty); case.yaml invalid; a
class whose expect_stop differs from the oracle or from expected.json, or whose kill_at lies in a sensitive range or on
a decision frame; no approval digest in the approved mapping, or one that no longer matches the mapping or the
catalog (as samestop convert checks it); a b<n> batch that is not every class x 20 without
--smaller-approved-by; a VM that does not answer ssh; samestop-sigtap running on a VM (R33); on resume, a commit,
provenance or class list that differs from batch.json, or a folder under runs/ that no slot names.

Resume: a slot whose run folder holds verdict.json is done; a folder without one is sealed INVALID
(runner.seal_interrupted) and is done; a slot without a folder is pending, and moves to the given --vms if its VM is not
among them (new vm and run id, written before any run). Nothing that has a folder is ever run again.

Exit status: 0 every run PASS, 1 a FAIL, 2 refused, 3 an INVALID and no FAIL, 4 slots still pending (resumable);
samestop test exits 1 when a class FAILed, even if a later one could not run (its batch line names what is pending).
An unexpected error never exits 1: before any run it is a refusal (2), once the batch has started it is 4.
The console (also appended to ARCHIVE/_batches/<batch>/batch.log) carries no clock value.
"""
import contextlib
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import threading
from pathlib import Path

import yaml

from . import TOOL, runner
from .casefile import CLASS_KEYS, CaseError, class_problems, load_case, select_classes
from .mapping import digest as mapping_digest
from .util import sha256_file

ROOT = runner.ROOT
BATCH_SCHEMA = "samestop.batch/1"
BATCH_ID_RE = re.compile(r"(det-[1-9][0-9]?|b[1-9][0-9]?|rt[1-9][0-9]?)")
VM_RE = re.compile(r"t[0-9]+")
BATCH_KEYS = ("schema", "batch", "purpose", "case", "git_commit", "git_dirty", "tool", "catalog_sha256",
              "mapping_sha256", "mapping_digest", "expected_sha256", "sessions", "classes", "count",
              "smaller_approved_by", "vms", "slots")
PROV_KEYS = BATCH_KEYS[4:12]
SLOT_KEYS = ("n", "class", "vm", "run_id")
SESSION_KEYS = ("sha256", "recording_id", "synthetic")
EXIT_PASS, EXIT_FAIL, EXIT_REFUSED, EXIT_INVALID, EXIT_INCOMPLETE = 0, 1, 2, 3, 4
EVIDENCE_COUNT = 20     # a b<n> batch is every class x 20 unless --smaller-approved-by names who approved less
DEFAULT_VMS = ("t1", "t2")
MAX_SLOTS = 999
HEX40, HEX64 = re.compile(r"[0-9a-f]{40}"), re.compile(r"[0-9a-f]{64}")
RESULTS = ("PASS", "FAIL", "INVALID")


class BatchRefusal(Exception):
    """samestop batch refuses: nothing ran (exit status 2)"""


def batch_kind(batch_id):
    """det-<n> -> "det", b<n> -> "b", rt<n> -> "rt" (n 1..99); anything else -> BatchRefusal"""
    if not isinstance(batch_id, str) or not BATCH_ID_RE.fullmatch(batch_id):
        raise BatchRefusal(f"batch id {batch_id!r} is not det-<n>, b<n> or rt<n> (n 1..99)")
    return "det" if batch_id.startswith("det-") else "b" if batch_id.startswith("b") else "rt"


def _id_number(name, kind):
    m = re.fullmatch({"det": r"det-([1-9][0-9]?)", "b": r"b([1-9][0-9]?)", "rt": r"rt([1-9][0-9]?)"}[kind], name)
    return int(m.group(1)) if m else 0


def next_batch_id(case_dir, kind):
    """1 + the highest id of that kind among the case's evidence folders and ARCHIVE/_batches (so the id of a deleted,
    gitignored folder never comes back)"""
    names = []
    for d in (Path(case_dir) / "evidence", runner.ARCHIVE / "_batches"):
        if d.is_dir():
            names += [p.name for p in d.iterdir()]
    n = max([_id_number(x, kind) for x in names] + [0]) + 1
    if n > 99:
        raise BatchRefusal(f"no {kind} batch id left (1..99 used)")
    return f"det-{n}" if kind == "det" else f"{kind}{n}"


def slot_run_id(batch_id, n, class_id, vm):
    """e.g. b1-007-rs-v1-k1500-t1"""
    return f"{batch_id}-{n:03d}-{class_id}-{vm}"


def plan_slots(classes, count, vms):
    """the pinned plan: slot n = r*C + c + 1 on vms[(r + c) mod len(vms)], ordered by n, every run_id None"""
    C = len(classes)
    return [{"n": r * C + c + 1, "class": classes[c]["id"], "vm": vms[(r + c) % len(vms)], "run_id": None}
            for r in range(count) for c in range(C)]


def _session_facts(path):
    rid = syn = None
    with open(path, encoding="utf-8") as f:
        for line in f:
            ev = json.loads(line)
            if ev.get("path") == "Robot.Replay.RecordingId" and rid is None:
                rid = ev.get("value")
            elif ev.get("path") == "Robot.Replay.Synthetic" and syn is None:
                syn = ev.get("value")
            if rid is not None and syn is not None:
                break
    return rid, syn


def provenance(case_dir, root=ROOT):
    """what batch.json records of what the batch runs on (contract 1.4), in BATCH_KEYS order; refuses a mapping that
    is not approved, or whose approval digest no longer matches the mapping or the catalog"""
    case_dir, root = Path(case_dir), Path(root)
    commit, dirty = runner.git_state(root)
    case = load_case(case_dir)
    mapping = case_dir / "mapping.approved.yaml"
    try:
        m = yaml.safe_load(mapping.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        raise BatchRefusal(f"{mapping.name} unreadable: {e}") from None
    approval = (m.get("approval") or {}) if isinstance(m, dict) else {}
    digest = approval.get("digest")
    if not digest:
        raise BatchRefusal(f"{mapping.name} has no approval.digest (the mapping is not approved)")
    catalog = root / "catalog" / "samestop-amr_v1.json"
    try:   # as samestop convert checks it: the approval still holds for this mapping and this catalog
        edited = mapping_digest(m) != digest
    except (KeyError, TypeError) as e:
        raise BatchRefusal(f"{mapping.name} unreadable: {type(e).__name__}: {e}") from None
    if edited:
        raise BatchRefusal(f"{mapping.name} was edited after approval (digest mismatch): re-approve")
    if sha256_file(catalog) != approval.get("catalog_sha256"):
        raise BatchRefusal(f"{catalog.name}: catalog changed since the mapping was approved: re-approve")
    sessions = {}
    for rec in case["sessions"]:
        path = case_dir / "sessions" / f"{rec}.jsonl"
        rid, syn = _session_facts(path)
        sessions[rec] = {"sha256": sha256_file(path), "recording_id": rid, "synthetic": syn}
    return {"git_commit": commit, "git_dirty": dirty, "tool": TOOL,
            "catalog_sha256": sha256_file(catalog),
            "mapping_sha256": sha256_file(mapping), "mapping_digest": digest,
            "expected_sha256": sha256_file(case_dir / "sessions" / "expected.json"), "sessions": sessions}


def _is_int(x):
    return isinstance(x, int) and not isinstance(x, bool)


def _class_problems(classes, sessions):
    p = []
    if not isinstance(classes, list) or not classes:
        return ["classes must be a non-empty list"]
    ids = []
    for i, c in enumerate(classes, 1):
        if not isinstance(c, dict) or list(c) != list(CLASS_KEYS):
            p.append(f"classes[{i}] keys must be exactly {', '.join(CLASS_KEYS)}")
            continue
        ok = (isinstance(c["id"], str) and isinstance(c["rec"], str) and c["rec"] in sessions
              and c["rule"] in ("v1", "v2") and _is_int(c["kill_at"]) and c["kill_at"] >= 1
              and (c["expect_stop"] is None or _is_int(c["expect_stop"]))
              and all(isinstance(c[k], str) and c[k] and "\n" not in c[k] for k in ("short", "label")))
        if not ok:
            p.append(f"classes[{i}] ({c.get('id')!r}) has a value of the wrong type or out of range")
        ids.append(c["id"])
    if len(set(ids)) != len(ids):
        p.append("a class id appears twice")
    return p


def validate_batch(obj, batch_dir=None):
    """batch.json's closed schema (contract 1.4) -> problems (empty: valid)"""
    if not isinstance(obj, dict):
        return ["batch.json is not an object"]
    if list(obj) != list(BATCH_KEYS):
        return [f"keys must be exactly {', '.join(BATCH_KEYS)} in this order"]
    p = []
    if obj["schema"] != BATCH_SCHEMA:
        p.append(f"schema must be {BATCH_SCHEMA}")
    b = obj["batch"]
    try:
        kind = batch_kind(b)
    except BatchRefusal as e:
        return p + [str(e)]
    if obj["purpose"] != ("evidence" if kind == "b" else "internal"):
        p.append(f"purpose of {b} must be {'evidence' if kind == 'b' else 'internal'}")
    if batch_dir is not None and Path(batch_dir).name != b:
        p.append(f"batch {b} is not the folder's name {Path(batch_dir).name}")
    if not isinstance(obj["case"], str) or not obj["case"]:
        p.append("case must be the case folder's name")
    if not isinstance(obj["git_commit"], str) or not HEX40.fullmatch(obj["git_commit"]):
        p.append("git_commit must be 40 lowercase hex digits")
    if not isinstance(obj["git_dirty"], bool):
        p.append("git_dirty must be true or false")
    if not isinstance(obj["tool"], str) or not obj["tool"]:
        p.append("tool must be a non-empty string")
    for k in ("catalog_sha256", "mapping_sha256", "mapping_digest", "expected_sha256"):
        if not isinstance(obj[k], str) or not HEX64.fullmatch(obj[k]):
            p.append(f"{k} must be 64 lowercase hex digits")
    sessions = obj["sessions"]
    if not isinstance(sessions, dict) or not sessions:
        p.append("sessions must be a non-empty object")
        sessions = {}
    for rec, s in sessions.items():
        if not isinstance(s, dict) or list(s) != list(SESSION_KEYS) or not isinstance(s["sha256"], str) \
                or not HEX64.fullmatch(s["sha256"]) or not isinstance(s["recording_id"], str) \
                or not isinstance(s["synthetic"], bool):
            p.append(f"sessions.{rec} must be {{sha256: 64 hex, recording_id: string, synthetic: bool}}")
    p += _class_problems(obj["classes"], sessions)
    count = obj["count"]
    if not _is_int(count) or not 1 <= count <= 99:
        p.append("count must be an integer 1..99")
    if obj["smaller_approved_by"] is not None and (not isinstance(obj["smaller_approved_by"], str)
                                                   or not obj["smaller_approved_by"].strip()):
        p.append("smaller_approved_by must be null or a name")
    vms = obj["vms"]
    if not isinstance(vms, list) or not vms or any(not isinstance(v, str) or not VM_RE.fullmatch(v) for v in vms) \
            or len(set(vms)) != len(vms):
        p.append("vms must be distinct VM names t<n>")
    if p:
        return p
    classes = obj["classes"]
    slots = obj["slots"]
    N = len(classes) * count
    if N > MAX_SLOTS:
        return [f"at most {MAX_SLOTS} slots"]
    if not isinstance(slots, list) or len(slots) != N:
        return [f"slots must hold {N} slots (classes x count)"]
    for i, s in enumerate(slots):
        if not isinstance(s, dict) or list(s) != list(SLOT_KEYS):
            p.append(f"slot {i + 1}: keys must be exactly {', '.join(SLOT_KEYS)}")
            continue
        want_class = classes[i % len(classes)]["id"]
        if s["n"] != i + 1 or s["class"] != want_class:
            p.append(f"slot {i + 1}: must be n {i + 1}, class {want_class} (the pinned plan)")
            continue
        if not isinstance(s["vm"], str) or not VM_RE.fullmatch(s["vm"]):
            p.append(f"slot {i + 1}: vm must be t<n>")
            continue
        if s["run_id"] is not None and s["run_id"] != slot_run_id(b, s["n"], s["class"], s["vm"]):
            p.append(f"slot {i + 1}: run_id must be null or {slot_run_id(b, s['n'], s['class'], s['vm'])}")
    return p


def write_json(path, obj):
    """UTF-8, LF, indent 1, ensure_ascii off, one final newline; through <path>.tmp and os.replace"""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(obj, indent=1, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def load_batch(batch_dir):
    """batch_dir/batch.json, valid (validate_batch) -> the object; else BatchRefusal"""
    path = Path(batch_dir) / "batch.json"
    if not path.is_file():
        raise BatchRefusal(f"{path} does not exist")
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise BatchRefusal(f"{path} unreadable: {e}") from None
    problems = validate_batch(obj, batch_dir)
    if problems:
        raise BatchRefusal(f"{path}: " + "; ".join(problems))
    return obj


def seal_facts(obj, slot):
    """the FACT_KEYS of a slot's run as batch.json records them (for runner.seal_interrupted)"""
    cls = next(c for c in obj["classes"] if c["id"] == slot["class"])
    rec = cls["rec"]
    facts = {k: None for k in runner.FACT_KEYS}
    facts.update(case=obj["case"], rec=rec, rule=cls["rule"], run_id=slot["run_id"], vm=slot["vm"], speed=1.0,
                 dev=False, kill_requested=cls["kill_at"], git_commit=obj["git_commit"], git_dirty=obj["git_dirty"],
                 tool=obj["tool"], catalog_sha256=obj["catalog_sha256"], mapping_sha256=obj["mapping_sha256"],
                 session_sha256=obj["sessions"][rec]["sha256"], playback_cmd=runner.playback_cmd(rec, 1.0),
                 sched_profile=runner.SCHED_PROFILE, observer_forbidden=True)
    return facts


def vm_problem(vm, target_factory=None):
    """Before a batch: the VM answers ssh and runs no samestop-sigtap (runner.refuse_observer, the one R33 probe)
    -> what is wrong, or None"""
    try:
        runner.refuse_observer((target_factory or runner.Target)(vm), vm)
    except runner.RunnerRefusal as e:
        return str(e)
    except (runner.RunnerError, OSError, subprocess.SubprocessError):
        return f"VM {vm} does not answer ssh"
    return None


@contextlib.contextmanager
def batch_lock(batch_id):
    """One samestop process per batch: an exclusive, non-blocking flock on ARCHIVE/_locks/batch-<id>.lock"""
    path = runner.ARCHIVE / "_locks" / f"batch-{batch_id}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BatchRefusal(f"batch {batch_id} is in use by another samestop process") from None
        yield
    finally:
        os.close(fd)


class _Console:
    """every line to the caller's out and, once the batch is accepted, to ARCHIVE/_batches/<id>/batch.log"""

    def __init__(self, out):
        self.out = out or (lambda s: print(s, flush=True))
        self.lock = threading.RLock()   # a signal handler may print while the main thread prints
        self.log = None

    def start_log(self, batch_id):
        self.log = runner.ARCHIVE / "_batches" / batch_id / "batch.log"
        self.log.parent.mkdir(parents=True, exist_ok=True)

    def __call__(self, line):
        with self.lock:
            self.out(line)
            if self.log is not None:
                try:
                    with open(self.log, "a", encoding="utf-8", newline="\n") as f:
                        f.write(line + "\n")
                except OSError as e:
                    print(f"samestop batch: {self.log} not written: {e}", file=sys.stderr)


def _verdict(folder):
    try:
        return json.loads((Path(folder) / "verdict.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _check_vms(vms):
    if not vms or any(not isinstance(v, str) or not VM_RE.fullmatch(v) for v in vms):
        raise BatchRefusal(f"--vms takes VM names t<n>, not {','.join(map(str, vms or []))!r}")
    if len(set(vms)) != len(vms):
        raise BatchRefusal("--vms names a VM twice")


def _preflight(stack, batch_id, case, classes, count, vms, smaller, resume, root, target_factory):
    """every check of a batch (contract 2.2) in its order; locks entered into stack; a new batch's batch.json written
    last -> the batch's state. Raises BatchRefusal, CaseError or runner.RunnerError (RunnerRefusal)."""
    kind = batch_kind(batch_id)
    if resume and (classes is not None or count is not None or smaller is not None):
        raise BatchRefusal("--resume takes no --classes, --count or --smaller-approved-by (batch.json holds the plan)")
    if not resume:
        classes = "all" if classes is None else classes
        count = EVIDENCE_COUNT if count is None else count
        vms = list(DEFAULT_VMS) if vms is None else list(vms)
        if not _is_int(count) or not 1 <= count <= 99:
            raise BatchRefusal(f"--count must be 1..99, not {count!r}")
    if vms is not None:
        _check_vms(vms)
    if smaller is not None and (kind != "b" or not str(smaller).strip()):
        raise BatchRefusal(f"--smaller-approved-by is only for a b<n> batch smaller than every class × {EVIDENCE_COUNT}")
    case_dir = runner.find_case(case, root)
    bdir = case_dir / "evidence" / batch_id
    if resume:
        old = load_batch(bdir)
        vms = list(old["vms"]) if vms is None else vms
    else:
        for p in (bdir, runner.ARCHIVE / "_batches" / batch_id):
            if p.exists():
                raise BatchRefusal(f"batch {batch_id} exists ({p}); batch ids are never reused: use "
                                   f"{next_batch_id(case_dir, kind)}")
    stack.enter_context(batch_lock(batch_id))
    for vm in vms:
        stack.enter_context(runner.vm_lock(vm))
    commit, dirty = runner.git_state(root)
    if commit is None:
        raise BatchRefusal(f"HEAD of {root} cannot be resolved")
    if kind != "rt" and dirty is not False:
        raise BatchRefusal("the working tree has uncommitted changes; det and b batches run on a committed tree")
    case_obj = load_case(case_dir)
    if resume:
        old = load_batch(bdir)   # again, now under the batch lock
        classes = ",".join(c["id"] for c in old["classes"])
    chosen = [{k: c[k] for k in CLASS_KEYS} for c in select_classes(case_obj, classes)]
    problems = class_problems(case_dir, chosen)
    if problems:
        raise BatchRefusal("; ".join(problems))
    prov = provenance(case_dir, root)
    if not resume:
        if kind == "b":
            full = len(chosen) == len(case_obj["classes"]) and count == EVIDENCE_COUNT
            if not full and smaller is None:
                raise BatchRefusal(f"an evidence batch is every class × {EVIDENCE_COUNT}; a smaller one needs "
                                   "--smaller-approved-by NAME")
            if full and smaller is not None:
                raise BatchRefusal("--smaller-approved-by is only for a b<n> batch smaller than every class × "
                                   f"{EVIDENCE_COUNT}")
        if len(chosen) * count > MAX_SLOTS:
            raise BatchRefusal(f"at most {MAX_SLOTS} runs in a batch")
    for vm in vms:
        problem = vm_problem(vm, target_factory)
        if problem:
            raise BatchRefusal(problem)
    if resume:
        diffs = []
        if old["git_commit"] != commit:
            diffs.append(f"HEAD {commit[:7]} is not batch.json's git_commit {old['git_commit'][:7]}")
        diffs += [f"{k} differs from batch.json" for k in PROV_KEYS[2:] if old[k] != prov[k]]
        if old["classes"] != chosen:
            diffs.append("the class list of case.yaml differs from batch.json")
        if diffs:
            raise BatchRefusal("resume refused: " + "; ".join(diffs))
        named = {s["run_id"] for s in old["slots"] if s["run_id"]}
        runs = bdir / "runs"
        stray = sorted(p.name for p in runs.iterdir() if p.name not in named) if runs.is_dir() else []
        if stray:
            raise BatchRefusal(f"runs/ holds folders that no slot names: {', '.join(stray)}")
        obj = old
    else:
        obj = {"schema": BATCH_SCHEMA, "batch": batch_id, "purpose": "evidence" if kind == "b" else "internal",
               "case": case_dir.name, **prov, "classes": chosen, "count": count, "smaller_approved_by": smaller,
               "vms": list(vms), "slots": plan_slots(chosen, count, list(vms))}
        problems = validate_batch(obj, bdir)
        if problems:
            raise BatchRefusal("; ".join(problems))
        bdir.mkdir(parents=True)
        write_json(bdir / "batch.json", obj)
    return {"kind": kind, "case_id": case_obj["id"], "bdir": bdir, "obj": obj, "vms": list(vms), "resume": resume}


def _execute(st, batch_id, root, run_fn, stop_event, handle_signals, say):
    from . import report
    obj, bdir, vms, kind = st["obj"], st["bdir"], st["vms"], st["kind"]
    runs_dir, N = bdir / "runs", len(obj["slots"])
    say.start_log(batch_id)

    def has_folder(s):
        return bool(s["run_id"]) and (runs_dir / s["run_id"]).is_dir()

    done0 = sum(1 for s in obj["slots"] if has_folder(s))
    say(f"batch {batch_id}: {N} runs planned ({len(obj['classes'])} classes × {obj['count']}) on {', '.join(vms)}; "
        f"{done0} done, {N - done0} pending")
    if st["resume"]:
        for s in obj["slots"]:
            if has_folder(s) and not (runs_dir / s["run_id"] / "verdict.json").exists():
                runner.seal_interrupted(runs_dir / s["run_id"], seal_facts(obj, s))
                say(f"batch {batch_id}: sealed {s['run_id']} as INVALID ({runner.SEAL_REASON})")
        moved = [s for s in obj["slots"] if not has_folder(s) and s["vm"] not in vms]
        for i, s in enumerate(moved):
            s["vm"] = vms[i % len(vms)]
            s["run_id"] = slot_run_id(batch_id, s["n"], s["class"], s["vm"])
        obj["vms"] = list(vms)
        write_json(bdir / "batch.json", obj)
    pending = [s for s in obj["slots"] if not has_folder(s)]
    stop_event = stop_event or threading.Event()
    json_lock = threading.Lock()
    classes = {c["id"]: c for c in obj["classes"]}
    run_fn = run_fn or runner.run

    def worker(vm, slots):
        for s in slots:
            if stop_event.is_set():
                return
            commit, dirty = runner.git_state(root)
            if commit != obj["git_commit"] or (kind != "rt" and dirty is not False):
                say(f"[{vm}] HEAD or working tree differs from batch.json (git_commit {obj['git_commit'][:7]}): "
                    f"stopping {vm}")
                return
            rid = slot_run_id(batch_id, s["n"], s["class"], vm)
            c = classes[s["class"]]
            head = f"[{vm}] {s['n']:03d}/{N:03d} {s['class']}"
            try:
                with json_lock:   # the slot's run id is in batch.json before its run starts
                    s["run_id"] = rid
                    write_json(bdir / "batch.json", obj)
                rec = run_fn(c["rec"], c["rule"], c["kill_at"], vm, 1.0, st["case_id"], batch_id, do_deploy=True,
                             dev=False, say=lambda x: say(f"[{vm}] {x}"), run_id=rid, root=root)
            except Exception as e:
                v = _verdict(runs_dir / rid)
                if v:
                    say(f"{head} {rid} {v.get('result')} {v.get('reason')}; stopping {vm}")
                else:
                    say(f"{head} not run: {type(e).__name__}: {e}; stopping {vm}")
                return
            say(f"{head} {rid} {rec['result']} {rec['reason']}")

    threads = [threading.Thread(target=worker, args=(vm, [s for s in pending if s["vm"] == vm]), daemon=True,
                                name=f"samestop-batch-{vm}") for vm in vms]
    old_handlers, signals = {}, []
    if handle_signals:
        def on_signal(signum, frame):
            signals.append(signum)
            if len(signals) > 1 and signum == signal.SIGINT:
                say(f"batch {batch_id}: interrupted again: exiting now; restart the batch VMs, then "
                    f"samestop batch {batch_id} --resume")
                os._exit(EXIT_INCOMPLETE)
            stop_event.set()
        for sig in (signal.SIGINT, signal.SIGTERM):
            old_handlers[sig] = signal.signal(sig, on_signal)
    try:
        for t in threads:
            t.start()
        announced = False
        while True:
            if stop_event.is_set() and not announced:
                say(f"batch {batch_id}: stop requested: no new runs; runs in progress finish "
                    "(Ctrl-C again to exit at once)")
                announced = True
            alive = [t for t in threads if t.is_alive()]
            if not alive:
                break
            alive[0].join(timeout=0.2)
    finally:
        for sig, h in old_handlers.items():
            signal.signal(sig, h)
    verdicts = [v for v in (_verdict(runs_dir / s["run_id"]) if s["run_id"] else None for s in obj["slots"]) if v]
    if any(has_folder(s) for s in obj["slots"]):
        try:
            summary = report.write_report(bdir)
            try:
                where = bdir.relative_to(root)
            except ValueError:
                where = bdir
            say(summary["headline"])
            say(f"written {where}/summary.json, summary.md")
        except report.ReportError as e:
            say(f"batch {batch_id}: report refused: {e}")
    n = {r: sum(1 for v in verdicts if v.get("result") == r) for r in RESULTS}
    left = N - len(verdicts)
    say(f"batch {batch_id}: {len(verdicts)}/{N} runs done · PASS {n['PASS']} · FAIL {n['FAIL']} · INVALID {n['INVALID']}"
        + (f" · {left} pending (resume: samestop batch {batch_id} --resume)" if left else ""))
    return EXIT_INCOMPLETE if left else EXIT_FAIL if n["FAIL"] else EXIT_INVALID if n["INVALID"] else EXIT_PASS


def run_batch(batch_id, case="SS-0001", classes=None, count=None, vms=None, smaller_approved_by=None, resume=False, *,
              root=ROOT, run_fn=None, target_factory=None, stop_event=None, handle_signals=False, out=None):
    """samestop batch (contract 2.2) -> exit status (EXIT_*)"""
    root = Path(root)
    say = _Console(out)
    with contextlib.ExitStack() as stack:
        try:
            st = _preflight(stack, batch_id, case, classes, count, vms, smaller_approved_by, resume, root,
                            target_factory)
        except (BatchRefusal, CaseError, runner.RunnerError) as e:
            print(f"samestop batch: REFUSED: {e}", file=sys.stderr)
            return EXIT_REFUSED
        except Exception as e:   # unexpected, but before any run: nothing started (never exit 1, FAIL)
            print(f"samestop batch: REFUSED: {type(e).__name__}: {e}", file=sys.stderr)
            return EXIT_REFUSED
        try:
            return _execute(st, batch_id, root, run_fn, stop_event, handle_signals, say)
        except Exception as e:   # unexpected, once the batch has started: not complete, resumable
            print(f"samestop batch: {type(e).__name__}: {e}; the batch is not complete "
                  f"(samestop batch {batch_id} --resume)", file=sys.stderr)
            return EXIT_INCOMPLETE


def run_test(case_dir, vm="t4", classes="all", *, root=ROOT, run_fn=None, target_factory=None, handle_signals=False,
             out=None):
    """samestop test (contract 2.4): every selected class once on one VM, as the batch rt<next> -> its exit status"""
    out = out or (lambda s: print(s, flush=True))
    root = Path(root)
    cd = Path(case_dir).resolve()
    try:
        if cd.parent != (root / "cases").resolve():
            raise BatchRefusal(f"{case_dir} is not a case folder under {root / 'cases'}")
        case = load_case(cd)
        if runner.find_case(case["id"], root).resolve() != cd:
            raise BatchRefusal(f"{case_dir} is not the folder of case {case['id']}")
        bid = next_batch_id(cd, "rt")
    except (BatchRefusal, CaseError, runner.RunnerError) as e:
        print(f"samestop test: REFUSED: {e}", file=sys.stderr)
        return EXIT_REFUSED
    except Exception as e:   # unexpected, but before any run (never exit 1, FAIL)
        print(f"samestop test: REFUSED: {type(e).__name__}: {e}", file=sys.stderr)
        return EXIT_REFUSED
    code = run_batch(bid, case["id"], classes, 1, [vm], root=root, run_fn=run_fn, target_factory=target_factory,
                     handle_signals=handle_signals, out=out)
    if code == EXIT_REFUSED:
        return code
    try:
        bdir = cd / "evidence" / bid
        obj = json.loads((bdir / "batch.json").read_text(encoding="utf-8"))
        n = {"PASS": 0, "FAIL": 0, "INVALID": 0, "not run": 0}
        for s in obj["slots"]:
            v = _verdict(bdir / "runs" / s["run_id"]) if s["run_id"] else None
            if v and v.get("result") in RESULTS:
                n[v["result"]] += 1
                out(f"{s['class']}  {v['result']}  {v['reason']}  -> "
                    f"{(bdir / 'runs' / s['run_id']).relative_to(root.resolve())}")
            else:
                n["not run"] += 1
                out(f"{s['class']}  not run")
        line = f"samestop test {case['id']}: {n['PASS']}/{len(obj['slots'])} expectations met"
        if n["PASS"] != len(obj["slots"]):
            line += (f" ({n['FAIL']} FAIL, {n['INVALID']} INVALID" + (f", {n['not run']} not run" if n["not run"] else "")
                     + ")")
        out(line)
    except Exception as e:   # the runs are over, their tally could not be read: not a FAIL (exit 4)
        print(f"samestop test: {type(e).__name__}: {e}; see evidence/{bid}/summary.md", file=sys.stderr)
        return EXIT_INCOMPLETE
    if code == EXIT_INCOMPLETE and n["FAIL"]:   # the field bug is back, whatever could not run after it
        return EXIT_FAIL
    return code


def cmd_batch(a):
    vms = None if a.vms is None else a.vms.split(",")
    try:
        code = run_batch(a.batch, a.case, a.classes, a.count, vms, a.smaller_approved_by, a.resume,
                         handle_signals=True)
    except Exception as e:   # never exit 1 (FAIL) on an unexpected error
        print(f"samestop batch: {type(e).__name__}: {e}", file=sys.stderr)
        code = EXIT_INCOMPLETE
    raise SystemExit(code)


def cmd_test(a):
    try:
        code = run_test(a.case_dir, a.vm, a.classes, handle_signals=True)
    except Exception as e:   # never exit 1 (FAIL) on an unexpected error
        print(f"samestop test: {type(e).__name__}: {e}", file=sys.stderr)
        code = EXIT_INCOMPLETE
    raise SystemExit(code)
