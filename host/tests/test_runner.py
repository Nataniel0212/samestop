import datetime
import hashlib
import json
import os
import re
import shutil
from pathlib import Path

import pytest

from samestop import cli, runner, verdict
from samestop.runner import RUN_ID_RE, RunnerError, find_case, make_run_id, rejudge, run, session_extent

ROOT = Path(__file__).resolve().parents[2]
WHEN = datetime.datetime(2026, 12, 11, 9, 30, 12, tzinfo=datetime.timezone.utc)
PID1, PID2 = 145711131, 146800671
LIMITER_PID, LIMITER_PID2 = 155545627, 155578396
DRIVE_PID, DRIVE_PID2 = 155512858, 155611165
# drive.log of the fake run (target/drive/main.c formats): kill at 1500, generation 2 stops at 2010
DRIVE_LOG = (f"START pid={DRIVE_PID} name=/dev/name/local/samestop-drive policy=FIFO prio=30 runmask=0x1 inherit=0x1\n"
             "PUBLISH policy=RR prio=9 runmask=0x1 inherit=0x1\n"
             f"CLIENT role=stoplogic scoid=65538 pid={PID1} gen=1\n"
             f"CLIENT role=limiter scoid=65539 pid={LIMITER_PID}\n"
             "STATE from=IDLE to=DRIVE seq=1 cause=cmd\n"
             "DISCONNECT scoid=65538\n"
             "STATE from=DRIVE to=HOLD cause=disconnect\n"
             f"CLIENT role=stoplogic scoid=65538 pid={PID2} gen=2\n"
             "STATE from=HOLD to=DRIVE cause=safety_run gen=2\n"
             "STATE from=DRIVE to=STOPPED seq=2010 cause=safety_stop\n")
I_D = "STATE from=IDLE to=DRIVE seq=1 cause=cmd\n"
FORM = "drive log not in the expected form"   # R27(2): the one reason for whatever is wrong with drive.log
# internal files the target keeps in /tmp/samestop/logs besides the run's logs (R29 F5: archived, never published)
INTERNAL = {"limiter.diag": "MIRROR path=Robot/Drive/SpeedLimit err=No such file or directory\n",
            "drive.err": "", "limiter.err": "", "stoplogic.err": "", "connector.err": "",
            "qpp.err": "qpp: an earlier run's line\n", "killat.err": ""}


@pytest.mark.parametrize("rec,rule,kill,vm,want", [
    ("ramp_sag", "v1", 1500, "t4", "rs-v1-k1500-t4-20261211T093012"),
    ("sustained_low", "v2", 1500, "t1", "sl-v2-k1500-t1-20261211T093012"),
    ("ramp_sag", "v1", None, "192.0.2.38", "rs-v1-nokill-vm-20261211T093012"),
])
def test_run_id_fits_reset_and_shm(rec, rule, kill, vm, want):
    rid = make_run_id(rec, rule, kill, vm, WHEN)
    assert rid == want
    assert RUN_ID_RE.fullmatch(rid) and len(rid) <= 31


def test_session_extent_and_case():
    case = find_case("SS-0001")
    assert case.name == "SS-0001-ramp-sag"
    for rec in ("ramp_sag", "sustained_low"):
        last_seq, last_ts = session_extent(case / "sessions" / f"{rec}.jsonl")
        assert last_seq == 4499 and last_ts == last_seq * 20


# ------------------------------------------------------------- runner against a fake VM


SIGTAP_PID = 222355485
# pidin -p samestop-sigtap -F "%a %b %N %p %i" on t4 while no samestop-sigtap runs: its stdout (Task 11 probe)
SIGTAP_ABSENT = "     pid tid name               prio \n"
SIGTAP_RUNNING = (SIGTAP_ABSENT + f"{SIGTAP_PID:>9}   1 samestop-sigtap      8r \n"
                  "\tRunmask     : 0x00000002\n\tInherit Mask: 0x00000002\n\n")


def pidin_chain(stoplogic_pid, profile=2, limiter_pid=LIMITER_PID, drive_pid=DRIVE_PID, drive_main="30f",
                sigtap=False):
    """What the runner's scheduling sample prints on the target (NAME, then pidin -p <name> -F "%a %b %N %p %i").
    profile 2: samestop-limiter (limiter_pid) at 35f and the drive's 9r publish thread; profile 1: the chain before
    the limiter. drive_main: the prio pidin shows for the drive's main thread. The last section is the observer's
    (NAME samestop-sigtap): one 8r thread on CPU1 if sigtap, else the absent form."""
    procs = [("qpp", 155349016, ["10r"]), ("playback-connector", 155480089, ["10r"]),
             ("samestop-drive", drive_pid, [drive_main, "9r"] if profile == 2 else [drive_main])]
    if profile == 2:
        procs.append(("samestop-limiter", limiter_pid, ["35f"]))
    procs.append(("samestop-stoplogic", stoplogic_pid, ["40f"]))
    out = ""
    for name, pid, prios in procs:
        out += f"NAME {name}\n     pid tid name               prio \n"
        for tid, prio in enumerate(prios, 1):
            out += (f"{pid:>9} {tid:>3} {name:<19} {prio} \n"
                    "\tRunmask     : 0x00000001\n\tInherit Mask: 0x00000001\n")
        out += "\n"
    return out + "NAME samestop-sigtap\n" + (SIGTAP_RUNNING if sigtap else SIGTAP_ABSENT)


class FakeVM:
    """Answers the runner's ssh commands like the target stack would for ramp_sag v1, kill at 1500.
    root: the repo whose build the target holds (openssl dgst answers with its files' hashes);
    stale: a target path whose file differs from the host build;
    limiter_restart: SLM restarted the limiter during the replay, seen in "sched" (another limiter pid after the run),
    in the "log" (a second START line) or in "both"; no_limiter_log: limiter.log cannot be read after the run;
    sched_garbage: pidin answers with something unreadable; drive_stall: the drive idled mid-run and drove again;
    drive_log: what drive.log holds after the replay instead of DRIVE_LOG; drive_restart: another samestop-drive pid
    after the run than before it; internal: the internal files in /tmp/samestop/logs (limiter.diag, *.err) and their
    text, which reset leaves as they are (default INTERNAL); not_ready: wait-ready fails; err_text: appended to the
    stderr of every answer; status_out: what samestopctl status prints instead of the state block's JSON line;
    sched_off: {when: k}, the first k scheduling answers of that sample ("before" the replay, "after" it) show the
    drive's main thread at 40r; sigtap: "pre" = samestop-sigtap runs when the runner checks for an observer
    (OBSERVER_CMD), "before" / "after" = it shows in that scheduling sample; otherwise every answer shows none;
    diag_extra: lines added to stoplogic.diag after the replay."""

    def __init__(self, arm=True, fail_on=None, root=None, stale=None, limiter_restart=None, no_limiter_log=False,
                 sched_garbage=False, drive_stall=False, drive_log=None, drive_restart=False, internal=None,
                 not_ready=False, err_text="", status_out=None, sched_off=None, sigtap=None, diag_extra=""):
        self.arm, self.fail_on, self.root, self.stale = arm, fail_on, root, stale
        self.limiter_restart, self.no_limiter_log = limiter_restart, no_limiter_log
        self.sched_garbage, self.drive_stall = sched_garbage, drive_stall
        self.drive_log, self.drive_restart = drive_log, drive_restart
        self.internal = dict(INTERNAL if internal is None else internal)
        self.not_ready = not_ready
        self.err_text, self.status_out = err_text, status_out
        self.sched_off, self.sched_n = dict(sched_off or {}), {"before": 0, "after": 0}
        self.sigtap, self.diag_extra = sigtap, diag_extra
        self.calls, self.files, self.run_id, self.replayed = [], dict(self.internal), None, False

    def read(self, cmd, timeout=60):
        return self.sh(cmd, timeout)

    def sh(self, cmd, timeout=60):
        rc, out, err = self.answer(cmd)
        return rc, out, err + self.err_text

    def answer(self, cmd):
        self.calls.append(cmd)
        if self.fail_on and self.fail_on in cmd:
            raise RuntimeError("ssh went away")
        if cmd.startswith("openssl dgst -sha256 -r "):
            out = ""
            for path in cmd.split()[4:]:
                rel = path[len("/tmp/samestop/"):]
                host = runner.target_files(self.root, "SS-0001-ramp-sag", "ramp_sag")[rel]
                h = hashlib.sha256(Path(host).read_bytes()).hexdigest()
                out += f"{'0' * 64 if rel == self.stale else h} *{path}\n"
            return 0, out, ""
        if cmd == runner.OBSERVER_CMD:
            return 0, SIGTAP_RUNNING if self.sigtap == "pre" else SIGTAP_ABSENT, ""
        if "pidin -p" in cmd and self.sched_garbage:
            return 0, "garbage\n", ""
        if "pidin -p" in cmd:
            when = "after" if self.replayed else "before"
            self.sched_n[when] += 1
            off = self.sched_n[when] <= self.sched_off.get(when, 0)
            restarted = self.replayed and self.limiter_restart in ("sched", "both")
            limiter = LIMITER_PID2 if restarted else LIMITER_PID
            drive = DRIVE_PID2 if self.replayed and self.drive_restart else DRIVE_PID
            return 0, pidin_chain(PID2 if self.replayed else PID1, limiter_pid=limiter, drive_pid=drive,
                                  drive_main="40r" if off else "30f", sigtap=self.sigtap == when), ""
        m = re.search(r"samestop\.ksh reset (\S+) (v[12])", cmd)
        if m:
            self.run_id = m.group(1)
            self.files = {**self.internal, "killat.log": "", "stoplogic.log": "", "stoplogic.diag": "", "drive.log": "",
                          "limiter.log": ""}
            return 0, f"READY run={self.run_id} rule=v1 gen=1\n", ""
        if "wait-ready" in cmd:
            if self.not_ready:
                return 1, "", f"NOT READY run={self.run_id} drive pid missing\n"
            return 0, f"READY run={self.run_id} rule=v1 gen=1\n", ""
        if cmd == "ls /tmp/samestop/logs":
            return 0, "".join(f"{name}\n" for name in sorted(self.files)), ""
        if "kill-at" in cmd:
            if self.arm:
                self.files["killat.log"] = f"ARM requested=1500 policy=RR prio=20 runmask=0x2 target_pid={PID1}\n"
            return 0, "", ""
        if cmd.startswith("cat "):
            name = cmd.rsplit("/", 1)[1]
            return (0, self.files[name], "") if name in self.files else (1, "", "No such file or directory\n")
        if "playback-tool" in cmd:
            self.replayed = True
            r = self.run_id
            self.files["killat.log"] += f"KILL requested=1500 actual=1500 pid={PID1}\n"
            self.files["stoplogic.log"] = (
                f"START run={r} gen=1 pid={PID1} rule=v1 policy=FIFO prio=40 runmask=0x1 restored_latched=0 stop_seq=0 low_since=0\n"
                f"START run={r} gen=2 pid={PID2} rule=v1 policy=FIFO prio=40 runmask=0x1 restored_latched=0 stop_seq=0 low_since=0\n"
                f"STOP run={r} gen=2 seq=2010 t_rec_ms=40200 reason=BATTERY_CRITICAL v=41.667\n")   # R31: no ack=
            self.files["stoplogic.diag"] = (f"GEN gen=1 pid={PID1} run={r} rule=v1 fresh=1 restored_last=0\n"
                                            f"GEN gen=2 pid={PID2} run={r} rule=v1 fresh=0 restored_last=1500\n"
                                            + self.diag_extra)
            self.files["drive.log"] = DRIVE_LOG if self.drive_log is None else self.drive_log
            self.files["limiter.log"] = f"START pid={LIMITER_PID} policy=FIFO prio=35 runmask=0x1 inherit=0x1\n"
            if self.limiter_restart in ("log", "both"):
                self.files["limiter.log"] += f"START pid={LIMITER_PID2} policy=FIFO prio=35 runmask=0x1 inherit=0x1\n"
            if self.no_limiter_log:
                del self.files["limiter.log"]
            if self.drive_stall:   # every seq invented
                self.files["drive.log"] = self.files["drive.log"].replace(
                    I_D, I_D + "STATE from=DRIVE to=IDLE seq=700 cause=idle\n"
                               "STATE from=IDLE to=DRIVE seq=700 cause=cmd\n")
            return 0, "PLAYBACK_RC=0\n", ""
        if "samestopctl status" in cmd:
            if self.status_out is not None:
                return 0, self.status_out, ""
            return 0, json.dumps({"shm": "present", "run_id": self.run_id, "rule": "v1", "generation": 2, "latched": 1,
                                  "stop_seq": 2010, "reason": "BATTERY_CRITICAL", "low_since_seq": 2010,
                                  "last_seq": 4499}) + "\n", ""
        if "samestopctl get" in cmd:
            return 0, ("Robot/Safety/StopSeq 2010\nRobot/Safety/StopActive true\nRobot/Safety/StopReason BATTERY_CRITICAL\n"
                       "Robot/Replay/Seq 4499\nRobot/Services/StopLogic/Generation 2\n"
                       f"Robot/Services/StopLogic/Pid {PID2}\n"), ""
        return 0, "", ""

    def cat(self, path):
        rc, out, _ = self.sh(f"cat {path}")
        return out if rc == 0 else None


