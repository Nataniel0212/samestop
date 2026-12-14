"""Host runner: one replay of a case recording on a QNX VM, collected into an evidence folder with its verdict.

  samestop run [--case SS-0001] --rec ramp_sag --rule v1 [--kill-at 1500] [--vm t4] [--batch dev|det-<n>] [--speed 1 --dev]
  samestop rejudge <run_dir> [<run_dir> ...]
  samestop rekey <run_dir> [<run_dir> ...]
  run(..., run_id=<batch>-<nnn>-<class id>-<vm>)   what samestop batch and samestop test call for each slot

samestop run takes --batch dev (the default) or det-<n>; b<n> and rt<n> belong to samestop batch and samestop test,
and a det-<n> folder that holds a batch.json belongs to samestop batch. A run id is never used twice: run() refuses,
before any ssh, a run id whose run folder or ARCHIVE/<run_id>/ exists. seal_interrupted gives a run folder that has no
verdict.json (the host stopped mid-run) its INVALID verdict (SEAL_REASON); samestop batch --resume calls it.

Sequence of a run (every target step over ssh as root on the VM):
  1. tools/deploy.sh <vm> copies what changed (every run; --no-deploy only with --dev); a changed SLM config or
     slm binary restarts the stack (samestop.ksh stop, start). Then the target hashes what it holds (openssl
     dgst -sha256 on the target) for every deployed program, samestop.xml, samestop.ksh, the catalog and the
     session: a file that differs from the host build refuses the run (recorded only, with --dev)
  2. samestop.ksh reset <run_id> <rule> (fresh QPP, shm block and logs), then samestopctl wait-ready <run_id> 20 <rule>
  3. slm_before.txt: slmctl listall -v (its stdout only; its stderr goes to ARCHIVE/<run_id>/collect.err)
  4. on -C 1 -p 20r samestopctl kill-at N, in the background; the replay starts only once its ARM line is in
     killat.log (no ARM, or a NOKILL line: the run ends here as INVALID, without a replay)
  5. the replay chain's scheduling (pidin) -> sched.txt "WHEN before" (stdout only; stderr to collect.err); then
     on -C 0 -p 10r playback-tool /tmp/samestop/sessions/<rec>.jsonl -i 127.0.0.1 -p 31415 -s 1
     (the exact command is recorded as playback_cmd)
  6. after the end and a pause: kill-at is stopped if it still waits; logs, the shm block, QPP signals, slm_after.txt,
     uname.txt and the scheduling again (sched.txt "WHEN after") are collected. The published collection files
     (sched.txt, slm_before.txt, slm_after.txt, uname.txt, status.json) hold each command's stdout only; its
     stderr is appended to the internal ARCHIVE/<run_id>/collect.err (keep_stderr). stoplogic.diag is copied to the
     internal archive ARCHIVE/<run_id>/ outside the repo. drive.log is collected straight into the archive, never
     into the run folder; a copy goes into the run folder only once verdict.drive_log_hold shows it safe to
     publish (one limiter process for the whole run, and drive.log in the one form a valid run gives it; rulings
     R22, R23, R25, R26, R27, R29). drive.log is read exactly as its bytes are (read_exact). A run that ends in a
     runner error publishes no drive.log, and the archived drive.log is never overwritten. limiter.diag and every
     *.err file of the target's log folder go to the archive only (R29 F5). Every collecting command only reads the
     target, and is tried once more if ssh could not connect (exit status 255; Target.read, R29 F6)
  7. verdict.judge on the collected files against the oracle -> verdict.json. An INVALID run (a runner error too)
     also gets ARCHIVE/<run_id>/invalid-detail.txt: what its published reason hides (which line or grammar rule
     failed, what reset or kill-at printed, the exception), for root cause only (R29 F5)

What verdict.json records of a file that is not published is a salted commitment, never a plain hash (ruling
R23): "sha256:" + SHA-256(salt || file bytes), with a 32-byte random salt made once per run and kept only in
ARCHIVE/<run_id>/salt.bin (diag_commitment; drive_log_commitment and withheld when drive.log is withheld).

Folder: cases/<case>/evidence/<batch>/runs/<run_id>/ with verdict.json, stoplogic.log, drive.log (unless
withheld), killat.log, limiter.log, sched.txt, slm_before.txt, slm_after.txt, status.json, uname.txt, and
stoplogic.diag (used by the verdict, gitignored: it is never published). Once the folder exists it always gets a
verdict.json, INVALID if the runner fails.

rejudge runs verdict.judge again on a run folder's collected files (a withheld drive.log from the archive) and
rewrites its verdict.json, recording the judging commit and the verdict it replaces. It refuses, leaving
verdict.json as it is, a run whose verdict.json records no diag_commitment (R29 F4), whose stoplogic.diag is in
neither the run folder nor the archive, whose salt is missing, whose diag or withheld drive.log does not match its
commitment, whose withheld drive.log is back in the run folder, or whose verdict.json still records a plain hash. A
run folder judged before R23 whose drive.log is not shown safe gets it withheld as a run would. A rejudge to
INVALID adds its detail to ARCHIVE/<run_id>/invalid-detail.txt, but only for a run folder of the repo's own evidence
tree (in_evidence_tree): a copy elsewhere (a temp copy) gets <run_id>.invalid-detail.txt next to it instead.

rekey replaces a plain hash that an older verdict.json records (diag_sha256, drive_log_sha256) by the salted
commitment of the archived file, once that file is shown to be the one the plain hash names; nothing else in
verdict.json changes.

R33: a run of any batch other than dev (observer_forbidden in verdict.json) checks the target for the observer
samestop-sigtap after the deploy and before its run folder exists (refuse_observer), and refuses to start while one
runs. Its sched.txt lists the observer's section in both samples, and the verdict makes the run INVALID if either
shows it running; a first sample that shows it is the one published, never replaced by an M4 second sample. A dev
run records the section and ignores it.

One samestop process per VM: samestop run holds vm_lock(<vm>) (an flock on ARCHIVE/_locks/<key>.lock) for the whole
run, and refuses if another process holds it. run() itself never locks. The key is the VM, however it is named: a
name as given, an IP address the name of the VM under VMROOT that has it (vm_lock_key).

Evidence runs replay at speed 1; another speed needs --dev. Exit status: 0 PASS, 1 FAIL, 2 usage or a refusal
before the run folder exists (RunnerRefusal: an observer in a batch run, the VM in use), 3 INVALID, 4 runner error
(no verdict reached; if a run folder exists its verdict.json says INVALID).
"""
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