DEPLOYS = []  # VMs the runner deployed to (tools/deploy.sh is replaced in these tests)
FAKE_HEAD = "f" * 40


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    case = root / "cases" / "SS-0001-ramp-sag"
    (case / "sessions").mkdir(parents=True)
    shutil.copy(ROOT / "cases/SS-0001-ramp-sag/sessions/ramp_sag.jsonl", case / "sessions")
    shutil.copy(ROOT / "cases/SS-0001-ramp-sag/mapping.approved.yaml", case)
    (root / "catalog").mkdir()
    shutil.copy(ROOT / "catalog/samestop-amr_v1.json", root / "catalog")
    (root / "build/qnx/bin").mkdir(parents=True)
    for b in runner.DEPLOYED_BINS:
        (root / "build/qnx/bin" / b).write_bytes(f"ELF {b}\n".encode())
    (root / "target/etc").mkdir(parents=True)
    for f in ("samestop.xml", "samestop.ksh"):
        (root / "target/etc" / f).write_text(f"{f}\n")
    monkeypatch.setattr(runner.time, "sleep", lambda s: None)
    monkeypatch.setattr(runner, "ARM_WAIT_S", 0.05)
    monkeypatch.setattr(runner, "ARCHIVE", tmp_path / "archive")
    # the copy is no git checkout: a committed, clean tree is what run() needs before it writes anything
    monkeypatch.setattr(runner, "git_state", lambda root=None: (FAKE_HEAD, False))
    DEPLOYS.clear()
    monkeypatch.setattr(runner, "deploy", lambda vm, t, say, root=None: DEPLOYS.append(vm))
    return root


def runs(root):
    return sorted((root / "cases/SS-0001-ramp-sag/evidence/dev/runs").iterdir())


def go(root, vm, **kw):
    vm.root = root
    return run("ramp_sag", "v1", 1500, "t4", say=lambda s: None, root=root, target=vm, **kw)


PLAYBACK = "on -C 0 -p 10r /tmp/samestop/bin/playback-tool /tmp/samestop/sessions/ramp_sag.jsonl -i 127.0.0.1 -p 31415 -s 1"


def test_run_against_fake_vm_passes_and_records_its_facts(repo):
    vm = FakeVM()
    rec = go(repo, vm)
    assert rec["result"] == "PASS", rec["reason"]
    (out,) = runs(repo)
    on_disk = json.loads((out / "verdict.json").read_text())
    assert on_disk == rec
    assert rec["playback_rc"] == 0 and rec["session_last_seq"] == 4499 and rec["speed"] == 1.0 and rec["dev"] is False
    assert {"judge_commit", "judge_dirty", "git_commit", "session_sha256"} <= set(rec)
    assert rec["sched_profile"] == 2
    for f in ("stoplogic.log", "stoplogic.diag", "drive.log", "killat.log", "limiter.log", "status.json",
              "slm_before.txt", "slm_after.txt", "uname.txt", "sched.txt"):
        assert (out / f).is_file(), f
    cmds = "\n".join(vm.calls)
    assert f"wait-ready {rec['run_id']} 20 v1" in cmds
    assert "on -C 1 -p 20r /tmp/samestop/bin/samestopctl kill-at 1500" in cmds
    assert PLAYBACK + " " in cmds
    assert rec["playback_cmd"] == PLAYBACK


def test_run_deploys_and_records_what_the_target_holds(repo):
    """I2: deploy every time, then the target's own sha256 of every deployed file, equal to the host build."""
    rec = go(repo, FakeVM())
    assert DEPLOYS == ["t4"]
    files = runner.target_files(repo, "SS-0001-ramp-sag", "ramp_sag")
    assert set(rec["target_sha256"]) == set(files) == {
        "bin/samestop-stoplogic", "bin/samestop-drive", "bin/samestop-limiter", "bin/samestopctl", "bin/qpp",
        "bin/playback-connector", "bin/playback-tool", "conf/samestop.xml", "samestop.ksh",
        "conf/samestop-amr_v1.json", "sessions/ramp_sag.jsonl"}
    for rel, host in files.items():
        assert rec["target_sha256"][rel] == hashlib.sha256(Path(host).read_bytes()).hexdigest(), rel
    assert rec["target_matches_host"] is True


def test_run_refuses_when_the_target_differs_from_the_host_build(repo):
    with pytest.raises(RunnerError, match="bin/samestop-stoplogic"):
        go(repo, FakeVM(stale="bin/samestop-stoplogic"))
    assert not (repo / "cases/SS-0001-ramp-sag/evidence").exists()


def test_no_deploy_only_for_dev_runs(repo):
    with pytest.raises(ValueError, match="--dev"):
        go(repo, FakeVM(), do_deploy=False)
    assert DEPLOYS == [] and not (repo / "cases/SS-0001-ramp-sag/evidence").exists()
    rec = go(repo, FakeVM(stale="bin/qpp"), do_deploy=False, dev=True)
    assert DEPLOYS == [] and rec["dev"] is True and rec["target_matches_host"] is False


def test_cli_refuses_no_deploy_without_dev(capsys, monkeypatch):
    def no_run(*a, **kw):
        raise AssertionError("samestop run must refuse before it starts a run")
    monkeypatch.setattr(runner, "run", no_run)
    monkeypatch.setattr(runner, "Target", no_run)
    with pytest.raises(SystemExit) as e:
        cli.main(["run", "--rec", "ramp_sag", "--rule", "v1", "--no-deploy"])
    assert e.value.code == runner.EXIT_USAGE
    assert "--dev" in capsys.readouterr().err


def test_run_records_the_scheduling_of_the_replay_chain(repo):
    """M5: sampled before the replay (generation 1) and after the run (generation 2), judged by the verdict."""
    go(repo, FakeVM())
    (out,) = runs(repo)
    text = (out / "sched.txt").read_text()
    assert text.startswith("WHEN before\n") and "\nWHEN after\n" in text
    before, after = text.split("WHEN after\n")
    assert f"{PID1}   1 samestop-stoplogic" in before and f"{PID2}   1 samestop-stoplogic" in after
    assert "NAME samestop-limiter" in before and "NAME samestop-limiter" in after
    for word in ("STIME", "utime", "sutime"):
        assert word not in text


def test_run_archives_the_diagnostics_outside_the_repo(repo):
    """I1, R23: stoplogic.diag goes to the internal archive; verdict.json carries only its salted commitment."""
    rec = go(repo, FakeVM())
    (out,) = runs(repo)
    archived = runner.ARCHIVE / rec["run_id"] / "stoplogic.diag"
    salt = (runner.ARCHIVE / rec["run_id"] / "salt.bin").read_bytes()
    assert archived.read_bytes() == (out / "stoplogic.diag").read_bytes()
    assert rec["diag_commitment"] == "sha256:" + hashlib.sha256(salt + archived.read_bytes()).hexdigest()
    assert "diag_sha256" not in rec
    assert repo not in archived.parents


def test_run_aborts_as_invalid_when_kill_at_does_not_arm(repo):
    vm = FakeVM(arm=False)
    rec = go(repo, vm)
    assert rec["result"] == "INVALID" and rec["reason"] == "kill-at did not arm before the replay"
    assert not any(c.startswith("on -C 0 -p 10r") for c in vm.calls)  # no replay
    (out,) = runs(repo)
    assert json.loads((out / "verdict.json").read_text())["result"] == "INVALID"


def test_runner_error_after_the_folder_exists_still_writes_an_invalid_verdict(repo):
    with pytest.raises(RunnerError):
        go(repo, FakeVM(fail_on="-i 127.0.0.1 -p 31415"))  # the replay command
    (out,) = runs(repo)
    v = json.loads((out / "verdict.json").read_text())
    assert v["result"] == "INVALID" and v["reason"] == "runner error (RuntimeError)"


def test_evidence_runs_are_speed_1(repo):
    with pytest.raises(ValueError):
        go(repo, FakeVM(), speed=2.0)
    assert not (repo / "cases/SS-0001-ramp-sag/evidence").exists()
    rec = go(repo, FakeVM(), speed=2.0, dev=True)
    assert rec["dev"] is True and rec["speed"] == 2.0


def test_rejudge_keeps_the_previous_verdict_and_records_the_judge(repo):
    go(repo, FakeVM())
    (out,) = runs(repo)
    # a verdict written before playback_rc / session_last_seq / judge_commit were recorded
    old = json.loads((out / "verdict.json").read_text())
    for k in ("playback_rc", "session_last_seq", "judge_commit", "judge_dirty", "dev"):
        del old[k]
    old["git_commit"] = "c5765fd7d26352964260751fa5e0dba6b0a5ea0a"
    with open(out / "stoplogic.diag", "a") as f:
        f.write("INCONSISTENT seq=1009 begin=1010 gen=1\n")
    # the diag the run committed to (F4: rejudge needs a diag_commitment and checks the diag against it)
    old["diag_commitment"] = runner.commitment(runner.run_salt(old["run_id"]), out / "stoplogic.diag")
    (out / "verdict.json").write_text(json.dumps(old))
    rec = rejudge(out, say=lambda s: None, root=repo)
    assert rec["result"] == "INVALID" and rec["reason"] == verdict.INPUT_CHECK_REASON   # R49
    assert rec["previous_verdict"] == {"result": "PASS", "reason": "stopped at #2010, as expected",
                                       "judge_commit": "c5765fd7d26352964260751fa5e0dba6b0a5ea0a"}
    assert rec["playback_rc"] == 0 and "earlier verdict PASS" in rec["playback_rc_source"]
    assert rec["git_commit"] == "c5765fd7d26352964260751fa5e0dba6b0a5ea0a" and rec["session_last_seq"] == 4499
    assert json.loads((out / "verdict.json").read_text()) == rec
    # judged again: the facts carry over, the previous verdict is the one it replaces
    rec2 = rejudge(out, say=lambda s: None, root=repo)
    assert rec2["result"] == "INVALID" and rec2["previous_verdict"]["result"] == "INVALID"
    assert rec2["playback_rc"] == 0 and rec2["playback_rc_source"] == rec["playback_rc_source"]