from . import TOOL
from .oracle import expected as oracle_expected
from .util import sha256_file
from .verdict import KEYS, OBSERVERS, drive_log_hold, judge, observer_running, sched_sample_ok

ROOT = Path(__file__).resolve().parents[2]
TARGET = "/tmp/samestop"
SLM_INST = "/dev/slm-samestop"
REC_CODES = {"ramp_sag": "rs", "sustained_low": "sl"}
LOG_FILES = ("stoplogic.log", "stoplogic.diag", "drive.log", "killat.log", "limiter.log")
HELD_LOGS = ("drive.log",)  # R25: collected into ARCHIVE/<run_id>/; the run folder gets a copy only if publishable
# R29 F5: internal material collected into ARCHIVE/<run_id>/ only, for every run: these, every *.err file in the
# target's log folder, and invalid-detail.txt (what an INVALID verdict's reason hides)
INTERNAL_LOGS = ("limiter.diag",)
RE_ERR_FILE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*\.err")
INVALID_DETAIL = "invalid-detail.txt"
# the stderr of every collecting command whose stdout is published (keep_stderr): ARCHIVE/<run_id>/ only
COLLECT_ERR = "collect.err"
QPP_SIGNALS = ("Robot/Safety/StopSeq", "Robot/Safety/StopActive", "Robot/Safety/StopReason", "Robot/Replay/Seq",
               "Robot/Services/StopLogic/Generation", "Robot/Services/StopLogic/Pid")
RUN_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,31}")  # samestop.ksh reset and the shm block's run_id[32]
# what samestop run takes as --batch; b<n> and rt<n> are made by samestop batch and samestop test only
RUN_BATCH_RE = re.compile(r"dev|det-[1-9][0-9]?")
SEAL_REASON = "run interrupted on the host before its verdict was written"
SSH_KEY = os.environ.get("SSH_KEY", "/root/.ssh/id_ed25519")
VMROOT = os.environ.get("VMROOT", "/root/qnxvm")
SSH_OPTS = ["-i", SSH_KEY, "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
            "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=10", "-o", "BatchMode=yes"]
SSH_FAILED = 255   # ssh's own exit status when it could not connect (Target.read tries such a read once more)
EXIT_CODES = {"PASS": 0, "FAIL": 1, "INVALID": 3}
EXIT_USAGE, EXIT_RUNNER_ERROR = 2, 4
ARM_WAIT_S = 6.0
# internal archive of every run's stoplogic.diag (and a withheld drive.log, and the run's salt): outside the repo,
# never published
ARCHIVE = Path(os.environ.get("SAMESTOP_ARCHIVE", "/root/samestop-archive"))
SALT_FILE, SALT_BYTES = "salt.bin", 32
# programs deploy.sh puts in /tmp/samestop/bin that a run uses (their sha256 on the target is recorded)
DEPLOYED_BINS = ("samestop-stoplogic", "samestop-drive", "samestop-limiter", "samestopctl", "qpp", "playback-connector",
                 "playback-tool")
# the replay chain whose scheduling is sampled into sched.txt (pidin: pid tid name prio, runmask; no times)
CHAIN = ("qpp", "playback-connector", "samestop-drive", "samestop-limiter", "samestop-stoplogic")
# R33: the read refuse_observer makes to see whether the observer samestop-sigtap runs (verdict.OBSERVERS);
# verdict.observer_running decides from its answer (a listed thread means it runs)
OBSERVER_CMD = 'pidin -p samestop-sigtap -F "%a %b %N %p %i"'
# one sample: a NAME section per process of the chain, then the observer's section last
SCHED_CMD = "; ".join(f'echo "NAME {n}"; pidin -p {n} -F "%a %b %N %p %i"' for n in CHAIN + OBSERVERS)
# the scheduling profile new runs record (verdict.SCHED_PROFILES): 1 = the chain without the limiter (runs before it,
# which carry no sched_profile), 2 = with samestop-limiter at 35f and the drive's 9r publish thread
SCHED_PROFILE = 2
# facts of a run that the verdict depends on or records; rejudge carries them over from the verdict it replaces
FACT_KEYS = ("case", "rec", "rule", "run_id", "vm", "speed", "dev", "kill_requested", "playback_rc",
             "session_last_seq", "playback_cmd", "git_commit", "git_dirty", "tool", "catalog_sha256",
             "mapping_sha256", "session_sha256", "target_sha256", "target_matches_host", "diag_commitment",
             "sched_profile", "observer_forbidden")
# R22/R23: a withheld drive.log is in ARCHIVE/<run_id>/drive.log, not in the run folder; these keys are in
# verdict.json only then
WITHHELD_KEYS = ("drive_log_commitment", "withheld")
# plain hashes older verdicts record of unpublished files -> (their commitment key, the archived file); rekey
PLAIN_KEYS = {"diag_sha256": ("diag_commitment", "stoplogic.diag"),
              "drive_log_sha256": ("drive_log_commitment", "drive.log")}


class RunnerError(Exception):
    """The runner could not do its job (VM, deploy, ssh, files): exit status 4, never a verdict of its own."""


class RunnerRefusal(RunnerError):
    """The run was refused before its run folder exists (an observer on the VM in a batch run, the VM in use by
    another samestop process): exit status 2."""


IP_RE = re.compile(r"\d+\.\d+\.\d+\.\d+")


def child_run(argv, **kw):
    """subprocess.run with the child in a session of its own: a terminal Ctrl-C or a signal sent to samestop's process
    group reaches only the samestop process (samestop batch lets the runs in progress finish), never ssh, git or the
    deploy script in the middle of their command"""
    return subprocess.run(argv, start_new_session=True, **kw)


def vm_ip(name):
    """the IP address of VM <name> (VMROOT/<name>) from the VM helper, which reads the DHCP leases; nothing on the
    VM is touched. None found -> RunnerError"""
    r = child_run(["bash", f"{VMROOT}/tools/vm.sh", "ip"], env={**os.environ, "VMDIR": f"{VMROOT}/{name}"},
                  capture_output=True, text=True, timeout=60)
    m = IP_RE.search(r.stdout)
    if not m:
        raise RunnerError(f"no IP address for VM {name}: {r.stdout.strip()} {r.stderr.strip()}")
    return m.group(0)


def vm_lock_key(vm):
    """the VM a --vm value names, for vm_lock: a name as given; an IP address -> the name of the tN folder under
    VMROOT whose VM has that address (a VM without one is skipped), else the address itself"""
    if not IP_RE.fullmatch(vm):
        return vm
    root = Path(VMROOT)
    names = sorted(p.name for p in root.iterdir() if p.is_dir() and re.fullmatch(r"t\d+", p.name)) \
        if root.is_dir() else []
    for name in names:
        try:
            if vm_ip(name) == vm:
                return name
        except (RunnerError, OSError, subprocess.SubprocessError):
            continue
    return vm