def test_rejudge_without_sched_profile_judges_profile_1(repo):
    """R21: a run recorded before the limiter (no sched_profile, no limiter in sched.txt) is judged as before."""
    go(repo, FakeVM())
    (out,) = runs(repo)
    old = json.loads((out / "verdict.json").read_text())
    del old["sched_profile"]
    (out / "verdict.json").write_text(json.dumps(old))
    (out / "sched.txt").write_text("WHEN before\n" + pidin_chain(PID1, 1) + "WHEN after\n" + pidin_chain(PID2, 1))
    rec = rejudge(out, say=lambda s: None, root=repo)
    assert rec["result"] == "PASS", rec["reason"]
    again = json.loads((out / "verdict.json").read_text())
    again["sched_profile"] = 2
    (out / "verdict.json").write_text(json.dumps(again))
    rec = rejudge(out, say=lambda s: None, root=repo)
    assert rec["result"] == "INVALID" and rec["reason"] == "scheduling of the replay chain not recorded"


def test_git_dirty_ignores_evidence_folders(tmp_path):
    """Rejudging rewrites tracked verdict.json files: that must not mark the judging code as dirty."""
    import subprocess

    def git(*a):
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a],
                       check=True, capture_output=True)
    verdict = tmp_path / "cases/SS-0001-x/evidence/dev/runs/r1/verdict.json"
    verdict.parent.mkdir(parents=True)
    verdict.write_text("{}\n")
    (tmp_path / "host").mkdir()
    (tmp_path / "host/verdict.py").write_text("x = 1\n")
    git("init", "-q"); git("add", "."); git("commit", "-qm", "init")
    verdict.write_text('{"result": "INVALID"}\n')
    commit, dirty = runner.git_state(tmp_path)
    assert len(commit) == 40 and dirty is False
    (tmp_path / "host/verdict.py").write_text("x = 2\n")
    assert runner.git_state(tmp_path)[1] is True


def test_rejudge_refuses_without_the_diagnostics(repo):
    """I1: without stoplogic.diag (run folder or archive) a run cannot be judged again: no 'diagnostics missing'."""
    rec = go(repo, FakeVM())
    (out,) = runs(repo)
    (out / "stoplogic.diag").unlink()
    (runner.ARCHIVE / rec["run_id"] / "stoplogic.diag").unlink()
    before = (out / "verdict.json").read_text()
    with pytest.raises(RunnerError, match="stoplogic.diag"):
        rejudge(out, say=lambda s: None, root=repo)
    assert (out / "verdict.json").read_text() == before


def test_rejudge_takes_the_archived_diagnostics_and_checks_their_commitment(repo):
    rec = go(repo, FakeVM())
    (out,) = runs(repo)
    (out / "stoplogic.diag").unlink()
    again = rejudge(out, say=lambda s: None, root=repo)
    assert again["result"] == "PASS" and again["diag_commitment"] == rec["diag_commitment"]
    assert again["target_sha256"] == rec["target_sha256"] and again["playback_cmd"] == rec["playback_cmd"]
    before = (out / "verdict.json").read_text()
    with open(runner.ARCHIVE / rec["run_id"] / "stoplogic.diag", "a") as f:
        f.write("INCONSISTENT seq=1009 begin=1010 gen=1\n")
    with pytest.raises(RunnerError, match="diag_commitment"):
        rejudge(out, say=lambda s: None, root=repo)
    assert (out / "verdict.json").read_text() == before


# ------------------------------------------------- R22: drive.log of a run in which the limiter restarted


@pytest.mark.parametrize("seen_in", ["sched", "log", "both"])
def test_run_withholds_drive_log_when_the_limiter_restarted(repo, seen_in):
    """R22: SLM restarted the limiter during the run -> INVALID, and drive.log goes to the internal archive (outside
    the repo) with its sha256 recorded; it is not published. Every other file stays in the run folder."""
    vm = FakeVM(limiter_restart=seen_in)
    rec = go(repo, vm)
    assert rec["result"] == "INVALID" and rec["reason"] == "limiter restarted during the run"
    (out,) = runs(repo)
    assert not (out / "drive.log").exists()
    archived = runner.ARCHIVE / rec["run_id"] / "drive.log"
    salt = (runner.ARCHIVE / rec["run_id"] / "salt.bin").read_bytes()
    assert archived.read_text() == vm.files["drive.log"] and repo not in archived.parents
    assert rec["drive_log_commitment"] == "sha256:" + hashlib.sha256(salt + archived.read_bytes()).hexdigest()
    assert rec["withheld"] == ["drive.log: limiter restarted"]
    assert json.loads((out / "verdict.json").read_text()) == rec
    for f in ("stoplogic.log", "stoplogic.diag", "killat.log", "limiter.log", "status.json", "sched.txt"):
        assert (out / f).is_file(), f


def test_run_publishes_drive_log_when_the_limiter_ran_throughout(repo):
    rec = go(repo, FakeVM())
    (out,) = runs(repo)
    assert rec["result"] == "PASS" and (out / "drive.log").is_file()
    assert "withheld" not in rec and "drive_log_commitment" not in rec
    # R25: collected into the archive, published as a copy of it
    assert (runner.ARCHIVE / rec["run_id"] / "drive.log").read_bytes() == (out / "drive.log").read_bytes()


def test_rejudge_of_a_withheld_run_checks_the_archived_drive_log(repo):
    """R22, R23: rejudge judges a run whose drive.log was withheld from the archived copy and keeps the withheld
    record; it refuses if drive.log is back in the run folder, or the archived copy or the salt does not match
    drive_log_commitment or is gone."""
    rec = go(repo, FakeVM(limiter_restart="both"))
    (out,) = runs(repo)
    again = rejudge(out, say=lambda s: None, root=repo)
    assert again["result"] == "INVALID" and again["reason"] == "limiter restarted during the run"
    assert again["withheld"] == rec["withheld"] and again["drive_log_commitment"] == rec["drive_log_commitment"]
    assert not (out / "drive.log").exists()
    archived = runner.ARCHIVE / rec["run_id"] / "drive.log"
    before = (out / "verdict.json").read_text()
    (out / "drive.log").write_bytes(archived.read_bytes())
    with pytest.raises(RunnerError, match="withheld"):
        rejudge(out, say=lambda s: None, root=repo)
    (out / "drive.log").unlink()
    saved = archived.read_bytes()
    with open(archived, "a") as f:
        f.write("STATE from=IDLE to=DRIVE seq=1 cause=cmd\n")
    with pytest.raises(RunnerError, match="drive_log_commitment"):
        rejudge(out, say=lambda s: None, root=repo)
    archived.write_bytes(saved)
    salt = runner.ARCHIVE / rec["run_id"] / "salt.bin"
    salt.write_bytes(bytes(32))   # another salt: no commitment of the run matches (the diag's is checked first)
    with pytest.raises(RunnerError, match="commitment"):
        rejudge(out, say=lambda s: None, root=repo)
    salt.unlink()
    with pytest.raises(RunnerError, match="salt"):
        rejudge(out, say=lambda s: None, root=repo)
    archived.unlink()
    with pytest.raises(RunnerError, match="drive_log_commitment|salt"):
        rejudge(out, say=lambda s: None, root=repo)
    assert (out / "verdict.json").read_text() == before


def test_rejudge_withholds_drive_log_of_a_restart_judged_before_r22(repo):
    """A run folder judged before R22 that shows a limiter restart: rejudge withholds its drive.log as a run does."""
    rec = go(repo, FakeVM(limiter_restart="both"))
    (out,) = runs(repo)
    archived = runner.ARCHIVE / rec["run_id"] / "drive.log"
    shutil.move(archived, out / "drive.log")
    old = json.loads((out / "verdict.json").read_text())
    del old["withheld"], old["drive_log_commitment"]
    (out / "verdict.json").write_text(json.dumps(old))
    again = rejudge(out, say=lambda s: None, root=repo)
    assert again["result"] == "INVALID" and again["reason"] == "limiter restarted during the run"
    assert not (out / "drive.log").exists() and archived.is_file()
    assert again["withheld"] == ["drive.log: limiter restarted"]
    salt = (runner.ARCHIVE / rec["run_id"] / "salt.bin").read_bytes()
    assert again["drive_log_commitment"] == "sha256:" + hashlib.sha256(salt + archived.read_bytes()).hexdigest()


# ------------------------------------------------- R23: salted commitments, fail-closed withholding, stalls, re-key


def test_commitment_is_sha256_over_salt_then_file(tmp_path):
    f = tmp_path / "stoplogic.diag"
    f.write_bytes(b"GEN gen=1 pid=145711131 run=rs-v1-k1500-t4-20261211T093012 rule=v1 fresh=1 restored_last=0\n")
    salt = bytes(range(32))
    c = runner.commitment(salt, f)
    assert c == "sha256:2a42d41e892138b30f28c3e3d2e4f4268bb4c41366ddd2972d391479f17282aa"
    assert c == "sha256:" + hashlib.sha256(salt + f.read_bytes()).hexdigest()
    assert hashlib.sha256(f.read_bytes()).hexdigest() not in c   # never the plain hash
    assert runner.commitment(bytes(32), f) != c


def test_run_salt_is_made_once_and_kept_in_the_archive(repo):
    with pytest.raises(RunnerError, match="salt"):
        runner.run_salt("rs-v1-k1500-t4-20261211T093012")
    salt = runner.run_salt("rs-v1-k1500-t4-20261211T093012", create=True)
    path = runner.ARCHIVE / "rs-v1-k1500-t4-20261211T093012" / "salt.bin"
    assert len(salt) == 32 and path.read_bytes() == salt and path.stat().st_mode & 0o777 == 0o600
    assert runner.run_salt("rs-v1-k1500-t4-20261211T093012", create=True) == salt
    assert runner.run_salt("rs-v1-k1500-t4-20261211T093012") == salt
    assert runner.run_salt("rs-v2-k1500-t4-20261211T093012", create=True) != salt
    path.write_bytes(b"short")
    with pytest.raises(RunnerError, match="salt"):
        runner.run_salt("rs-v1-k1500-t4-20261211T093012")


def test_run_folder_and_verdict_hold_no_plain_hash_and_no_salt(repo):
    rec = go(repo, FakeVM(limiter_restart="both"))   # stoplogic.diag and drive.log both unpublished
    (out,) = runs(repo)
    salt = (runner.ARCHIVE / rec["run_id"] / "salt.bin").read_bytes()
    published = {f.name: f.read_text() for f in out.iterdir() if f.name != "stoplogic.diag"}
    for name in ("stoplogic.diag", "drive.log"):
        plain = hashlib.sha256((runner.ARCHIVE / rec["run_id"] / name).read_bytes()).hexdigest()
        assert not any(plain in text for text in published.values()), name
    assert not any(salt.hex() in text for text in published.values()) and not (out / "salt.bin").exists()
    assert not {"diag_sha256", "drive_log_sha256"} & set(rec)
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", rec["diag_commitment"])
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", rec["drive_log_commitment"])


def test_rejudge_refuses_without_the_salt(repo):
    rec = go(repo, FakeVM())
    (out,) = runs(repo)
    (runner.ARCHIVE / rec["run_id"] / "salt.bin").unlink()
    before = (out / "verdict.json").read_text()
    with pytest.raises(RunnerError, match="salt"):
        rejudge(out, say=lambda s: None, root=repo)
    assert (out / "verdict.json").read_text() == before


@pytest.mark.parametrize("vm_kw,why", [
    ({"no_limiter_log": True, "sched_garbage": True}, "one limiter process for the whole run not shown"),
    ({"no_limiter_log": True}, "one limiter process for the whole run not shown"),
    ({"sched_garbage": True}, "one limiter process for the whole run not shown"),
    ({"drive_stall": True}, FORM),
])
def test_run_withholds_drive_log_unless_it_is_shown_safe(repo, vm_kw, why):
    """R23: withholding fails closed: missing or unreadable evidence of one limiter process, or a stall."""
    vm = FakeVM(**vm_kw)
    rec = go(repo, vm)
    assert rec["result"] == "INVALID"
    (out,) = runs(repo)
    archived = runner.ARCHIVE / rec["run_id"] / "drive.log"
    assert not (out / "drive.log").exists() and archived.read_text() == vm.files["drive.log"]
    assert rec["withheld"] == [f"drive.log: {why}"]
    salt = (runner.ARCHIVE / rec["run_id"] / "salt.bin").read_bytes()
    assert rec["drive_log_commitment"] == "sha256:" + hashlib.sha256(salt + archived.read_bytes()).hexdigest()


def test_run_with_a_stalled_command_stream_is_invalid(repo):
    rec = go(repo, FakeVM(drive_stall=True))
    assert rec["result"] == "INVALID" and rec["reason"] == FORM


def test_runner_error_after_collect_withholds_drive_log(repo):
    """R23: drive.log is in the run folder once collect wrote it; a runner error after that archives it."""
    with pytest.raises(RunnerError):
        go(repo, FakeVM(fail_on="uname -a"))   # collect: after the logs are written
    (out,) = runs(repo)
    v = json.loads((out / "verdict.json").read_text())
    assert v["result"] == "INVALID" and v["reason"] == "runner error (RuntimeError)"
    archived = runner.ARCHIVE / v["run_id"] / "drive.log"
    assert not (out / "drive.log").exists() and archived.is_file()
    assert v["withheld"] == ["drive.log: runner error"]
    salt = (runner.ARCHIVE / v["run_id"] / "salt.bin").read_bytes()
    assert v["drive_log_commitment"] == "sha256:" + hashlib.sha256(salt + archived.read_bytes()).hexdigest()


@pytest.mark.parametrize("case", ["archived", "no commitment", "archive lost"])
def test_runner_error_after_publishing_takes_drive_log_back(repo, monkeypatch, case):
    """R23/R25/R26: the hold said publish, then the runner failed: drive.log leaves the run folder again. The
    archived original stays as collected and is what the commitment covers; if no commitment can be made, the copy is
    still removed; if the archived original is gone and cannot be made again, the copy is removed (not archived)."""
    vm = FakeVM()

    def boom(*a, **kw):
        if case == "archive lost":
            (runner.ARCHIVE / vm.run_id / "drive.log").unlink()
        raise RuntimeError("judge failed")
    monkeypatch.setattr(runner, "judge", boom)
    real_copy, real_commitment = runner.archive_copy, runner.commitment

    def copy(out, run_id, name, salt):
        if name == "drive.log":
            raise OSError("archive not writable")
        return real_copy(out, run_id, name, salt)

    def commitment(salt, path):
        if case == "no commitment" and Path(path).name == "drive.log":
            raise OSError("cannot read")
        return real_commitment(salt, path)
    monkeypatch.setattr(runner, "archive_copy", copy)
    monkeypatch.setattr(runner, "commitment", commitment)
    with pytest.raises(RunnerError):
        go(repo, vm)
    (out,) = runs(repo)
    v = json.loads((out / "verdict.json").read_text())
    assert v["result"] == "INVALID" and v["reason"] == "runner error (RuntimeError)"
    assert not (out / "drive.log").exists()
    held = runner.ARCHIVE / v["run_id"] / "drive.log"
    if case == "archived":
        salt = (runner.ARCHIVE / v["run_id"] / "salt.bin").read_bytes()
        assert held.read_text() == vm.files["drive.log"] and v["withheld"] == ["drive.log: runner error"]
        assert v["drive_log_commitment"] == "sha256:" + hashlib.sha256(salt + held.read_bytes()).hexdigest()
    elif case == "no commitment":
        assert held.read_text() == vm.files["drive.log"] and v["withheld"] == ["drive.log: runner error"]
        assert "drive_log_commitment" not in v
    else:
        assert v["withheld"] == ["drive.log: runner error (not archived)"] and "drive_log_commitment" not in v


@pytest.mark.parametrize("failure", ["no space left mid-copy", "copy differs"])
def test_runner_error_never_overwrites_the_archived_drive_log(repo, monkeypatch, failure):
    """R26(8): publishing the copy fails (the disk fills mid-copy, or the copy fails its byte check): the run folder's
    partial copy is removed and the archived original stays as collected; the commitment covers the original."""
    real_copy = runner.shutil.copyfile

    def copyfile(src, dst, *a, **kw):
        if Path(dst).name == "drive.log" and "evidence" in Path(dst).parts:
            Path(dst).write_bytes(Path(src).read_bytes()[:20])
            if failure == "no space left mid-copy":
                raise OSError(28, "No space left on device")
            return dst
        return real_copy(src, dst, *a, **kw)
    monkeypatch.setattr(runner.shutil, "copyfile", copyfile)
    vm = FakeVM()
    with pytest.raises(RunnerError):
        go(repo, vm)
    (out,) = runs(repo)
    v = json.loads((out / "verdict.json").read_text())
    assert v["result"] == "INVALID" and v["reason"].startswith("runner error")
    held = runner.ARCHIVE / v["run_id"] / "drive.log"
    assert held.read_text() == vm.files["drive.log"] == DRIVE_LOG   # the original, not the partial copy
    assert not (out / "drive.log").exists() and v["withheld"] == ["drive.log: runner error"]
    salt = (runner.ARCHIVE / v["run_id"] / "salt.bin").read_bytes()
    assert v["drive_log_commitment"] == "sha256:" + hashlib.sha256(salt + DRIVE_LOG.encode()).hexdigest()


# drive.log (or the drive's pid) outside the grammar -> FakeVM keywords; every seq is invented
R26_RUNS = {
    "the leak line after a deadman-first start (F1)": {
        "drive_log": DRIVE_LOG.replace(I_D, "STATE from=IDLE to=HOLD cause=deadman\n"
                                            "STATE from=HOLD to=DRIVE cause=safety_run gen=1\n").replace(
            "STATE from=HOLD to=DRIVE cause=safety_run gen=2\n",
            "STATE from=HOLD to=IDLE cause=safety_run gen=2\nSTATE from=IDLE to=DRIVE seq=1600 cause=cmd\n")},
    "the drive restarted (a second START line)": {
        "drive_log": DRIVE_LOG.replace(
            "STATE from=DRIVE to=STOPPED",
            f"START pid={DRIVE_PID2} name=/dev/name/local/samestop-drive policy=FIFO prio=30 runmask=0x1 inherit=0x1\n"
            "STATE from=IDLE to=STOPPED")},
    "the drive's pid changed between the samples": {"drive_restart": True},
    "an END line": {
        "drive_log": DRIVE_LOG + f"END pid={DRIVE_PID} state=STOPPED last_seq=4499 cycles=4800 late_ticks=0\n"},
    "STATE and a tab (T1)": {
        "drive_log": DRIVE_LOG.replace("STATE from=DRIVE to=STOPPED", "STATE\tfrom=DRIVE to=STOPPED")},
    # R27
    "a deadman cycle": {"drive_log": DRIVE_LOG.replace(I_D, I_D + "STATE from=DRIVE to=HOLD cause=deadman\n"
                                                                  "STATE from=HOLD to=DRIVE cause=safety_run gen=1\n")},
    "the stop logic's CLIENT line off its generation": {
        "drive_log": DRIVE_LOG.replace(f"pid={PID2} gen=2", f"pid={PID2} gen=1")},
    "a stop run without the drive's STOPPED line": {
        "drive_log": DRIVE_LOG.replace("STATE from=DRIVE to=STOPPED seq=2010 cause=safety_stop\n", "")},
}


@pytest.mark.parametrize("shape", list(R26_RUNS))
def test_run_withholds_a_drive_log_outside_the_grammar(repo, shape):
    """R26/R27: INVALID with the one reason, and drive.log stays in the archive as collected (never in the run
    folder) with its commitment"""
    vm = FakeVM(**R26_RUNS[shape])
    rec = go(repo, vm)
    assert rec["result"] == "INVALID" and rec["reason"] == FORM
    (out,) = runs(repo)
    archived = runner.ARCHIVE / rec["run_id"] / "drive.log"
    assert not (out / "drive.log").exists() and archived.read_bytes() == vm.files["drive.log"].encode()
    assert rec["withheld"] == [f"drive.log: {FORM}"]
    salt = (runner.ARCHIVE / rec["run_id"] / "salt.bin").read_bytes()
    assert rec["drive_log_commitment"] == "sha256:" + hashlib.sha256(salt + archived.read_bytes()).hexdigest()


R27_CR = {"CRLF line ends": DRIVE_LOG.replace("\n", "\r\n"), "one CRLF": DRIVE_LOG.replace(I_D, I_D[:-1] + "\r\n"),
          "a bare CR between two lines": DRIVE_LOG.replace(I_D, I_D[:-1] + "\r")}


@pytest.mark.parametrize("shape", list(R27_CR))
def test_run_reads_drive_log_exactly_and_withholds_one_with_a_cr(repo, shape):
    """R27(3): the runner hands the grammar drive.log as its bytes are (no newline translation), so a CR fails it:
    INVALID, withheld as collected; rejudge reads the archived file the same way"""
    vm = FakeVM(drive_log=R27_CR[shape])
    rec = go(repo, vm)
    assert rec["result"] == "INVALID" and rec["reason"] == FORM
    (out,) = runs(repo)
    archived = runner.ARCHIVE / rec["run_id"] / "drive.log"
    assert not (out / "drive.log").exists() and archived.read_bytes() == R27_CR[shape].encode()
    assert rec["withheld"] == [f"drive.log: {FORM}"]
    again = rejudge(out, say=lambda s: None, root=repo)
    assert again["result"] == "INVALID" and again["reason"] == FORM and again["withheld"] == rec["withheld"]