@contextlib.contextmanager
def vm_lock(vm):
    """One samestop process per VM: an exclusive, non-blocking flock on ARCHIVE/_locks/<key>.lock (folders made),
    held until the block ends; key = vm_lock_key(vm), so a VM named by its IP address takes the same lock as by its
    name. Busy -> RunnerRefusal. samestop run holds it for the whole run; run() never locks."""
    key = vm_lock_key(vm)
    path = ARCHIVE / "_locks" / f"{key}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            name = vm if key == vm else f"{vm} ({key})"
            raise RunnerRefusal(f"VM {name} is in use by another samestop process") from None
        yield
    finally:
        os.close(fd)


def refuse_observer(t, vm):
    """R33, before a batch run (or a batch) starts on a VM: one read of OBSERVER_CMD on the target, which changes
    nothing there. ssh failed or timed out -> RunnerError("cannot check <vm> for samestop-sigtap"); a samestop-sigtap
    thread listed (verdict.observer_running) -> RunnerRefusal. Returns None when no observer runs."""
    rc, out, _ = t.read(OBSERVER_CMD)
    if rc in (None, SSH_FAILED):
        raise RunnerError(f"cannot check {vm} for samestop-sigtap")
    if observer_running(out):
        raise RunnerRefusal(f"samestop-sigtap is running on {vm}; batch runs refuse an observer (R33)")


def make_run_id(rec, rule, kill_at, vm, when=None):
    """e.g. rs-v1-k1500-t4-20261211T093012 (UTC); at most 31 characters of A-Z a-z 0-9 . _ -"""
    when = when or datetime.datetime.now(datetime.timezone.utc)
    vm_tag = vm if re.fullmatch(r"t\d+", vm) else "vm"
    kill = f"k{kill_at}" if kill_at else "nokill"
    rid = f"{REC_CODES.get(rec, rec)}-{rule}-{kill}-{vm_tag}-{when:%Y%m%dT%H%M%S}"
    if not RUN_ID_RE.fullmatch(rid):
        raise ValueError(f"run id {rid!r} is not 1-31 characters of A-Z a-z 0-9 . _ -")
    return rid


def find_case(case, root=ROOT):
    """cases/<case> or the one cases/<case>-* folder"""
    base = Path(root) / "cases"
    hits = [p for p in base.iterdir() if p.is_dir() and (p.name == case or p.name.startswith(case + "-"))]
    if len(hits) != 1:
        raise RunnerError(f"case {case!r}: {len(hits)} matching folders under {base}")
    return hits[0]


def session_extent(jsonl):
    """-> (last Replay.Seq, last ts) of a session file; ts is the recorded time stamp"""
    last_seq = last_ts = 0
    for line in open(jsonl, encoding="utf-8"):
        ev = json.loads(line)
        last_ts = max(last_ts, int(ev["ts"]))
        if ev["path"] == "Robot.Replay.Seq":
            last_seq = max(last_seq, int(ev["value"]))
    return last_seq, last_ts