@pytest.mark.parametrize("shape", list(R27_CR))
def test_rejudge_withholds_a_published_drive_log_with_a_cr(repo, shape):
    """R27(3): a run folder judged before R27, whose published drive.log (and its archived original) holds a CR:
    rejudge reads it exactly, makes the run INVALID and withholds drive.log; the archived original stays as it is"""
    rec = go(repo, FakeVM())
    assert rec["result"] == "PASS"
    (out,) = runs(repo)
    archived = runner.ARCHIVE / rec["run_id"] / "drive.log"
    for path in (out / "drive.log", archived):
        path.write_bytes(R27_CR[shape].encode())
    again = rejudge(out, say=lambda s: None, root=repo)
    assert again["result"] == "INVALID" and again["reason"] == FORM
    assert again["withheld"] == [f"drive.log: {FORM}"] and not (out / "drive.log").exists()
    assert archived.read_bytes() == R27_CR[shape].encode()
    salt = (runner.ARCHIVE / rec["run_id"] / "salt.bin").read_bytes()
    assert again["drive_log_commitment"] == "sha256:" + hashlib.sha256(salt + archived.read_bytes()).hexdigest()


def test_load_logs_reads_drive_log_exactly(tmp_path):
    """R27(3): drive.log as its bytes are, a CR included; bytes that are no UTF-8 become U+FFFD (in no form)"""
    (tmp_path / "drive.log").write_bytes(b"START\r\nCLIENT\rSTATE \xff\n")
    assert runner.load_logs(tmp_path, {"run_id": "r"})["drive.log"] == "START\r\nCLIENT\rSTATE �\n"


def test_runner_error_with_an_unwritable_archive_never_publishes_drive_log(repo, monkeypatch, tmp_path):
    (tmp_path / "not-a-dir").write_text("")
    monkeypatch.setattr(runner, "ARCHIVE", tmp_path / "not-a-dir" / "archive")
    with pytest.raises(RunnerError):
        go(repo, FakeVM())
    (out,) = runs(repo)
    v = json.loads((out / "verdict.json").read_text())
    assert v["result"] == "INVALID" and v["reason"].startswith("runner error") and not (out / "drive.log").exists()


@pytest.mark.parametrize("vm_kw", [{"limiter_restart": "both"}, {"drive_stall": True}, {"no_limiter_log": True},
                                   {"sched_garbage": True}, {}])
def test_runner_writes_drive_log_into_the_run_folder_only_after_the_hold_said_publish(repo, monkeypatch, vm_kw):
    """R25: collect puts drive.log in the archive; the run folder gets a copy only once drive_log_hold returned None"""
    events = []
    real_write, real_copy, real_hold = runner.write, runner.shutil.copyfile, runner.drive_log_hold

    def write(path, text):
        events.append(("write", Path(path)))
        return real_write(path, text)

    def copyfile(src, dst, *a, **kw):
        events.append(("write", Path(dst)))
        return real_copy(src, dst, *a, **kw)

    def hold(logs, kill_requested, **kw):
        why = real_hold(logs, kill_requested, **kw)
        events.append(("hold", why))
        return why
    monkeypatch.setattr(runner, "write", write)
    monkeypatch.setattr(runner.shutil, "copyfile", copyfile)
    monkeypatch.setattr(runner, "drive_log_hold", hold)
    rec = go(repo, FakeVM(**vm_kw))
    (out,) = runs(repo)
    holds = [i for i, e in enumerate(events) if e[0] == "hold"]
    into_folder = [i for i, e in enumerate(events) if e == ("write", out / "drive.log")]
    assert ("write", runner.ARCHIVE / rec["run_id"] / "drive.log") in events[:holds[0]]   # collected into the archive
    assert len(holds) == 1
    if events[holds[0]][1] is None:
        assert rec["result"] == "PASS" and len(into_folder) == 1 and into_folder[0] > holds[0]
    else:
        assert into_folder == [] and not (out / "drive.log").exists() and rec["withheld"]


def legacy(out, rec):
    """verdict.json as runs before R23 wrote it: the plain diag_sha256 where diag_commitment is now, no salt"""
    archived = runner.ARCHIVE / rec["run_id"] / "stoplogic.diag"
    plain = hashlib.sha256(archived.read_bytes()).hexdigest()
    text = (out / "verdict.json").read_text()
    old = f'"diag_commitment": "{rec["diag_commitment"]}"'
    assert text.count(old) == 1
    text = text.replace(old, f'"diag_sha256": "{plain}"')
    (out / "verdict.json").write_text(text)
    (runner.ARCHIVE / rec["run_id"] / "salt.bin").unlink()
    return plain, text


def test_rekey_replaces_the_plain_diag_hash_with_a_salted_commitment(repo, capsys):
    rec = go(repo, FakeVM())
    (out,) = runs(repo)
    plain, before = legacy(out, rec)
    with pytest.raises(RunnerError, match="re-key"):
        rejudge(out, say=lambda s: None, root=repo)
    cli.main(["rekey", str(out)])
    assert "diag_sha256 -> diag_commitment" in capsys.readouterr().out
    archived = runner.ARCHIVE / rec["run_id"] / "stoplogic.diag"
    salt = (runner.ARCHIVE / rec["run_id"] / "salt.bin").read_bytes()
    want = "sha256:" + hashlib.sha256(salt + archived.read_bytes()).hexdigest()
    assert want != rec["diag_commitment"]   # a new salt
    after = (out / "verdict.json").read_text()
    assert len(after.splitlines()) == len(before.splitlines())
    assert [(a, b) for a, b in zip(before.splitlines(), after.splitlines()) if a != b] == [
        (f' "diag_sha256": "{plain}",', f' "diag_commitment": "{want}",')]
    assert runner.rekey(out, say=lambda s: None) == []   # nothing left to re-key
    again = rejudge(out, say=lambda s: None, root=repo)
    assert again["result"] == "PASS" and again["diag_commitment"] == want


def test_rekey_refuses_when_the_archived_diag_does_not_match(repo):
    rec = go(repo, FakeVM())
    (out,) = runs(repo)
    plain, before = legacy(out, rec)
    with open(runner.ARCHIVE / rec["run_id"] / "stoplogic.diag", "a") as f:
        f.write("INCONSISTENT seq=1009 begin=1010 gen=1\n")
    with pytest.raises(RunnerError, match="diag_sha256"):
        runner.rekey(out, say=lambda s: None)
    assert (out / "verdict.json").read_text() == before
    assert not (runner.ARCHIVE / rec["run_id"] / "salt.bin").exists()


REAL_ARCHIVE = runner.ARCHIVE   # read only, to copy from: no test writes to it


def early_dev_runs(base):
    """the early dev run folders: the ones whose verdict.json records no diag_commitment"""
    return [d for d in sorted(base.iterdir()) if (d / "verdict.json").is_file()
            and json.loads((d / "verdict.json").read_text(encoding="utf-8")).get("diag_commitment") is None]


# the development run folders are not in the published repository; this test skips without them
@pytest.mark.skipif(not (ROOT / "cases/SS-0001-ramp-sag/evidence/dev/runs").is_dir(),
                    reason="no development run folders in this checkout")
def test_cli_rejudge_refuses_the_early_dev_runs(tmp_path, monkeypatch):
    """R29 F4: the five early dev runs record no diag_commitment (their diagnostics were not archived): rejudge
    refuses them, also with a diag planted in the run folder and in the archive. Run on temp copies of the run
    folders and of their archive entries, so no test can rewrite a committed verdict or the real archive."""
    base = ROOT / "cases/SS-0001-ramp-sag/evidence/dev/runs"
    early = early_dev_runs(base)
    assert len(early) == 5
    case = tmp_path / "repo" / "cases" / "SS-0001-ramp-sag"
    shutil.copytree(ROOT / "cases/SS-0001-ramp-sag/sessions", case / "sessions")
    archive = tmp_path / "archive"
    archive.mkdir()
    for d in early:
        shutil.copytree(d, case / "evidence/dev/runs" / d.name)
        if (REAL_ARCHIVE / d.name).is_dir():
            shutil.copytree(REAL_ARCHIVE / d.name, archive / d.name)
    monkeypatch.setattr(runner, "ARCHIVE", archive)
    for d in early:
        copy = case / "evidence/dev/runs" / d.name
        before = (copy / "verdict.json").read_bytes()
        assert before == (d / "verdict.json").read_bytes()
        assert json.loads(before).get("diag_commitment") is None
        with pytest.raises(RunnerError, match="diag_commitment"):
            rejudge(copy, say=lambda s: None, root=tmp_path / "repo")
        planted = f"GEN gen=1 pid=1 run={d.name} rule=v1 fresh=1 restored_last=0\n"
        (copy / "stoplogic.diag").write_text(planted)
        (archive / d.name).mkdir(exist_ok=True)
        (archive / d.name / "stoplogic.diag").write_text(planted)
        with pytest.raises(RunnerError, match="diag_commitment"):
            rejudge(copy, say=lambda s: None, root=tmp_path / "repo")
        with pytest.raises(SystemExit) as e:
            cli.main(["rejudge", str(copy)])
        assert e.value.code == runner.EXIT_RUNNER_ERROR
        assert (copy / "verdict.json").read_bytes() == before
        assert not (archive / d.name / "salt.bin").exists()
    assert [d.name for d in early_dev_runs(base)] == [d.name for d in early]


# ------------------------------------------------- R29 F4: rejudge needs the run's diag_commitment


@pytest.mark.parametrize("how", ["no diag_commitment key", "diag_commitment null"])
def test_rejudge_refuses_a_verdict_without_diag_commitment(repo, how):
    """Before F4 rejudge salted and committed whatever diag it found; now it refuses and changes nothing"""
    rec = go(repo, FakeVM())
    (out,) = runs(repo)
    old = json.loads((out / "verdict.json").read_text())
    if how == "no diag_commitment key":
        del old["diag_commitment"]
    else:
        old["diag_commitment"] = None
    (out / "verdict.json").write_text(json.dumps(old, indent=1) + "\n")
    before = (out / "verdict.json").read_bytes()
    salt = runner.ARCHIVE / rec["run_id"] / "salt.bin"
    assert (out / "stoplogic.diag").is_file() and (runner.ARCHIVE / rec["run_id"] / "stoplogic.diag").is_file()
    for _ in range(2):   # with the run's salt, and without any salt (none is made)
        with pytest.raises(RunnerError, match="diag_commitment"):
            rejudge(out, say=lambda s: None, root=repo)
        assert (out / "verdict.json").read_bytes() == before
        salt.unlink(missing_ok=True)
    assert not salt.exists()


# ------------------------------------------------- R29 F5: internal material of every run, in the archive only


def archived_names(run_id):
    return sorted(p.name for p in (runner.ARCHIVE / run_id).iterdir())


def test_run_archives_limiter_diag_and_err_files_never_into_the_run_folder(repo):
    vm = FakeVM(internal={**INTERNAL, "drive.err": "samestop-drive: MsgReply CMD: x\n", "notes.txt": "no\n",
                          "drive.err.old": "no\n"})
    rec = go(repo, vm)
    assert rec["result"] == "PASS", rec["reason"]
    (out,) = runs(repo)
    arch = runner.ARCHIVE / rec["run_id"]
    for name, text in {**INTERNAL, "drive.err": "samestop-drive: MsgReply CMD: x\n"}.items():
        assert (arch / name).read_text() == text, name
    assert not (arch / "notes.txt").exists() and not (arch / "drive.err.old").exists()
    assert not (arch / "invalid-detail.txt").exists()   # PASS: nothing to explain
    published = sorted(p.name for p in out.iterdir())
    assert not [n for n in published if n.endswith(".err") or n in ("limiter.diag", "invalid-detail.txt")]
    text = (out / "verdict.json").read_text()
    assert "limiter.diag" not in text and ".err" not in text and "invalid-detail" not in text


@pytest.mark.parametrize("internal", [{}, {"limiter.diag": ""}, {"drive.err": "x\n"}])
def test_run_without_some_internal_files_is_not_an_error(repo, internal):
    rec = go(repo, FakeVM(internal=internal))
    assert rec["result"] == "PASS", rec["reason"]
    assert set(internal) <= set(archived_names(rec["run_id"]))


def test_invalid_run_writes_its_internal_detail_into_the_archive_only(repo):
    """The published reason is the one R27 form reason; invalid-detail.txt names the line and the rule"""
    shape = DRIVE_LOG.replace(I_D, I_D + "DISCONNECT scoid=65539\n"
                              f"CLIENT role=limiter scoid=65539 pid={LIMITER_PID}\n")
    rec = go(repo, FakeVM(drive_log=shape))
    assert rec["result"] == "INVALID" and rec["reason"] == FORM and rec["withheld"] == [f"drive.log: {FORM}"]
    (out,) = runs(repo)
    detail = (runner.ARCHIVE / rec["run_id"] / "invalid-detail.txt").read_text()
    assert rec["run_id"] in detail and FORM in detail
    assert "drive.log" in detail and "DISCONNECT scoid=65539" in detail, detail
    assert not (out / "invalid-detail.txt").exists()
    text = (out / "verdict.json").read_text()
    assert "DISCONNECT" not in text and "detail" not in json.loads(text)


IP_ERR = "ssh: connect to host 192.0.2.38 port 22: Connection refused\n"
PUBLISHED_COLLECTION = ("sched.txt", "slm_before.txt", "slm_after.txt", "uname.txt", "status.json")


def test_published_collection_files_hold_no_stderr(repo):
    """Published collection files hold the command's stdout only; stderr goes to ARCHIVE/<run_id>/collect.err."""
    rec = go(repo, FakeVM(err_text=IP_ERR))
    assert rec["result"] == "PASS", rec["reason"]
    (out,) = runs(repo)
    for name in PUBLISHED_COLLECTION:
        text = (out / name).read_text()
        assert "192.0.2." not in text and "Connection refused" not in text, name
    err = (runner.ARCHIVE / rec["run_id"] / runner.COLLECT_ERR).read_text()
    assert set(re.findall(r"^== (.+?) \(exit status", err, re.M)) == {
        "slm_before.txt", "sched.txt before", "sched.txt after", "status.json shm", "status.json qpp", "slm_after.txt",
        "uname.txt"}
    assert IP_ERR.strip() in err
    assert not (out / runner.COLLECT_ERR).exists()


def test_unreadable_state_keeps_stderr_out_of_status_json(repo):
    rec = go(repo, FakeVM(err_text=IP_ERR, status_out=""))
    assert rec["result"] == "INVALID" and rec["reason"] == "stop logic state not read after the run"
    (out,) = runs(repo)
    assert json.loads((out / "status.json").read_text())["shm"] == {"shm": "unreadable", "error": ""}
    assert "192.0.2.38" in (runner.ARCHIVE / rec["run_id"] / runner.COLLECT_ERR).read_text()


# ------------------------------------------------- M4: one more scheduling sample when the first is off (pidin race)


@pytest.mark.parametrize("when", ["before", "after"])
def test_m4_second_sample_when_the_first_is_off(repo, when):
    vm = FakeVM(sched_off={when: 1})
    rec = go(repo, vm)
    assert rec["result"] == "PASS", rec["reason"]
    (out,) = runs(repo)
    text = (out / "sched.txt").read_text()
    assert text.count("WHEN before\n") == 1 and text.count("WHEN after\n") == 1
    section = text.split("WHEN after\n")[0 if when == "before" else 1]
    assert "samestop-drive      30f" in section
    assert "40r" in (runner.ARCHIVE / rec["run_id"] / f"sched-first-{when}.txt").read_text()
    other = "after" if when == "before" else "before"
    assert not (runner.ARCHIVE / rec["run_id"] / f"sched-first-{other}.txt").exists()
    assert vm.calls.count(runner.SCHED_CMD) == 3


def test_m4_still_off_in_the_second_sample_is_invalid(repo):
    vm = FakeVM(sched_off={"after": 2})
    rec = go(repo, vm)
    assert rec["result"] == "INVALID"
    assert rec["reason"] == "scheduling: samestop-drive ran off 30f on CPU0 (runmask 0x1) after the run"
    assert (runner.ARCHIVE / rec["run_id"] / "sched-first-after.txt").is_file()
    assert vm.calls.count(runner.SCHED_CMD) == 3


def test_m4_one_sample_each_when_on_scheduling(repo):
    vm = FakeVM()
    rec = go(repo, vm)
    assert rec["result"] == "PASS", rec["reason"]
    assert vm.calls.count(runner.SCHED_CMD) == 2
    assert not list((runner.ARCHIVE / rec["run_id"]).glob("sched-first-*"))


# ------------------------------------------------- R33: no observer in a batch run; one samestop process per VM


def det_runs(root, batch="det-1"):
    return sorted((root / "cases/SS-0001-ramp-sag/evidence" / batch / "runs").iterdir())


def test_r33_batch_run_refuses_while_sigtap_runs(repo):
    vm = FakeVM(sigtap="pre")
    with pytest.raises(runner.RunnerRefusal,
                       match=r"samestop-sigtap is running on t4; batch runs refuse an observer \(R33\)"):
        go(repo, vm, batch="det-1")
    assert not (repo / "cases/SS-0001-ramp-sag/evidence").exists()
    assert not any("samestop.ksh reset" in c for c in vm.calls)


def test_r33_dev_run_does_not_look_for_an_observer(repo):
    vm = FakeVM(sigtap="pre")
    rec = go(repo, vm)
    assert rec["result"] == "PASS", rec["reason"]
    assert rec["observer_forbidden"] is False
    assert runner.OBSERVER_CMD not in vm.calls


@pytest.mark.parametrize("when", ["before", "after"])
def test_r33_observer_seen_during_a_batch_run_is_invalid(repo, when):
    rec = go(repo, FakeVM(sigtap=when), batch="det-1")
    assert rec["result"] == "INVALID" and rec["reason"] == verdict.OBSERVER_REASON
    assert rec["observer_forbidden"] is True
    (out,) = det_runs(repo)
    assert json.loads((out / "verdict.json").read_text()) == rec


def test_r33_batch_run_records_the_observer_section(repo):
    vm = FakeVM()
    rec = go(repo, vm, batch="det-1")
    assert rec["result"] == "PASS", rec["reason"]
    assert rec["observer_forbidden"] is True
    assert vm.calls.count(runner.OBSERVER_CMD) == 1
    (out,) = det_runs(repo)
    assert (out / "sched.txt").read_text().count("NAME samestop-sigtap") == 2


def test_sched_cmd_ends_with_the_observer():
    assert runner.SCHED_CMD.endswith('echo "NAME samestop-sigtap"; ' + runner.OBSERVER_CMD)


class ObserverFirstVM(FakeVM):
    """The first scheduling answer of sample `first` shows the chain off its scheduling (the M4 case) and a
    samestop-sigtap thread; the second answer shows neither (an observer that ended between the two)."""

    def __init__(self, first, **kw):
        super().__init__(sched_off={first: 1}, **kw)
        self.first = first

    def answer(self, cmd):
        rc, out, err = super().answer(cmd)
        if cmd == runner.SCHED_CMD:
            when = "after" if self.replayed else "before"
            if when == self.first and self.sched_n[when] == 1:
                out = out.replace("NAME samestop-sigtap\n" + SIGTAP_ABSENT, "NAME samestop-sigtap\n" + SIGTAP_RUNNING)
        return rc, out, err


@pytest.mark.parametrize("when", ["before", "after"])
def test_r33_an_observer_in_the_first_sample_is_published_and_judged(repo, when):
    vm = ObserverFirstVM(when)
    rec = go(repo, vm, batch="det-1")
    assert rec["result"] == "INVALID" and rec["reason"] == verdict.OBSERVER_REASON
    (out,) = det_runs(repo)
    section = (out / "sched.txt").read_text().split("WHEN after\n")[0 if when == "before" else 1]
    assert f"{SIGTAP_PID:>9}   1 samestop-sigtap" in section
    assert vm.calls.count(runner.SCHED_CMD) == 2   # that first sample is the one published: no second one


@pytest.mark.parametrize("when", ["before", "after"])
def test_r33_dev_run_still_takes_the_second_sample(repo, when):
    vm = ObserverFirstVM(when)
    rec = go(repo, vm)
    assert rec["result"] == "PASS", rec["reason"]
    assert vm.calls.count(runner.SCHED_CMD) == 3
    assert "samestop-sigtap      8r" in (runner.ARCHIVE / rec["run_id"] / f"sched-first-{when}.txt").read_text()


class NoSsh:
    def __init__(self, rc):
        self.rc, self.calls = rc, []

    def read(self, cmd, timeout=60):
        self.calls.append(cmd)
        return self.rc, "", "ssh: connect to host 192.0.2.1 port 22: Connection refused\n"


@pytest.mark.parametrize("rc", [runner.SSH_FAILED, None])
def test_refuse_observer_when_ssh_fails(rc):
    t = NoSsh(rc)
    with pytest.raises(RunnerError, match="cannot check t1 for samestop-sigtap") as e:
        runner.refuse_observer(t, "t1")
    assert not isinstance(e.value, runner.RunnerRefusal)
    assert t.calls == [runner.OBSERVER_CMD]


def test_keep_stderr_never_raises(tmp_path, monkeypatch, capsys):
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("")
    monkeypatch.setattr(runner, "ARCHIVE", blocker / "archive")   # every write under it fails
    assert runner.keep_stderr("r1", "uname.txt", 1, "some stderr\n") is None
    assert "collect.err for r1 not written" in capsys.readouterr().err
    monkeypatch.setattr(runner, "ARCHIVE", tmp_path / "archive")
    runner.keep_stderr("r1", "uname.txt", 0, "  \n")   # nothing but blanks: nothing written
    assert not (tmp_path / "archive").exists()
    runner.keep_stderr("r1", "uname.txt", 1, "boom\n")
    assert (tmp_path / "archive/r1/collect.err").read_text() == "== uname.txt (exit status 1)\nboom\n\n"


def test_r33_rejudge_of_an_older_verdict_says_observer_allowed(repo):
    go(repo, FakeVM())
    (out,) = runs(repo)
    old = json.loads((out / "verdict.json").read_text())
    del old["observer_forbidden"]
    (out / "verdict.json").write_text(json.dumps(old, indent=1) + "\n")
    rec = rejudge(out, say=lambda s: None, root=repo)
    assert rec["observer_forbidden"] is False
    assert rec["result"] == old["result"] and rec["reason"] == old["reason"]