def git_state(root=ROOT):
    """-> (HEAD, dirty): dirty = a tracked file outside the evidence folders differs from HEAD (code, sessions,
    target sources). Evidence folders do not count: rejudging rewrites their verdict.json files."""
    def git(*args):
        r = child_run(["git", "-C", str(root), *args], capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else None
    status = git("status", "--porcelain", "--untracked-files=no", "--", ".", ":(exclude,glob)cases/*/evidence/**")
    return git("rev-parse", "HEAD"), (None if status is None else bool(status))


class Target:
    """ssh access to one QNX VM (tN through the VM helper, or an IP address)"""

    def __init__(self, vm):
        self.vm = vm
        self.ip = vm if IP_RE.fullmatch(vm) else vm_ip(vm)

    def sh(self, cmd, timeout=60):
        """-> (exit status, stdout, stderr); exit status None if ssh timed out. Never tried again: cmd may change the
        target (reset, kill-at, the replay)."""
        try:
            r = child_run(["ssh", *SSH_OPTS, f"root@{self.ip}", cmd], stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return None, "", "timeout"
        return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")

    def read(self, cmd, timeout=60):
        """sh for a command that only reads the target (cat, ls, status, pidin, ...): if ssh could not connect (exit
        status SSH_FAILED), it is tried once more; the second answer stands (R29 F6)"""
        rc, out, err = self.sh(cmd, timeout)
        if rc == SSH_FAILED:
            rc, out, err = self.sh(cmd, timeout)
        return rc, out, err

    def cat(self, path):
        rc, out, _ = self.read(f"cat {path}")
        return out if rc == 0 else None


def target_files(root, case_name, rec):
    """path under /tmp/samestop on the target -> the host file tools/deploy.sh copies there"""
    root = Path(root)
    files = {f"bin/{b}": root / "build" / "qnx" / "bin" / b for b in DEPLOYED_BINS}
    files.update({"conf/samestop.xml": root / "target" / "etc" / "samestop.xml",
                  "samestop.ksh": root / "target" / "etc" / "samestop.ksh",
                  "conf/samestop-amr_v1.json": root / "catalog" / "samestop-amr_v1.json",
                  f"sessions/{rec}.jsonl": root / "cases" / case_name / "sessions" / f"{rec}.jsonl"})
    return files


def target_sha256(t, rels):
    """sha256 of each file as the target holds it, computed on the target -> {rel: hex, or None if unreadable}"""
    rc, out, err = t.sh("openssl dgst -sha256 -r " + " ".join(f"{TARGET}/{rel}" for rel in rels), timeout=120)
    got = {}
    for line in out.splitlines():
        m = re.fullmatch(r"([0-9a-f]{64}) \*?(\S+)", line.strip())
        if m and m.group(2).startswith(TARGET + "/"):
            got[m.group(2)[len(TARGET) + 1:]] = m.group(1)
    return {rel: got.get(rel) for rel in rels}


def playback_cmd(rec, speed):
    """the exact replay command (recorded in verdict.json as playback_cmd)"""
    return (f"on -C 0 -p 10r {TARGET}/bin/playback-tool {TARGET}/sessions/{rec}.jsonl -i 127.0.0.1 -p 31415 "
            f"-s {speed:g}")


def keep_stderr(run_id, what, rc, err):
    """the stderr of a collecting command whose stdout is published -> appended to ARCHIVE/<run_id>/collect.err
    (internal, never the run folder) as "== <what> (exit status <rc>)" and the text, when it holds anything.
    Never raises."""
    if not err or not err.strip():
        return
    try:
        path = ARCHIVE / str(run_id) / COLLECT_ERR
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write(f"== {what} (exit status {rc})\n{err}\n")
    except Exception as e:
        print(f"samestop: {COLLECT_ERR} for {run_id} not written: {type(e).__name__}: {e}", file=sys.stderr)


def observer_in_sample(text):
    """R33: True if a scheduling sample's observer section (NAME <observer>, last in SCHED_CMD) lists a thread"""
    for o in OBSERVERS:
        _, found, rest = (text or "").partition(f"NAME {o}\n")
        if found and observer_running(rest.split("\nNAME ", 1)[0]):
            return True
    return False


def sched_sample(t, when, run_id, observer_forbidden=False):
    """the replay chain's scheduling now -> one WHEN section of sched.txt (stdout only; stderr to keep_stderr).
    M4: if the sample shows the chain off its scheduling (verdict.sched_sample_ok with SCHED_PROFILE), it is kept in
    ARCHIVE/<run_id>/sched-first-<when>.txt and a second sample is taken and returned, whatever it shows; never a
    third. R33: in a batch run (observer_forbidden) a first sample that lists an observer thread is returned as it
    is, never replaced, so the verdict judges it. sched.txt keeps one WHEN section per sample point either way."""
    def sample():
        rc, s, err = t.read(SCHED_CMD)
        keep_stderr(run_id, f"sched.txt {when}", rc, err)
        return f"WHEN {when}\n" + s
    text = sample()
    if sched_sample_ok(text, SCHED_PROFILE) or (observer_forbidden and observer_in_sample(text)):
        return text
    first = ARCHIVE / str(run_id) / f"sched-first-{when}.txt"
    first.parent.mkdir(parents=True, exist_ok=True)
    write(first, text)
    return sample()


def run_salt(run_id, create=False):
    """the run's salt: SALT_BYTES random bytes, made once per run and kept only in ARCHIVE/<run_id>/salt.bin.
    create: make it if the run has none yet; otherwise a missing salt refuses (RunnerError)."""
    path = ARCHIVE / str(run_id) / SALT_FILE
    if not path.is_file():
        if not create:
            raise RunnerError(f"{run_id}: no salt in {path.parent}; its commitments cannot be checked")
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "wb") as f:
                f.write(os.urandom(SALT_BYTES))
    salt = path.read_bytes()
    if len(salt) != SALT_BYTES:
        raise RunnerError(f"{path} is not a {SALT_BYTES}-byte salt")
    return salt


def commitment(salt, path):
    """R23: what verdict.json records of a file that is not published: "sha256:" + SHA-256(salt || file bytes)"""
    return "sha256:" + hashlib.sha256(salt + Path(path).read_bytes()).hexdigest()


def archive_copy(out, run_id, name, salt):
    """out/name -> ARCHIVE/<run_id>/name (outside the repo); -> the copy's commitment"""
    src, dst = Path(out) / name, ARCHIVE / str(run_id) / name
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    if dst.read_bytes() != src.read_bytes():
        raise RunnerError(f"archived copy {dst} differs from {src}")
    return commitment(salt, dst)


def archive_diag(out, run_id, salt):
    """stoplogic.diag -> the archive; its commitment, or None if not collected"""
    return archive_copy(out, run_id, "stoplogic.diag", salt) if (Path(out) / "stoplogic.diag").is_file() else None


def withhold_drive_log(out, facts, salt, why):
    """R22/R23/R26: drive.log out of the run folder, kept in the archive; facts record drive_log_commitment (to the
    archived file) and withheld ("drive.log: <why>"). An archived drive.log (collect's original) is never
    overwritten: the run folder's copy is only removed. A drive.log that is only in the run folder is archived
    first. Nothing to do if drive.log is not in the run folder."""
    src = Path(out) / "drive.log"
    if not src.is_file():
        return
    run_id = str(facts.get("run_id") or Path(out).name)
    held = ARCHIVE / run_id / "drive.log"
    if not held.is_file():
        archive_copy(out, run_id, "drive.log", salt)
    facts["drive_log_commitment"] = commitment(salt, held)
    src.unlink()
    facts["withheld"] = [f"drive.log: {why}"]


def publish_drive_log(out, run_id):
    """R25: the archived drive.log -> a copy in the run folder (only once drive_log_hold returned None)"""
    held = ARCHIVE / str(run_id) / "drive.log"
    if not held.is_file():
        return
    dst = Path(out) / "drive.log"
    shutil.copyfile(held, dst)
    if dst.read_bytes() != held.read_bytes():
        raise RunnerError(f"published copy {dst} differs from {held}")


def withhold_after_error(out, facts):
    """R23/R25/R26: a run that ends in a runner error publishes no drive.log. A copy in the run folder (published, or
    half-written by a failed publish) is removed; the archived original is never overwritten, and verdict.json
    records it as withheld with its commitment. If no commitment can be made, the copy is still removed (and if the
    archive holds no drive.log either, it is recorded as not archived). Never raises."""
    run_id = str(facts.get("run_id") or Path(out).name)
    published, held = Path(out) / "drive.log", ARCHIVE / run_id / "drive.log"
    try:
        if published.is_file():
            withhold_drive_log(out, facts, run_salt(run_id, create=True), "runner error")
        elif held.is_file() and facts.get("withheld") is None:
            facts.update(drive_log_commitment=commitment(run_salt(run_id, create=True), held),
                         withheld=["drive.log: runner error"])
    except Exception:
        try:
            published.unlink(missing_ok=True)
        except OSError:
            pass
        if held.is_file():
            facts.update(drive_log_commitment=None, withheld=["drive.log: runner error"])
        else:
            facts.update(drive_log_commitment=None, withheld=["drive.log: runner error (not archived)"])


def deploy(vm, t, say, root=ROOT):
    r = child_run(["bash", str(Path(root) / "tools" / "deploy.sh"), vm], capture_output=True, text=True,
                  timeout=600)
    if r.returncode != 0:
        raise RunnerError(f"deploy failed:\n{r.stdout}{r.stderr}")
    updated = re.findall(r"^\s*updated\s+(\S+)\s*$", r.stdout, re.M)
    say(f"deploy: {len(updated)} file(s) updated" + (f" ({', '.join(updated)})" if updated else ""))
    if any(u in ("conf/samestop.xml", "bin/slm") for u in updated):
        say("deploy: SLM configuration or slm changed: restarting the stack")
        for step in ("stop", "start"):
            rc, out, err = t.sh(f"ksh {TARGET}/samestop.ksh {step}", timeout=120)
            if rc != 0:
                raise RunnerError(f"samestop.ksh {step} failed:\n{out}{err}")


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def collect_internal(t, run_id):
    """R29 F5: the run's internal material on the target -> ARCHIVE/<run_id>/ only (never the run folder, never
    verdict.json): INTERNAL_LOGS and every *.err file in /tmp/samestop/logs (the services' stderr files, which
    samestop.ksh reset starts anew for each run). A file that is not there is not an error."""
    rc, s, _ = t.read(f"ls {TARGET}/logs")
    names = list(INTERNAL_LOGS)
    if rc == 0:
        names += sorted({n for n in s.split() if RE_ERR_FILE.fullmatch(n)} - set(names))
    for name in names:
        text = t.cat(f"{TARGET}/logs/{name}")
        if text is not None:
            (ARCHIVE / run_id).mkdir(parents=True, exist_ok=True)
            write(ARCHIVE / run_id / name, text)


def collect(t, out, run_id, sched_before="", observer_forbidden=False):
    """logs, shm block, QPP signals and the replay chain's scheduling after the run -> files in out; HELD_LOGS go to
    ARCHIVE/<run_id>/ instead, never into the run folder (R25), and so does the internal material (collect_internal).
    Every command only reads the target: ssh is tried once more if it could not connect (Target.read)."""
    for name in LOG_FILES:
        text = t.cat(f"{TARGET}/logs/{name}")
        if text is None:
            continue
        if name in HELD_LOGS:
            (ARCHIVE / run_id).mkdir(parents=True, exist_ok=True)
            write(ARCHIVE / run_id / name, text)
        else:
            write(out / name, text)
    collect_internal(t, run_id)
    rc, s, err = t.read(f"{TARGET}/bin/samestopctl status")
    keep_stderr(run_id, "status.json shm", rc, err)
    try:
        shm = json.loads(s)
    except ValueError:
        shm = {"shm": "unreadable", "error": s.strip()}
    q = {}
    rc, s, err = t.read("; ".join(f"v=$({TARGET}/bin/samestopctl get {p} 2>/dev/null) && echo \"{p} $v\" || echo {p}"
                                  for p in QPP_SIGNALS))
    keep_stderr(run_id, "status.json qpp", rc, err)
    for line in s.splitlines():
        path, _, val = line.partition(" ")
        if path in QPP_SIGNALS:
            q[path] = val.strip() if val.strip() else None
    write(out / "status.json", json.dumps({"shm": shm, "qpp": q}, indent=1) + "\n")
    rc, s, err = t.read(f"{TARGET}/bin/slmctl -n {SLM_INST} 'listall -v'")
    keep_stderr(run_id, "slm_after.txt", rc, err)
    write(out / "slm_after.txt", s)
    rc, s, err = t.read("uname -a")
    keep_stderr(run_id, "uname.txt", rc, err)
    write(out / "uname.txt", s)
    write(out / "sched.txt", sched_before + sched_sample(t, "after", run_id, observer_forbidden))


def read_exact(path):
    """a collected file's text exactly as its bytes are: no newline translation, so a CR stays in it (R27: it fails
    the drive.log grammar); bytes that are no UTF-8 become U+FFFD, as collect decodes what the target prints"""
    return Path(path).read_bytes().decode("utf-8", "replace")


def _read_log(path):
    """a collected log's text, None if it is not there; HELD_LOGS (drive.log) exactly as its bytes are (read_exact)"""
    if not path.is_file():
        return None
    return read_exact(path) if path.name in HELD_LOGS else path.read_text(encoding="utf-8")


def load_logs(out, facts):
    """The inputs of verdict.judge, from a run folder's files and the run's facts (the same for run and rejudge)"""
    out = Path(out)
    logs = {name: _read_log(out / name) for name in LOG_FILES + ("sched.txt",)}
    status = json.loads((out / "status.json").read_text(encoding="utf-8")) if (out / "status.json").is_file() else {}
    logs.update(shm=status.get("shm"), qpp=status.get("qpp"), run_id=facts["run_id"],
                playback_rc=facts.get("playback_rc"), session_last_seq=facts.get("session_last_seq"),
                sched_profile=facts.get("sched_profile"), observer_forbidden=facts.get("observer_forbidden"))
    return logs


def invalid_verdict(exp, rule, kill_at, reason):
    v = {k: None for k in KEYS}
    v.update(result="INVALID", reason=reason, expected=exp[rule], kill_requested=kill_at or None, generations=[])
    return v


def write_invalid_detail(run_id, record, notes, append=False, path=None):
    """R29 F5: what an INVALID verdict's published reason hides (which line, which rule, the exception) ->
    ARCHIVE/<run_id>/invalid-detail.txt (or path), for root cause only: never the run folder, never verdict.json.
    append: add a block (rejudge) instead of writing the file anew. Never raises."""
    lines = [f"run {run_id}", f"result {record.get('result')}", f"reason {record.get('reason')}",
             f"withheld {record.get('withheld')}" if record.get("withheld") else None, *notes]
    try:
        path = Path(path) if path is not None else ARCHIVE / str(run_id) / INVALID_DETAIL
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a" if append else "w", encoding="utf-8", newline="\n") as f:
            f.write("".join(f"{line.rstrip()}\n" for line in lines if line) + ("\n" if append else ""))
    except OSError as e:
        print(f"samestop: {INVALID_DETAIL} for {run_id} not written: {e}", file=sys.stderr)


def write_verdict(out, v, facts, extra=None, root=ROOT):
    """verdict.json: result and reason, the run's facts, the judge's keys, provenance, the judging commit"""
    judge_commit, judge_dirty = git_state(root)
    record = {"result": v["result"], "reason": v["reason"]}
    record.update({k: facts.get(k) for k in ("case", "rec", "rule", "run_id", "vm", "speed", "dev")})
    record.update({k: v[k] for k in KEYS if k not in record})
    record.update({k: facts.get(k) for k in FACT_KEYS if k not in record})
    record.update({k: facts[k] for k in WITHHELD_KEYS if facts.get(k) is not None})
    record.update(judge_commit=judge_commit, judge_dirty=judge_dirty)
    record.update(extra or {})
    write(Path(out) / "verdict.json", json.dumps(record, indent=1) + "\n")
    return record


def refuse_used_run_id(case_dir, batch, run_id):
    """Run ids are never reused: RunnerRefusal if the run folder or ARCHIVE/<run_id>/ exists"""
    for path in (ARCHIVE / run_id, Path(case_dir) / "evidence" / batch / "runs" / run_id):
        if path.exists():
            raise RunnerRefusal(f"run id {run_id} already used: {path} exists (run ids are never reused)")


def run_batch_problem(batch, case="SS-0001", root=ROOT):
    """What is wrong with a --batch of samestop run, or None: it takes dev or det-<n>, and not a det-<n> folder that
    samestop batch made (it holds batch.json)"""
    if RUN_BATCH_RE.fullmatch(batch):
        if batch == "dev":
            return None
        try:
            case_dir = find_case(case, root)
        except (RunnerError, OSError):
            return None   # run() reports a missing case
        if (case_dir / "evidence" / batch / "batch.json").exists():
            return f"evidence/{batch} belongs to samestop batch; use a new det id"
        return None
    if re.fullmatch(r"b[1-9][0-9]?", batch):
        return f"{batch} is an evidence batch: use samestop batch"
    if re.fullmatch(r"rt[1-9][0-9]?", batch):
        return f"{batch} belongs to a regression test: use samestop test"
    return "--batch takes dev or det-<n>"


def seal_interrupted(out, facts):
    """A run folder without verdict.json (the host stopped before the run's verdict was written) -> its INVALID
    verdict with SEAL_REASON, written as a runner error's would be (drive.log withheld, invalid-detail.txt in the
    archive). facts: the run's FACT_KEYS (samestop batch takes them from batch.json). -> the verdict record"""
    out = Path(out)
    if (out / "verdict.json").exists():
        raise RunnerError(f"{out.name} already has a verdict; nothing to seal")
    facts = dict(facts)
    exp = oracle_expected(str(out.parents[3] / "sessions" / f"{facts['rec']}.jsonl"))
    withhold_after_error(out, facts)
    record = write_verdict(out, invalid_verdict(exp, facts["rule"], facts["kill_requested"], SEAL_REASON), facts,
                           root=out.parents[5])
    write_invalid_detail(facts["run_id"], record,
                         ["sealed by samestop batch --resume: the run folder had no verdict.json"])
    return record


def run(rec, rule, kill_at=None, vm="t4", speed=1.0, case="SS-0001", batch="dev", do_deploy=True, dev=False,
        say=print, root=ROOT, target=None, run_id=None):
    """One replay on the VM -> the verdict record (also written to verdict.json in the run folder). run_id: the
    batch run id samestop batch gives (None: make_run_id)"""
    if run_id is not None and not RUN_ID_RE.fullmatch(str(run_id)):
        raise ValueError(f"run id {run_id!r} is not 1-31 characters of A-Z a-z 0-9 . _ -")
    if speed != 1.0 and not dev:
        raise ValueError("evidence runs replay at speed 1; another speed needs --dev")
    if not do_deploy and not dev:
        raise ValueError("evidence runs deploy first; --no-deploy needs --dev")
    case_dir = find_case(case, root)
    if run_id is not None:   # before the VM is touched
        refuse_used_run_id(case_dir, batch, run_id)
    session = case_dir / "sessions" / f"{rec}.jsonl"
    exp = oracle_expected(str(session))
    last_seq, last_ts = session_extent(session)
    t = target or Target(vm)
    if do_deploy:
        deploy(vm, t, say, root)
    files = target_files(root, case_dir.name, rec)
    on_target = target_sha256(t, list(files))
    stale = [rel for rel, host in files.items()
             if on_target[rel] is None or not Path(host).is_file() or on_target[rel] != sha256_file(host)]
    if stale and not dev:
        raise RunnerError("the target does not hold the host build: " + ", ".join(stale))
    if stale:
        say("dev run: the target differs from the host build in " + ", ".join(stale))
    commit, dirty = git_state(root)
    if commit is None or dirty is None:   # before anything is written: a verdict never records an unknown commit
        raise RunnerError(f"cannot read the git state of {root} (HEAD {commit}, dirty {dirty})")
    if batch != "dev":   # R33: a batch run refuses to start while an observer runs on the VM
        refuse_observer(t, vm)
    if run_id is None:
        run_id = make_run_id(rec, rule, kill_at, vm)
        refuse_used_run_id(case_dir, batch, run_id)
    facts = {"case": case_dir.name, "rec": rec, "rule": rule, "run_id": run_id, "vm": vm, "speed": speed, "dev": dev,
             "kill_requested": kill_at or None, "playback_rc": None, "session_last_seq": last_seq,
             "playback_cmd": playback_cmd(rec, speed), "git_commit": commit, "git_dirty": dirty, "tool": TOOL,
             "catalog_sha256": sha256_file(Path(root) / "catalog" / "samestop-amr_v1.json"),
             "mapping_sha256": sha256_file(case_dir / "mapping.approved.yaml"), "session_sha256": sha256_file(session),
             "target_sha256": on_target, "target_matches_host": not stale, "diag_commitment": None,
             "sched_profile": SCHED_PROFILE, "observer_forbidden": batch != "dev"}
    out = case_dir / "evidence" / batch / "runs" / run_id
    out.mkdir(parents=True, exist_ok=False)
    say(f"run {run_id}: {rec} rule {rule}, kill at {kill_at or 'none'}, VM {vm}, speed {speed:g}")
    try:
        record = _run_steps(t, out, facts, exp, last_ts, say, root)
    except BaseException as e:  # every run folder gets a verdict, also when the runner fails
        trace = traceback.format_exc()
        traceback.print_exc(file=sys.stderr)
        withhold_after_error(out, facts)
        record = write_verdict(out, invalid_verdict(exp, rule, kill_at, f"runner error ({type(e).__name__})"), facts,
                               root=root)
        write_invalid_detail(run_id, record, ["runner error:", trace])
        say(f"verdict INVALID: runner error ({type(e).__name__})  ->  {out}")
        if isinstance(e, (KeyboardInterrupt, SystemExit)):
            raise
        try:   # R29 F5: the internal material, as far as the target still answers
            collect_internal(t, run_id)
        except Exception as ce:
            print(f"samestop: internal files of {run_id} not collected: {type(ce).__name__}: {ce}", file=sys.stderr)
        raise RunnerError(f"run {run_id}: {type(e).__name__}: {e}") from e
    say(f"verdict {record['result']}: {record['reason']}  ->  {out}")
    return record


def _run_steps(t, out, facts, exp, last_ts, say, root):
    run_id, rule, rec, kill_at, speed = facts["run_id"], facts["rule"], facts["rec"], facts["kill_requested"], facts["speed"]
    notes = []   # R29 F5: what a published INVALID reason hides, for ARCHIVE/<run_id>/invalid-detail.txt only
    rc, s, err = t.sh(f"ksh {TARGET}/samestop.ksh reset {run_id} {rule}", timeout=180)
    step = "reset"
    if rc == 0:
        step = "wait-ready"
        rc, s, err = t.sh(f"{TARGET}/bin/samestopctl wait-ready {run_id} 20 {rule}", timeout=60)
    abort = None if rc == 0 else "stack not ready for the run (reset or wait-ready failed)"
    if abort is not None:
        notes += [f"{step} exit status {rc}:", (s + err).strip()]
    say(f"reset: {(s + err).strip().splitlines()[-1] if (s + err).strip() else rc}")
    rc_slm, s_slm, err_slm = t.sh(f"{TARGET}/bin/slmctl -n {SLM_INST} 'listall -v'")
    keep_stderr(run_id, "slm_before.txt", rc_slm, err_slm)
    write(out / "slm_before.txt", s_slm)

    if abort is None and kill_at:
        limit = int(last_ts / 1000 / speed) + 120
        t.sh(f"on -C 1 -p 20r {TARGET}/bin/samestopctl kill-at {kill_at} {limit} "
             f"</dev/null >/dev/null 2>>{TARGET}/logs/killat.err &")
        killat = ""
        deadline = time.monotonic() + ARM_WAIT_S
        while time.monotonic() < deadline:
            killat = t.cat(f"{TARGET}/logs/killat.log") or ""
            if re.search(r"^(ARM|NOKILL) ", killat, re.M):
                break
            time.sleep(0.2)
        if not re.search(r"^ARM ", killat, re.M) or re.search(r"^NOKILL ", killat, re.M):
            abort = "kill-at did not arm before the replay"
            notes.append(f"killat.log as read before the replay: {killat!r} (killat.err is archived next to this)")
            t.sh("slay -s TERM samestopctl")
    sched_before = ""
    if abort is None:
        sched_before = sched_sample(t, "before", run_id, facts["observer_forbidden"])
        say(f"replay: {rec}.jsonl at speed {speed:g}")
        rc, s, err = t.sh(f"{facts['playback_cmd']} </dev/null >{TARGET}/logs/playback.out 2>&1; "
                          f"echo PLAYBACK_RC=$?", timeout=int(last_ts / 1000 / speed) + 300)
        m = re.search(r"PLAYBACK_RC=(\d+)", s)
        facts["playback_rc"] = int(m.group(1)) if m else -1
        time.sleep(1.0)
        if kill_at and not re.search(r"^(KILL|NOKILL) ", t.cat(f"{TARGET}/logs/killat.log") or "", re.M):
            t.sh("slay -s TERM samestopctl")  # still waiting: it writes NOKILL reason=signal
            time.sleep(0.5)

    collect(t, out, run_id, sched_before, facts["observer_forbidden"])
    salt = run_salt(run_id, create=True)
    facts["diag_commitment"] = archive_diag(out, run_id, salt)
    logs = load_logs(out, facts)
    held = ARCHIVE / run_id / "drive.log"
    logs["drive.log"] = read_exact(held) if held.is_file() else None
    hold_notes, judge_notes = [], []
    why = drive_log_hold(logs, kill_at, detail=hold_notes)
    if why is None:
        publish_drive_log(out, run_id)
    elif held.is_file():
        facts.update(drive_log_commitment=commitment(salt, held), withheld=[f"drive.log: {why}"])
    if abort is not None:
        v = invalid_verdict(exp, rule, kill_at, abort)
    else:
        v = judge(logs, exp, rule, rec, kill_at, detail=judge_notes)
    record = write_verdict(out, v, facts, root=root)
    if record["result"] == "INVALID":
        notes += judge_notes + [f"withheld: {n}" for n in hold_notes if n not in judge_notes]
        write_invalid_detail(run_id, record, notes)
    return record


def in_evidence_tree(run_dir, root=ROOT):
    """True if run_dir is a run folder of the repo's own evidence tree, <root>/cases/<case>/evidence/<batch>/runs/<id>"""
    try:
        rel = Path(run_dir).resolve().relative_to(Path(root).resolve() / "cases")
    except ValueError:
        return False
    return len(rel.parts) == 5 and rel.parts[1] == "evidence" and rel.parts[3] == "runs"


def rejudge(run_dir, say=print, root=ROOT):
    """verdict.judge again on a run folder's collected files -> rewritten verdict.json (returns the record). A run
    folder outside the repo's evidence tree (a temp copy) keeps its internal detail next to it, never in ARCHIVE."""
    out = Path(run_dir).resolve()
    old = json.loads((out / "verdict.json").read_text(encoding="utf-8"))
    case_dir = out.parents[3]  # cases/<case>/evidence/<batch>/runs/<run_id>
    session = case_dir / "sessions" / f"{old['rec']}.jsonl"
    if sha256_file(session) != old.get("session_sha256"):
        raise RunnerError(f"{out.name}: the session file changed since the run; cannot judge it again")
    plain = [k for k in PLAIN_KEYS if k in old]
    if plain:
        raise RunnerError(f"{out.name}: verdict.json records a plain hash ({', '.join(plain)}); re-key it first "
                          "(samestop rekey)")
    if old.get("diag_commitment") is None:   # R29 F4: no diag can be shown to be the one the run had
        raise RunnerError(f"{out.name}: verdict.json records no diag_commitment, so no stoplogic.diag can be shown to "
                          "be the run's own; the run cannot be judged again (its verdict stays as recorded)")
    run_id = str(old.get("run_id") or out.name)
    facts = {k: old.get(k) for k in FACT_KEYS}
    facts["dev"] = bool(old.get("dev", False))
    facts["observer_forbidden"] = bool(old.get("observer_forbidden", False))   # absent: a run before R33
    facts["session_last_seq"] = session_extent(session)[0]
    # the diagnostics decide validity: without them (run folder or archive) the run cannot be judged again
    diag = out / "stoplogic.diag"
    if not diag.is_file():
        diag = ARCHIVE / run_id / "stoplogic.diag"
    if not diag.is_file():
        raise RunnerError(f"{out.name}: stoplogic.diag is neither in the run folder nor in {ARCHIVE}; "
                          "the run cannot be judged again (its verdict stays as recorded)")
    if commitment(run_salt(run_id), diag) != old["diag_commitment"]:
        raise RunnerError(f"{out.name}: {diag} does not match the diag_commitment recorded with the run")
    # R22/R23: a withheld drive.log is judged from the archive, once it matches its commitment
    withheld_drive = None
    if old.get("drive_log_commitment") is not None or old.get("withheld") is not None:
        archived = ARCHIVE / run_id / "drive.log"
        if (out / "drive.log").exists():
            raise RunnerError(f"{out.name}: drive.log is in the run folder although verdict.json records it as "
                              "withheld")
        if old.get("drive_log_commitment") is None or not archived.is_file() or \
                commitment(run_salt(run_id), archived) != old["drive_log_commitment"]:
            raise RunnerError(f"{out.name}: the withheld drive.log is not in {ARCHIVE} as recorded "
                              "(drive_log_commitment); the run cannot be judged again (its verdict stays as recorded)")
        facts.update(drive_log_commitment=old["drive_log_commitment"], withheld=old.get("withheld"))
        withheld_drive = read_exact(archived)
    extra = {}
    if facts["playback_rc"] is None and old["result"] in ("PASS", "FAIL") and old.get("judge_commit") is None:
        # verdicts written before playback_rc was recorded: that runner judged (PASS or FAIL) only after
        # playback-tool had exited 0
        facts["playback_rc"] = 0
        extra["playback_rc_source"] = (f"earlier verdict {old['result']} (runner {str(old.get('git_commit'))[:7]} "
                                       "judged only after playback-tool exited 0)")
    elif old.get("playback_rc_source"):
        extra["playback_rc_source"] = old["playback_rc_source"]
    logs = load_logs(out, facts)
    logs["stoplogic.diag"] = diag.read_text(encoding="utf-8")
    hold_notes, judge_notes = [], []
    if withheld_drive is not None:
        logs["drive.log"] = withheld_drive
    else:
        why = drive_log_hold(logs, facts["kill_requested"], detail=hold_notes)
        if why:  # a run folder judged before R23 (or before R26)
            withhold_drive_log(out, facts, run_salt(run_id, create=True), why)
    v = judge(logs, oracle_expected(str(session)), facts["rule"], facts["rec"], facts["kill_requested"],
              detail=judge_notes)
    extra["previous_verdict"] = {"result": old["result"], "reason": old["reason"],
                                 "judge_commit": old.get("judge_commit") or old.get("git_commit")}
    record = write_verdict(out, v, facts, extra, root=root)
    if record["result"] == "INVALID":
        side = None if in_evidence_tree(out, root) else out.parent / f"{out.name}.{INVALID_DETAIL}"
        write_invalid_detail(run_id, record, [f"rejudge (judge commit {record.get('judge_commit')}, previous "
                                              f"{old['result']})"] + judge_notes
                             + [f"withheld: {n}" for n in hold_notes if n not in judge_notes], append=True, path=side)
        if side is not None:
            say(f"rejudge {out.name}: not in {Path(root) / 'cases'}: internal detail written to {side}")
    say(f"rejudge {out.name}: {old['result']} -> {record['result']}: {record['reason']}")
    return record


def rekey(run_dir, say=print):
    """R23: an older verdict.json's plain hashes of unpublished files (PLAIN_KEYS) -> salted commitments of the
    archived files, with the run's salt (made now if it has none). Each archived file must have the recorded plain
    sha256 first; the key is replaced in place and nothing else in verdict.json changes.
    -> [(plain key, plain hash, commitment key, commitment)], empty if there is nothing to re-key"""
    out = Path(run_dir).resolve()
    path = out / "verdict.json"
    text = path.read_text(encoding="utf-8")
    old = json.loads(text)
    todo = [k for k in PLAIN_KEYS if k in old]
    if not todo:
        return []
    if json.dumps(old, indent=1) + "\n" != text:
        raise RunnerError(f"{out.name}: verdict.json is not in the runner's layout; not re-keyed")
    run_id = str(old.get("run_id") or out.name)
    files = {}
    for k in todo:
        new_key, name = PLAIN_KEYS[k]
        if new_key in old:
            raise RunnerError(f"{out.name}: verdict.json records both {k} and {new_key}; not re-keyed")
        archived = ARCHIVE / run_id / name
        if old[k] is not None and (not archived.is_file() or sha256_file(archived) != old[k]):
            raise RunnerError(f"{out.name}: {archived} is missing or does not match the recorded {k}; not re-keyed")
        files[k] = archived if old[k] is not None else None
    salt = run_salt(run_id, create=True) if any(files.values()) else None
    record, rows = {}, []
    for k, value in old.items():
        if k in files:
            new_key = PLAIN_KEYS[k][0]
            record[new_key] = commitment(salt, files[k]) if files[k] is not None else None
            rows.append((k, value, new_key, record[new_key]))
        else:
            record[k] = value
    write(path, json.dumps(record, indent=1) + "\n")
    for k, value, new_key, c in rows:
        say(f"rekey {out.name}: {k} -> {new_key} {c}")
    return rows


def cmd_rekey(a):
    try:
        for d in a.run_dirs:
            rekey(d)
    except (RunnerError, OSError, ValueError, KeyError) as e:
        print(f"samestop rekey: {e}", file=sys.stderr)
        raise SystemExit(EXIT_RUNNER_ERROR)


def cmd_run(a):
    if a.speed != 1.0 and not a.dev:
        print("samestop run: evidence runs replay at speed 1; another speed needs --dev", file=sys.stderr)
        raise SystemExit(EXIT_USAGE)
    if a.no_deploy and not a.dev:
        print("samestop run: evidence runs deploy first; --no-deploy needs --dev", file=sys.stderr)
        raise SystemExit(EXIT_USAGE)
    problem = run_batch_problem(a.batch, a.case)
    if problem:
        print(f"samestop run: {problem}", file=sys.stderr)
        raise SystemExit(EXIT_USAGE)
    try:
        with vm_lock(a.vm):
            v = run(a.rec, a.rule, a.kill_at, a.vm, a.speed, a.case, a.batch, not a.no_deploy, a.dev)
    except RunnerRefusal as e:  # refused before the run folder exists
        print(f"samestop run: {e}", file=sys.stderr)
        raise SystemExit(EXIT_USAGE)
    except Exception as e:  # never exit 1 (FAIL) on a runner problem
        print(f"samestop run: {type(e).__name__}: {e}", file=sys.stderr)
        raise SystemExit(EXIT_RUNNER_ERROR)
    raise SystemExit(EXIT_CODES.get(v["result"], EXIT_RUNNER_ERROR))


def cmd_rejudge(a):
    try:
        for d in a.run_dirs:
            rejudge(d)
    except (RunnerError, OSError, ValueError, KeyError) as e:
        print(f"samestop rejudge: {e}", file=sys.stderr)
        raise SystemExit(EXIT_RUNNER_ERROR)