def test_cmd_run_refuses_a_vm_in_use(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(runner, "ARCHIVE", tmp_path / "archive")

    def no_run(*a, **kw):
        raise AssertionError("samestop run must refuse before it starts a run")
    monkeypatch.setattr(runner, "run", no_run)
    with runner.vm_lock("t4"):
        with pytest.raises(SystemExit) as e:
            cli.main(["run", "--rec", "ramp_sag", "--rule", "v1", "--vm", "t4"])
    assert e.value.code == runner.EXIT_USAGE == 2
    assert "VM t4 is in use by another samestop process" in capsys.readouterr().err
    assert (tmp_path / "archive/_locks/t4.lock").is_file()


def vm_root(tmp_path, monkeypatch, ips):
    """VMROOT with the VM folders of ips (name -> IP, None: no lease) and a tools folder; vm_ip answers from ips"""
    root = tmp_path / "qnxvm"
    for d in (*ips, "base", "tools"):
        (root / d).mkdir(parents=True)
    monkeypatch.setattr(runner, "VMROOT", str(root))
    asked = []

    def vm_ip(name):
        asked.append(name)
        if ips.get(name) is None:
            raise RunnerError(f"no IP address for VM {name}")
        return ips[name]
    monkeypatch.setattr(runner, "vm_ip", vm_ip)
    return asked


def test_vm_lock_is_one_lock_per_vm_however_it_is_named(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "ARCHIVE", tmp_path / "archive")
    asked = vm_root(tmp_path, monkeypatch, {"t1": "192.0.2.11", "t3": None, "t4": "192.0.2.14"})
    assert runner.vm_lock_key("t4") == "t4" and asked == []    # a name is the key as given, nothing asked
    assert runner.vm_lock_key("192.0.2.14") == "t4"
    assert runner.vm_lock_key("192.0.2.11") == "t1"
    assert runner.vm_lock_key("192.0.2.99") == "192.0.2.99"    # no VM here has it (t3 has no lease: skipped)
    assert set(asked) == {"t1", "t3", "t4"}                    # only tN folders are asked, never base or tools
    with runner.vm_lock("t4"):
        with pytest.raises(runner.RunnerRefusal, match="VM 192.0.2.14 .t4. is in use by another samestop process"):
            with runner.vm_lock("192.0.2.14"):
                pass
        with runner.vm_lock("192.0.2.11"), runner.vm_lock("192.0.2.99"):
            pass
    with runner.vm_lock("192.0.2.14"):
        with pytest.raises(runner.RunnerRefusal, match="VM t4 is in use"):
            with runner.vm_lock("t4"):
                pass
    assert sorted(p.name for p in (tmp_path / "archive/_locks").iterdir()) == ["192.0.2.99.lock", "t1.lock", "t4.lock"]


def test_target_takes_its_ip_from_vm_ip(tmp_path, monkeypatch):
    vm_root(tmp_path, monkeypatch, {"t4": "192.0.2.14", "t3": None})
    assert runner.Target("t4").ip == "192.0.2.14"
    assert runner.Target("192.0.2.50").ip == "192.0.2.50"
    with pytest.raises(RunnerError, match="no IP address for VM t3"):
        runner.Target("t3")


def test_cmd_run_exit_codes_and_lock_release(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(runner, "ARCHIVE", tmp_path / "archive")
    answers = iter([runner.RunnerRefusal("refused here"), runner.RunnerError("broken here"), {"result": "PASS"}])

    def fake_run(*a, **kw):
        x = next(answers)
        if isinstance(x, Exception):
            raise x
        return x
    monkeypatch.setattr(runner, "run", fake_run)
    argv = ["run", "--rec", "ramp_sag", "--rule", "v1", "--vm", "t4"]
    for want, words in ((2, "samestop run: refused here"), (4, "broken here")):
        with pytest.raises(SystemExit) as e:
            cli.main(argv)
        assert e.value.code == want
        assert words in capsys.readouterr().err
    with runner.vm_lock("t1"):   # another VM's lock does not stop a run on t4
        with pytest.raises(SystemExit) as e:
            cli.main(argv)
        assert e.value.code == 0
    for _ in range(2):           # every run released the t4 lock
        with runner.vm_lock("t4"):
            pass


def test_runner_error_writes_its_traceback_into_the_archive(repo):
    with pytest.raises(RunnerError):
        go(repo, FakeVM(fail_on="-i 127.0.0.1 -p 31415"))
    (out,) = runs(repo)
    v = json.loads((out / "verdict.json").read_text())
    detail = (runner.ARCHIVE / v["run_id"] / "invalid-detail.txt").read_text()
    assert "runner error (RuntimeError)" in detail and "ssh went away" in detail and "Traceback" in detail
    assert "ssh went away" not in (out / "verdict.json").read_text()
    assert set(INTERNAL) <= set(archived_names(v["run_id"]))   # still collected, best effort


@pytest.mark.parametrize("vm_kw,words", [({"arm": False}, "killat.log"), ({"not_ready": True}, "NOT READY")])
def test_aborted_run_writes_what_it_saw_into_the_archive(repo, vm_kw, words):
    rec = go(repo, FakeVM(**vm_kw))
    assert rec["result"] == "INVALID"
    detail = (runner.ARCHIVE / rec["run_id"] / "invalid-detail.txt").read_text()
    assert rec["reason"] in detail and words in detail, detail
    assert set(INTERNAL) <= set(archived_names(rec["run_id"]))


def test_rejudge_to_invalid_adds_its_detail_to_the_archive(repo):
    rec = go(repo, FakeVM())
    (out,) = runs(repo)
    with open(out / "stoplogic.diag", "a") as f:
        f.write("INCONSISTENT seq=1009 begin=1010 gen=1\n")
    old = json.loads((out / "verdict.json").read_text())
    old["diag_commitment"] = runner.commitment(runner.run_salt(rec["run_id"]), out / "stoplogic.diag")
    (out / "verdict.json").write_text(json.dumps(old, indent=1) + "\n")
    again = rejudge(out, say=lambda s: None, root=repo)
    assert again["result"] == "INVALID" and again["reason"] == verdict.INPUT_CHECK_REASON   # R49
    detail = (runner.ARCHIVE / rec["run_id"] / "invalid-detail.txt").read_text()
    assert "rejudge" in detail and "1009" in detail, detail
    assert "consistency tripwire outside the kill window" in detail, detail
    assert "1009" not in (out / "verdict.json").read_text() and "tripwire" not in (out / "verdict.json").read_text()


def test_rejudge_of_a_copy_keeps_its_detail_next_to_the_copy(repo, tmp_path):
    """A run folder outside the repo's evidence tree (a temp copy) never writes into the real archive: its internal
    detail goes next to the copy, as <run_id>.invalid-detail.txt."""
    rec = go(repo, FakeVM(diag_extra="INCONSISTENT seq=3000 begin=3001 gen=2\n"))
    assert rec["result"] == "INVALID"
    (out,) = runs(repo)
    archived = runner.ARCHIVE / rec["run_id"] / "invalid-detail.txt"
    before, names = archived.read_bytes(), archived_names(rec["run_id"])
    copy_case = tmp_path / "copy" / "cases" / "SS-0001-ramp-sag"
    shutil.copytree(repo / "cases/SS-0001-ramp-sag", copy_case)
    cout = copy_case / "evidence/dev/runs" / out.name
    said = []
    again = rejudge(cout, say=said.append, root=repo)
    assert again["result"] == "INVALID" and again["reason"] == verdict.INPUT_CHECK_REASON
    assert archived.read_bytes() == before
    side = cout.parent / f"{out.name}.invalid-detail.txt"
    text = side.read_text()
    assert "rejudge" in text and "consistency tripwire outside the kill window" in text, text
    assert not (cout / "invalid-detail.txt").exists()
    assert any(str(side) in s for s in said), said
    assert archived_names(rec["run_id"]) == names
    # the run folder in the repo's own evidence tree still adds its block to the archive
    rejudge(out, say=lambda s: None, root=repo)
    assert archived.read_bytes() != before and archived.read_text().count("rejudge") == 1


def test_in_evidence_tree(repo, tmp_path):
    run_dir = repo / "cases/SS-0001-ramp-sag/evidence/b1/runs/b1-001-rs-v1-k1500-t1"
    assert runner.in_evidence_tree(run_dir, repo)
    assert not runner.in_evidence_tree(tmp_path / "x/cases/SS-0001-ramp-sag/evidence/b1/runs/b1-001-rs-v1-k1500-t1", repo)
    assert not runner.in_evidence_tree(repo / "cases/SS-0001-ramp-sag/evidence/b1", repo)
    assert not runner.in_evidence_tree(repo / "cases/SS-0001-ramp-sag/other/b1/runs/x", repo)


# R49: the input checks' INVALID runs publish one generic reason; the specific one is in the internal archive
R49_RUNS = [
    ("NOEVAL from=3100 to=3102 gen=2 cause=gap\n", None, "gap in evaluated frames outside the kill window"),
    ("INCONSISTENT seq=3000 begin=3001 gen=2\n", None, "consistency tripwire outside the kill window"),
    ("INCONSISTENT seq=2012 begin=2013 gen=2\n", None, "consistency tripwire near decision frame"),
    ("NOEVAL from=2008 to=2011 gen=2 cause=gap\n", None,
     "gap in evaluated frames covers the decision frame or the low stretch leading to it"),
    ("", 3000, "end of the replay not accounted for by the stop logic"),
    ("REOPEN gen=2 on=poll err=No such file or directory\n", 3000, "input lost, tail unreported"),
]


@pytest.mark.parametrize("diag,last_seq,former", R49_RUNS)
def test_r49_run_publishes_the_generic_reason_and_archives_the_specific_one(repo, diag, last_seq, former):
    status = None
    if last_seq is not None:
        status = json.dumps({"shm": "present", "run_id": "", "rule": "v1", "generation": 2, "latched": 1,
                             "stop_seq": 2010, "reason": "BATTERY_CRITICAL", "low_since_seq": 2010,
                             "last_seq": last_seq}) + "\n"
    rec = go(repo, FakeVM(diag_extra=diag, status_out=status))
    assert rec["result"] == "INVALID" and rec["reason"] == verdict.INPUT_CHECK_REASON
    (out,) = runs(repo)
    published = "".join(p.read_text(encoding="utf-8") for p in out.iterdir() if p.name != "stoplogic.diag")
    assert not re.search(r"\b(frames?|gaps?|tripwire|tail|accounted|evaluated)\b", published, re.I)
    detail = (runner.ARCHIVE / rec["run_id"] / "invalid-detail.txt").read_text()
    assert f"reason {verdict.INPUT_CHECK_REASON}\n" in detail and former in detail, detail


def test_r54_late_kill_run_publishes_the_generic_reason_and_archives_the_specific_one(repo):
    """R54: generation 1 went on past the sample kill-at saw; the run folder says only that the kill did not land where
    the run planned it, the specific reason is in the internal archive"""
    rec = go(repo, FakeVM(diag_extra="INCONSISTENT seq=1502 begin=1503 gen=1\n"))
    assert rec["result"] == "INVALID" and rec["reason"] == verdict.KILL_LATE_REASON
    (out,) = runs(repo)
    published = "".join(p.read_text(encoding="utf-8") for p in out.iterdir() if p.name != "stoplogic.diag")
    assert "landed late" not in published and "went on past" not in published
    detail = (runner.ARCHIVE / rec["run_id"] / "invalid-detail.txt").read_text()
    assert f"reason {verdict.KILL_LATE_REASON}\n" in detail, detail
    assert "kill landed late: the killed generation went on past the sample kill-at saw" in detail, detail


def reset_err_problems(xml, ksh):
    """what the static reset check finds wrong in samestop.xml / samestop.ksh text: [] when every .err file the runner
    archives starts anew at reset"""
    problems = []
    errs = {Path(p).name for p in re.findall(r"<SLM:stderr\b[^>]*>\s*(.*?)\s*</SLM:stderr>", xml, re.S)}
    if errs != {"qpp.err", "connector.err", "drive.err", "limiter.err", "stoplogic.err"}:
        problems.append(f"samestop.xml stderr files: {sorted(errs)}")
    words = re.findall(r'^RUNERRS="([^"]*)"$', ksh, re.M)
    if len(words) != 1:
        problems.append(f"{len(words)} RUNERRS= lines")
    elif sorted(words[0].split()) != sorted(errs - {"qpp.err"} | {"killat.err"}):
        problems.append(f"RUNERRS lists {words[0]}")
    # RUNERRS is defined AND used: the reset loop empties RUNLOGS and RUNERRS
    if not re.search(r"^\s*for n in \$RUNLOGS \$RUNERRS; do$", ksh, re.M):
        problems.append("the reset loop does not empty $RUNERRS")
    if len(re.findall(r"\$RUNERRS\b", ksh)) != 1:
        problems.append("$RUNERRS is not used once, in the reset loop")
    if not re.search(r"^\s*rm -f \$L/qpp\.err$", ksh, re.M):
        problems.append("qpp.err is not removed")
    return problems


def test_reset_starts_every_err_file_anew():
    """Every .err file the runner archives starts anew at reset, so a run's archived .err files are its own (there
    is no ksh harness here; Task 11 checks it on the target): the services' stderr files of samestop.xml but qpp's,
    plus kill-at's, are emptied with RUNLOGS; qpp.err (qpp still runs then) is removed."""
    xml = (ROOT / "target/etc/samestop.xml").read_text(encoding="utf-8")
    ksh = (ROOT / "target/etc/samestop.ksh").read_text(encoding="utf-8")
    assert reset_err_problems(xml, ksh) == []
    assert "logs/killat.err" in (ROOT / "host/samestop/runner.py").read_text(encoding="utf-8")


@pytest.mark.parametrize("old,new", [
    ("for n in $RUNLOGS $RUNERRS; do", "for n in $RUNLOGS; do"),        # defined, never used
    ("for n in $RUNLOGS $RUNERRS; do", "for n in $RUNLOGS $RUNERR; do"),  # a misspelt use
    ("rm -f $L/qpp.err\n", "\n"),
    ('RUNERRS="stoplogic.err ', 'RUNERRS="'),
])
def test_reset_check_fails_on_a_broken_script(old, new):
    xml = (ROOT / "target/etc/samestop.xml").read_text(encoding="utf-8")
    ksh = (ROOT / "target/etc/samestop.ksh").read_text(encoding="utf-8")
    assert ksh.count(old) == 1
    assert reset_err_problems(xml, ksh.replace(old, new)) != []


# ------------------------------------------------- R29 F6: a read over ssh is tried once more if ssh cannot connect

FAKE_SSH = r"""#!/bin/bash
# fake ssh: the last argument is the remote command; the first $FAIL_TIMES tries of each command exit 255
cmd="${@: -1}"
key=$(printf '%s' "$cmd" | sha256sum | cut -c1-16)
n=$(cat "$SSH_STATE/$key" 2>/dev/null || echo 0)
n=$((n + 1))
echo "$n" > "$SSH_STATE/$key"
printf '%s\n' "$cmd" >> "$SSH_STATE/calls"
if [ "$n" -le "$FAIL_TIMES" ]; then echo "ssh: connect to host: Connection refused" >&2; exit 255; fi
case "$cmd" in
  "cat /tmp/samestop/logs/missing.log") echo "cat: missing.log: No such file or directory" >&2; exit 1 ;;
  "ls /tmp/samestop/logs") printf 'drive.log\ndrive.err\nlimiter.diag\nstoplogic.log\n' ;;
  cat\ *) printf 'text of %s\n' "${cmd#cat }" ;;
esac
exit 0
"""


@pytest.fixture
def fake_ssh(tmp_path, monkeypatch):
    bindir, state = tmp_path / "bin", tmp_path / "ssh-state"
    bindir.mkdir()
    state.mkdir()
    (bindir / "ssh").write_text(FAKE_SSH)
    (bindir / "ssh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.setenv("SSH_STATE", str(state))
    monkeypatch.setenv("FAIL_TIMES", "0")
    monkeypatch.setattr(runner, "ARCHIVE", tmp_path / "archive")

    def calls():
        f = state / "calls"
        return f.read_text().splitlines() if f.is_file() else []
    return calls


@pytest.mark.parametrize("fails,want,tries", [(0, "text of /tmp/samestop/logs/drive.log\n", 1),
                                              (1, "text of /tmp/samestop/logs/drive.log\n", 2),
                                              (2, None, 2), (5, None, 2)])
def test_cat_tries_once_more_when_ssh_cannot_connect(fake_ssh, monkeypatch, fails, want, tries):
    monkeypatch.setenv("FAIL_TIMES", str(fails))
    t = runner.Target("192.0.2.1")
    assert t.cat("/tmp/samestop/logs/drive.log") == want
    assert fake_ssh() == ["cat /tmp/samestop/logs/drive.log"] * tries


def test_a_missing_file_is_not_tried_again(fake_ssh):
    t = runner.Target("192.0.2.1")
    assert t.cat("/tmp/samestop/logs/missing.log") is None
    assert fake_ssh() == ["cat /tmp/samestop/logs/missing.log"]


def test_a_command_that_changes_the_target_is_never_tried_again(fake_ssh, monkeypatch):
    monkeypatch.setenv("FAIL_TIMES", "1")
    t = runner.Target("192.0.2.1")
    assert t.sh("ksh /tmp/samestop/samestop.ksh reset r v1")[0] == 255
    assert fake_ssh() == ["ksh /tmp/samestop/samestop.ksh reset r v1"]


def test_collect_tries_every_read_once_more_when_ssh_cannot_connect(fake_ssh, monkeypatch, tmp_path):
    monkeypatch.setenv("FAIL_TIMES", "1")
    out = tmp_path / "run"
    out.mkdir()
    runner.collect(runner.Target("192.0.2.1"), out, "rs-v1-k1500-t4-20261211T093012")
    assert (out / "stoplogic.log").read_text() == "text of /tmp/samestop/logs/stoplogic.log\n"
    arch = runner.ARCHIVE / "rs-v1-k1500-t4-20261211T093012"
    assert (arch / "drive.log").read_text() == "text of /tmp/samestop/logs/drive.log\n"
    assert (arch / "limiter.diag").read_text() == "text of /tmp/samestop/logs/limiter.diag\n"
    assert (arch / "drive.err").read_text() == "text of /tmp/samestop/logs/drive.err\n"
    calls = fake_ssh()
    # the fake answers the scheduling sample with nothing (off the chain): a second sample, tried twice as well
    assert calls.count(runner.SCHED_CMD) == 3, calls
    assert calls and all(calls.count(c) == 2 for c in calls if c != runner.SCHED_CMD), calls


# ------------------------------------------------------------- children of the batch in sessions of their own

_SIGNAL_PROBE = r"""
import signal, subprocess, sys
sys.path.insert(0, sys.argv[1])
from samestop import runner
got = []
signal.signal(signal.SIGINT, lambda s, f: got.append(s))
run = runner.child_run if sys.argv[3] == "helper" else subprocess.run
r = run(["sh", "-c", "touch " + sys.argv[2] + "; sleep 1; echo finished"], stdin=subprocess.DEVNULL,
        capture_output=True, text=True)
print(r.returncode, r.stdout.strip() or "-", len(got))
"""


@pytest.mark.parametrize("how,want", [("helper", "0 finished 1"), ("plain", f"-{2} - 1")])
def test_a_group_signal_reaches_the_samestop_process_but_not_its_children(tmp_path, how, want):
    """A terminal Ctrl-C (SIGINT to the foreground process group) lets a child started through child_run finish its
    command; the samestop process gets the signal (its handler decides). A plain child (the control) dies of it."""
    import subprocess
    import signal
    import time
    script, marker = tmp_path / "probe.py", tmp_path / "child-started"
    script.write_text(_SIGNAL_PROBE, encoding="utf-8")
    p = subprocess.Popen([os.sys.executable, str(script), str(ROOT / "host"), str(marker), how],
                         stdout=subprocess.PIPE, text=True, start_new_session=True)   # its own process group
    try:
        end = time.monotonic() + 10
        while not marker.exists() and time.monotonic() < end:
            time.sleep(0.02)
        assert marker.exists()
        os.killpg(p.pid, signal.SIGINT)
        out, _ = p.communicate(timeout=10)
    finally:
        if p.poll() is None:
            p.kill()
    assert out.strip() == want


def test_runner_children_start_in_sessions_of_their_own(monkeypatch, tmp_path):
    """ssh (Target.sh, Target.read), the deploy script, git (git_state) and the VM helper (vm_ip) all start through
    child_run, so a group signal reaches only the samestop process"""
    import subprocess
    seen = []

    def fake_run(argv, **kw):
        seen.append((Path(argv[0]).name if argv[0] != "bash" else Path(argv[1]).name, kw.get("start_new_session")))
        text = kw.get("text") or kw.get("encoding")
        out = "192.0.2.7\n" if argv[0] == "bash" and argv[1].endswith("vm.sh") else ""
        return subprocess.CompletedProcess(argv, 0, out if text else out.encode(), "" if text else b"")
    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    assert runner.vm_ip("t9") == "192.0.2.7"
    t = runner.Target("192.0.2.7")
    t.sh("true")
    t.read("true")
    runner.git_state(tmp_path)
    runner.deploy("t9", t, lambda s: None, root=tmp_path)
    assert {name for name, _ in seen} == {"vm.sh", "ssh", "git", "deploy.sh"}, seen
    assert all(s is True for _, s in seen), seen


def test_run_refuses_when_the_git_state_cannot_be_read(repo, monkeypatch):
    """git failed (None, e.g. a git process killed by a signal): a runner error before the run folder exists, never a
    verdict with git_commit null"""
    monkeypatch.setattr(runner, "git_state", lambda root=None: (None, None))
    with pytest.raises(RunnerError, match="git"):
        go(repo, FakeVM())
    assert not (repo / "cases/SS-0001-ramp-sag/evidence/dev").exists()
    monkeypatch.setattr(runner, "git_state", lambda root=None: ("a" * 40, None))
    with pytest.raises(RunnerError, match="git"):
        go(repo, FakeVM())
    assert not (repo / "cases/SS-0001-ramp-sag/evidence/dev").exists()
