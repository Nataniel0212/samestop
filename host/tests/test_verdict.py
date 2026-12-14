"""verdict.judge on literal log snippets in the formats the target writes.

stoplogic.log  (target/stoplogic/main.c, stdout):  START / STOP / END
stoplogic.diag (target/stoplogic/main.c, ss_diag): GEN / NOEVAL / INCONSISTENT / REOPEN / WAIT / STALE ...
killat.log     (target/samestopctl/samestopctl.c): ARM / KILL / NOKILL
sched.txt      (host/samestop/runner.py):          WHEN / NAME markers around pidin -p <name> -F "%a %b %N %p %i"
sched_profile  (host/samestop/runner.py):          the run's scheduling profile (absent: 1, the chain without the limiter)
shm           samestopctl status (one JSON line), read after the run
qpp            samestopctl get <Robot/Path>, read after the run
"""
import json
import re
import shutil
from pathlib import Path

import pytest

from samestop import runner, verdict
from samestop.verdict import judge, merge_ranges

ROOT = Path(__file__).resolve().parents[2]
EXPECTED = json.load(open(ROOT / "cases" / "SS-0001-ramp-sag" / "sessions" / "expected.json", encoding="utf-8"))
RS, SL = EXPECTED["ramp_sag"], EXPECTED["sustained_low"]
RUN = "rs-v1-k1500-t4-20261211T090000"
PID1, PID2, PID3 = 145711131, 146800671, 147849247

ARM_1500 = "ARM requested=1500 policy=RR prio=20 runmask=0x2 target_pid=145711131\n"
KILL_1500 = ARM_1500 + "KILL requested=1500 actual=1500 pid=145711131\n"
ARM_2500 = "ARM requested=2500 policy=RR prio=20 runmask=0x2 target_pid=145711131\n"
KILL_2500 = ARM_2500 + "KILL requested=2500 actual=2500 pid=145711131\n"

DRIVE = ("START pid=145649690 name=/dev/name/local/samestop-drive policy=FIFO prio=30 runmask=0x1\n"
         "CLIENT role=stoplogic scoid=65537 pid=145711131 gen=1\n"
         "DISCONNECT scoid=65537\n"
         "STATE from=IDLE to=HOLD seq=1500 cause=disconnect\n"
         "CLIENT role=stoplogic scoid=65538 pid=146800671 gen=2\n"
         "STATE from=HOLD to=IDLE seq=1500 cause=safety_run\n")


def start(gen, pid, rule="v1", policy="FIFO", prio=40, runmask="0x1", latched=0, stop_seq=0, low_since=0, run=RUN):
    return (f"START run={run} gen={gen} pid={pid} rule={rule} policy={policy} prio={prio} runmask={runmask} "
            f"restored_latched={latched} stop_seq={stop_seq} low_since={low_since}\n")


def stop(gen, seq, v="41.979", reason="BATTERY_CRITICAL", run=RUN, ack=None):
    """the STOP line as samestop-stoplogic prints it since R31 (no ack= field); ack="drive" or "none": the older form
    that every STOP line of the committed evidence has"""
    tail = f" ack={ack}" if ack is not None else ""
    return f"STOP run={run} gen={gen} seq={seq} t_rec_ms={seq * 20} reason={reason} v={v}{tail}\n"


def gen_line(gen, pid, rule="v1", fresh=0, run=RUN, last=None):
    """restored_last: the state block's last_seq when the process opened it (0 fresh; default 1500 for a restart)"""
    if last is None:
        last = 0 if gen == 1 else 1500
    return f"GEN gen={gen} pid={pid} run={run} rule={rule} fresh={fresh} restored_last={last}\n"


QPP_PID, CONN_PID, DRIVE_PID = 155349016, 155480089, 155512858
DRIVE_PID2 = 155611165   # a restarted drive
LIMITER_PID, LIMITER_PID2 = 155545627, 155578396
LIMITER_START = "START pid=155545627 policy=FIFO prio=35 runmask=0x1 inherit=0x1\n"    # limiter.log, profile 2
LIMITER_START2 = "START pid=155578396 policy=FIFO prio=35 runmask=0x1 inherit=0x1\n"   # a restarted limiter
# drive.log of a profile-2 run in the drive's own format (target/drive/drive_model.c drive_state_line), kill at 1500
DRIVE_P2_HEAD = ("START pid=155512858 name=/dev/name/local/samestop-drive policy=FIFO prio=30 runmask=0x1 inherit=0x1\n"
                 "PUBLISH policy=RR prio=9 runmask=0x1 inherit=0x1\n"
                 "CLIENT role=limiter scoid=65538 pid=155545627\n"
                 "CLIENT role=stoplogic scoid=65539 pid=145711131 gen=1\n"
                 "STATE from=IDLE to=DRIVE seq=1 cause=cmd\n")
DRIVE_P2_KILL = ("DISCONNECT scoid=65539\n"
                 "STATE from=DRIVE to=HOLD cause=disconnect\n"
                 "CLIENT role=stoplogic scoid=65540 pid=146800671 gen=2\n"
                 "STATE from=HOLD to=DRIVE cause=safety_run gen=2\n")
DRIVE_P2_STOPPED = "STATE from=DRIVE to=STOPPED seq=2010 cause=safety_stop\n"
DRIVE_P2_IDLE_END = "STATE from=DRIVE to=IDLE seq=4499 cause=idle\n"     # CMD ended with the last frame (v2)
STALL = "STATE from=DRIVE to=IDLE seq=700 cause=idle\nSTATE from=IDLE to=DRIVE seq=700 cause=cmd\n"


def pidin(name, pid, threads):
    """pidin -p <name> -F "%a %b %N %p %i" as the target prints it; threads = [(tid, prio, runmask), ...]"""
    out = f"NAME {name}\n     pid tid name               prio \n"
    for tid, prio, mask in threads:
        out += f"{pid:>9} {tid:>3} {name:<19} {prio:>3} \n\tRunmask     : 0x{mask:08x}\n\tInherit Mask: 0x{mask:08x}\n"
    return out + "\n"


SIGTAP_PID = 222355485
# pidin -p samestop-sigtap -F "%a %b %N %p %i" on t4 while no samestop-sigtap runs: its stdout (Task 11 probe)
SIGTAP_ABSENT = "     pid tid name               prio \n"


def sched(before=PID1, after=PID2, profile=1, limiter_pids=(LIMITER_PID, LIMITER_PID),
          drive_pids=(DRIVE_PID, DRIVE_PID), observer=None, **over):
    """sched.txt: the replay chain sampled before the replay (generation 1) and after the run (last generation).
    profile 2 (runner.SCHED_PROFILE): the drive's 9r publish thread and samestop-limiter at 35f are in the chain,
    the limiter with limiter_pids[0] before and limiter_pids[1] after. samestop-drive: drive_pids[0] before,
    drive_pids[1] after.
    observer: None (runs before R33: no observer section), or (before, after) booleans: a last NAME samestop-sigtap
    section in each sample, with one 8r thread on CPU1 when true and the absent form (SIGTAP_ABSENT) when false.
    over: name -> [(tid, prio, runmask), ...] replaces that process's threads in both samples."""
    chain = {"qpp": (QPP_PID, [(1, "10r", 1), (2, "10r", 1), (3, "40r", 1), (5, "20r", 1)]),
             "playback-connector": (CONN_PID, [(1, "10r", 1), (2, "10r", 1)]),
             "samestop-drive": (DRIVE_PID, [(1, "30f", 1)])}
    if profile == 2:
        chain["samestop-drive"] = (DRIVE_PID, [(1, "30f", 1), (2, "9r", 1)])
        chain["samestop-limiter"] = (None, [(1, "35f", 1)])
    text = ""
    for i, (when, sl) in enumerate((("before", before), ("after", after))):
        text += f"WHEN {when}\n"
        for name, (pid, threads) in chain.items():
            if name == "samestop-limiter":
                pid = limiter_pids[i]
            elif name == "samestop-drive":
                pid = drive_pids[i]
            text += pidin(name, pid, over.get(name, threads))
        text += pidin("samestop-stoplogic", sl, over.get("samestop-stoplogic", [(1, "40f", 1)]))
        if observer is not None:
            text += (pidin("samestop-sigtap", SIGTAP_PID, [(1, "8r", 2)]) if observer[i]
                     else "NAME samestop-sigtap\n" + SIGTAP_ABSENT)
    return text


def shm(gen=2, latched=1, stop_seq=2010, low_since=2010, last_seq=4499, rule="v1", run=RUN):
    return {"shm": "present", "run_id": run, "rule": rule, "generation": gen, "latched": latched,
            "stop_seq": stop_seq, "reason": "BATTERY_CRITICAL" if latched else "NONE",
            "low_since_seq": low_since, "last_seq": last_seq}


def qpp(stop_seq=2010, final=4499):
    return {"Robot/Safety/StopSeq": str(stop_seq), "Robot/Safety/StopActive": "true" if stop_seq else "false",
            "Robot/Safety/StopReason": "BATTERY_CRITICAL" if stop_seq else "NONE", "Robot/Replay/Seq": str(final)}


def v1_kill1500(**over):
    """ramp_sag, rule v1, kill at 1500: gen 2 comes back and stops at 2010."""
    logs = {
        "run_id": RUN,
        "stoplogic.log": start(1, PID1) + start(2, PID2) + stop(2, 2010),
        "stoplogic.diag": gen_line(1, PID1, fresh=1) + gen_line(2, PID2) + "NOEVAL from=1501 to=1504 gen=2 cause=restart\n",
        "killat.log": KILL_1500,
        "drive.log": DRIVE + "STATE from=IDLE to=STOPPED seq=2010 cause=safety_stop\n",
        "sched.txt": sched(),
        "shm": shm(),
        "qpp": qpp(),
        "playback_rc": 0,
        "session_last_seq": 4499,
    }
    logs.update(over)
    return logs


V2RUN = "rs-v2-k1500-t4-20261211T090000"


def v2_ramp_kill1500(**over):
    """ramp_sag, rule v2, kill at 1500: no stop anywhere."""
    run = V2RUN
    logs = {
        "run_id": run,
        "stoplogic.log": start(1, PID1, "v2", run=run) + start(2, PID2, "v2", run=run),
        "stoplogic.diag": (gen_line(1, PID1, "v2", fresh=1, run=run) + gen_line(2, PID2, "v2", run=run)
                           + "NOEVAL from=1501 to=1503 gen=2 cause=restart\n"),
        "killat.log": KILL_1500,
        "drive.log": DRIVE,
        "sched.txt": sched(),
        "shm": shm(latched=0, stop_seq=0, low_since=0, rule="v2", run=run),
        "qpp": qpp(stop_seq=0),
        "playback_rc": 0,
        "session_last_seq": 4499,
    }
    logs.update(over)
    return logs


def v2_diag(*lines):
    return gen_line(1, PID1, "v2", fresh=1, run=V2RUN) + gen_line(2, PID2, "v2", run=V2RUN) + "".join(lines)


def is_invalid(v, words):
    assert v["result"] == "INVALID", v
    assert words in v["reason"], v["reason"]


def is_input_invalid(args, words):
    """R49: an INVALID the stop logic's input checks cause publishes only INPUT_CHECK_REASON; the specific reason (with
    these words) goes to the detail, which the runner keeps in the internal archive (invalid-detail.txt)"""
    detail = []
    v = judge(*args, detail=detail)
    assert v["result"] == "INVALID" and v["reason"] == verdict.INPUT_CHECK_REASON, v
    assert len(detail) == 1 and words in detail[0], detail
    return detail[0]


def is_kill_invalid(args, words):
    """R54: a kill that did not land where the run planned it publishes only KILL_LATE_REASON; the specific reason (with
    these words) goes to the detail, which the runner keeps in the internal archive (invalid-detail.txt)"""
    detail = []
    v = judge(*args, detail=detail)
    assert v["result"] == "INVALID" and v["reason"] == verdict.KILL_LATE_REASON, v
    assert len(detail) == 1 and words in detail[0], detail
    return detail[0]


def is_final_state_invalid(args, words):
    """R66: QPP's signals not read after the run publish only FINAL_STATE_REASON; the specific reason (with these
    words) goes to the detail, which the runner keeps in the internal archive (invalid-detail.txt)"""
    detail = []
    v = judge(*args, detail=detail)
    assert v["result"] == "INVALID" and v["reason"] == verdict.FINAL_STATE_REASON, v
    assert len(detail) == 1 and words in detail[0], detail
    return detail[0]


def _with_diag(base, line):
    def logs():
        x = base()
        x["stoplogic.diag"] += line
        return x
    return logs


# R49: every former input-check reason (published until now) -> (logs, expected, rule, kill)
R49_FORMER = {
    "gap in evaluated frames covers the decision frame or the low stretch leading to it":
        (_with_diag(v1_kill1500, "NOEVAL from=2008 to=2011 gen=2 cause=gap\n"), RS, "v1", 1500),
    "gap in evaluated frames covers a sample near or below 42.0 V":
        (_with_diag(v2_ramp_kill1500, "NOEVAL from=2015 to=2016 gen=2 cause=gap\n"), RS, "v2", 1500),
    "consistency tripwire near decision frame":
        (_with_diag(v1_kill1500, "INCONSISTENT seq=2012 begin=2013 gen=2\n"), RS, "v1", 1500),
    "consistency tripwire near a sample below 42.0 V":
        (_with_diag(v2_ramp_kill1500, "INCONSISTENT seq=2012 begin=2013 gen=2\n"), RS, "v2", 1500),
    "input lost, tail unreported":
        (lambda: v1_kill1500(**{"shm": shm(last_seq=3000), "stoplogic.diag": v1_kill1500()["stoplogic.diag"]
                                + "REOPEN gen=2 on=poll err=No such file or directory\n"}), RS, "v1", 1500),
    "end of the replay not accounted for by the stop logic":
        (lambda: v2_ramp_kill1500(shm=shm(latched=0, stop_seq=0, low_since=0, last_seq=1600, rule="v2", run=V2RUN)),
         RS, "v2", 1500),
    "consistency tripwire outside the kill window":
        (_with_diag(v1_kill1500, "INCONSISTENT seq=3000 begin=3001 gen=2\n"), RS, "v1", 1500),
    "gap in evaluated frames outside the kill window":
        (_with_diag(v1_kill1500, "NOEVAL from=3100 to=3102 gen=2 cause=gap\n"), RS, "v1", 1500),
}


@pytest.mark.parametrize("former", list(R49_FORMER))
def test_r49_input_checks_publish_the_generic_reason_and_keep_the_specific_one(former):
    build, exp, rule, kill = R49_FORMER[former]
    detail = is_input_invalid((build(), exp, rule, "ramp_sag", kill), former)
    assert detail.startswith(former + ":") or detail == former, detail
    assert verdict.INPUT_CHECK_REASON == ("a validity check of the stop logic's input failed (details kept in the "
                                          "internal archive)")


def _late_kill(actual, rule):
    """Requested at 1500, kill-at saw `actual`: past the decision sample (v1, 2600) or inside the low stretch (v2, 2012)"""
    def logs():
        run = RUN if rule == "v1" else V2RUN
        base = v1_kill1500 if rule == "v1" else v2_ramp_kill1500
        stoplog = (start(1, PID1, rule, run=run) + (stop(1, 2010) if rule == "v1" else "")
                   + start(2, PID2, rule, latched=1 if rule == "v1" else 0, stop_seq=2010 if rule == "v1" else 0,
                           low_since=2010 if rule == "v1" else 0, run=run))
        return base(**{"killat.log": ARM_1500 + f"KILL requested=1500 actual={actual} pid=145711131\n",
                       "stoplogic.log": stoplog,
                       "stoplogic.diag": gen_line(1, PID1, rule, fresh=1, run=run) + gen_line(2, PID2, rule, run=run)})
    return logs


# R54: every former "kill landed late" reason -> (logs, rule); published: KILL_LATE_REASON only
R54_KILL_LATE = {
    "kill landed late, past the decision sample": (_late_kill(2600, "v1"), "v1"),
    "kill landed late, inside a stretch near or below 42.0 V": (_late_kill(2012, "v2"), "v2"),
    "kill landed late: the killed generation went on past the sample kill-at saw":
        (lambda: v2_ramp_kill1500(**{"stoplogic.diag": gen_line(1, PID1, "v2", fresh=1, run=V2RUN)
                                     + "INCONSISTENT seq=1502 begin=1503 gen=1\n"
                                     + gen_line(2, PID2, "v2", run=V2RUN, last=1502)
                                     + "NOEVAL from=1503 to=1503 gen=2 cause=restart\n"}), "v2"),
    "kill landed late: the restarted generation restored a later sample than kill-at saw":
        (lambda: v2_ramp_kill1500(**{"stoplogic.diag": v2_diag().replace("restored_last=1500", "restored_last=1502")}),
         "v2"),
    "kill landed late: the restarted generation resumed after a later sample":
        (lambda: v1_kill1500(**{"stoplogic.diag": gen_line(1, PID1, fresh=1) + gen_line(2, PID2)
                                + "NOEVAL from=1600 to=1605 gen=2 cause=restart\n"}), "v1"),
}


@pytest.mark.parametrize("former", list(R54_KILL_LATE))
def test_r54_late_kills_publish_the_generic_reason_and_keep_the_specific_one(former):
    build, rule = R54_KILL_LATE[former]
    detail = is_kill_invalid((build(), RS, rule, "ramp_sag", 1500), former)
    assert detail.startswith(former + ":") or detail == former, detail
    assert "requested 1500" in detail, detail
    assert verdict.KILL_LATE_REASON == ("the kill did not land where the run planned it (details kept in the internal "
                                        "archive)")


def test_r54_replay_short_of_its_last_sample_publishes_the_input_check_reason():
    logs = v2_ramp_kill1500(qpp=qpp(stop_seq=0, final=1800),
                            shm=shm(latched=0, stop_seq=0, low_since=0, last_seq=1800, rule="v2", run=V2RUN))
    detail = is_input_invalid((logs, RS, "v2", "ramp_sag", 1500), "the replay did not reach its last sample")
    assert "1800" in detail and "4499" in detail, detail


@pytest.mark.parametrize("rc,former,shown", [(None, "playback-tool exit status not recorded", None),
                                              (1, "playback-tool did not finish the replay", "exit status 1")])
def test_r59_playback_tool_reasons_publish_the_input_check_reason_and_keep_the_specific_one(rc, former, shown):
    logs = v2_ramp_kill1500(playback_rc=rc)
    if rc is None:
        del logs["playback_rc"]
    detail = is_input_invalid((logs, RS, "v2", "ramp_sag", 1500), former)
    assert detail.startswith(former), detail
    if shown is not None:
        assert shown in detail, detail


def test_r59_no_published_invalid_reason_names_the_playback_tool():
    for r in _published_invalid_reasons():
        assert "playback" not in r, r


def _qpp_without(key):
    q = qpp()
    del q[key]
    return q


# R66: every way QPP's signals after the run go unread -> logs; published: FINAL_STATE_REASON only
R66_UNREAD = {
    "no QPP read": lambda: v1_kill1500(qpp=None),
    "StopSeq missing": lambda: v1_kill1500(qpp=_qpp_without("Robot/Safety/StopSeq")),
    "StopActive not true or false": lambda: v1_kill1500(qpp={**qpp(), "Robot/Safety/StopActive": "1"}),
    "StopReason empty": lambda: v1_kill1500(qpp={**qpp(), "Robot/Safety/StopReason": " "}),
    "Replay.Seq missing": lambda: v1_kill1500(qpp=_qpp_without("Robot/Replay/Seq")),
}


@pytest.mark.parametrize("case", list(R66_UNREAD))
def test_r66_qpp_signals_not_read_publish_the_final_state_reason_and_keep_the_specific_one(case):
    detail = is_final_state_invalid((R66_UNREAD[case](), RS, "v1", "ramp_sag", 1500),
                                    "QPP signals not read after the run")
    assert detail.startswith("QPP signals not read after the run"), detail
    assert verdict.FINAL_STATE_REASON == ("the run's final signal state was not collected (details kept in the "
                                          "internal archive)")


def test_r66_no_published_invalid_reason_says_qpp_signals_were_not_read():
    reasons = _published_invalid_reasons()
    for r in reasons:
        assert "QPP signals" not in r, r
    assert verdict.FINAL_STATE_REASON in reasons
    assert "stop in QPP but not in the stop logic log" in reasons   # R66 leaves this one as it is


def test_r54_no_published_invalid_reason_says_the_kill_landed_late_or_the_replay_fell_short():
    reasons = _published_invalid_reasons()
    for r in reasons:
        assert "landed late" not in r and "did not reach its last sample" not in r, r
    assert verdict.KILL_LATE_REASON in reasons and verdict.INPUT_CHECK_REASON in reasons


def _published_invalid_reasons():
    """every reason text verdict.py can publish for an INVALID (the first argument of each _invalid call, every branch)"""
    import ast
    tree = ast.parse((ROOT / "host/samestop/verdict.py").read_text(encoding="utf-8"))
    out = []

    def texts(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return [node.value]
        if isinstance(node, ast.JoinedStr):
            return ["".join(p.value if isinstance(p, ast.Constant) else "{}" for p in node.values)]
        if isinstance(node, ast.IfExp):
            return texts(node.body) + texts(node.orelse)
        if isinstance(node, ast.Name):
            return [getattr(verdict, node.id)]
        raise AssertionError(f"an _invalid reason verdict.py builds in a way this test does not read: {ast.dump(node)}")
    generic = {"_invalid_input": verdict.INPUT_CHECK_REASON, "_invalid_kill": getattr(verdict, "KILL_LATE_REASON", None)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "_invalid":
            out += texts(node.args[0])
        elif isinstance(node, ast.Call) and getattr(node.func, "id", None) in generic:
            out.append(generic[node.func.id])   # R49/R54: these publish their one generic reason
    return out


# what no published INVALID reason may name (R49): the stop logic's units of work ...
R49_UNIT_WORDS = ("frame", "gap", "tripwire", "evaluat")

# ... and what happened to them on the way in
R49_HANDLING_WORDS = ("deliver", "torn", "lost", "missed", "skipped", "dropped")


def test_r49_no_published_invalid_reason_names_frames_gaps_tripwires_or_delivery():
    reasons = _published_invalid_reasons() + [verdict.INPUT_CHECK_REASON]
    assert len(reasons) > 40 and "drive log not in the expected form" in reasons
    words = re.compile("|".join(R49_UNIT_WORDS + R49_HANDLING_WORDS), re.I)
    for r in reasons:
        assert not words.search(r), r


# ---------------------------------------------------------------- the brief's six


def test_pass_v1_kill1500():
    v = judge(v1_kill1500(), RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "PASS", v["reason"]
    assert v["stop_seq_log"] == 2010 and v["stop_seq_qpp"] == 2010 and v["expected"] == 2010
    assert v["stop_seq_source"] == "stop_line"
    assert v["kill_requested"] == 1500 and v["kill_actual"] == 1500
    assert v["restart_ok"] is True
    assert [(g["gen"], g["policy"], g["prio"], g["runmask"]) for g in v["generations"]] == [
        (1, "FIFO", 40, "0x1"), (2, "FIFO", 40, "0x1")]
    assert v["generations"][0]["pid"] == PID1 and v["generations"][1]["pid"] == PID2


@pytest.mark.parametrize("sched", [dict(prio=10), dict(policy="RR"), dict(runmask="0x3"), dict(prio=-1, policy="UNKNOWN")])
def test_verdict_invalid_when_restart_lost_priority(sched):
    logs = v1_kill1500(**{"stoplogic.log": start(1, PID1) + start(2, PID2, **sched) + stop(2, 2010)})
    v = judge(logs, RS, "v1", "ramp_sag", 1500)
    is_invalid(v, "FIFO 40")
    assert v["restart_ok"] is False


@pytest.mark.parametrize("first", [start(3, PID1), start(1, PID1, latched=1, stop_seq=2010, low_since=2010),
                                   start(1, PID1, low_since=1999)])
def test_verdict_invalid_when_first_start_not_fresh(first):
    logs = v1_kill1500(**{"stoplogic.log": first + start(2, PID2) + stop(2, 2010)})
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "not fresh")


def test_verdict_invalid_when_first_gen_block_not_fresh():
    """The diag GEN line says the shm block was kept from before the reset."""
    logs = v1_kill1500(**{"stoplogic.diag": gen_line(1, PID1, fresh=0) + gen_line(2, PID2)
                          + "NOEVAL from=1501 to=1504 gen=2 cause=restart\n"})
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "not fresh")


def test_verdict_invalid_when_gap_covers_decision_frame():
    """A kill that lands late: gen 2's restart gap covers the decision frame 2010, gen 2 then stops on 2013."""
    logs = v1_kill1500(**{
        "killat.log": ARM_1500 + "KILL requested=1500 actual=2004 pid=145711131\n",
        "stoplogic.log": start(1, PID1) + start(2, PID2) + stop(2, 2013, v="41.702"),
        "stoplogic.diag": gen_line(1, PID1, fresh=1) + gen_line(2, PID2, last=2004)
                          + "NOEVAL from=2005 to=2012 gen=2 cause=restart\n",
        "shm": shm(stop_seq=2013, low_since=2013),
        "qpp": qpp(stop_seq=2013),
    })
    is_input_invalid((logs, RS, "v1", "ramp_sag", 1500), "decision frame")  # not FAIL: 2010 was never evaluated


def test_fail_on_wrong_stop():
    logs = v1_kill1500(**{"stoplogic.log": start(1, PID1) + start(2, PID2) + stop(2, 2011),
                          "shm": shm(stop_seq=2011, low_since=2011), "qpp": qpp(stop_seq=2011)})
    v = judge(logs, RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "FAIL"
    assert v["stop_seq_log"] == 2011 and v["stop_seq_qpp"] == 2011 and v["expected"] == 2010
    assert "2011" in v["reason"] and "2010" in v["reason"]


def test_kill_after_latch_restores():
    """Kill at 2500, after the latch: gen 2 comes back stopped (restored_latched=1) and prints no second STOP."""
    logs = v1_kill1500(**{
        "killat.log": KILL_2500,
        "stoplogic.log": start(1, PID1) + stop(1, 2010) + start(2, PID2, latched=1, stop_seq=2010, low_since=2010),
        "stoplogic.diag": gen_line(1, PID1, fresh=1) + gen_line(2, PID2, last=2500) + "NOEVAL from=2501 to=2503 gen=2 cause=restart\n",
    })
    v = judge(logs, RS, "v1", "ramp_sag", 2500)
    assert v["result"] == "PASS", v["reason"]
    assert v["stop_seq_log"] == 2010 and v["stop_seq_qpp"] == 2010 and v["kill_actual"] == 2500
    assert v["stop_seq_source"] == "stop_line"
    assert v["generations"][1]["restored_latched"] == 1 and v["generations"][1]["stop_seq"] == 2010
    assert v["restart_ok"] is True


# ------------------------------------------------------ controller rulings


def test_stop_seq_from_restored_start_when_stop_line_missing():
    """Killed after the latch reached shm but before the STOP line was written: gen 2's START carries it."""
    logs = v1_kill1500(**{
        "killat.log": KILL_2500,
        "stoplogic.log": start(1, PID1) + start(2, PID2, latched=1, stop_seq=2010, low_since=2010),
        "stoplogic.diag": gen_line(1, PID1, fresh=1) + gen_line(2, PID2, last=2500) + "NOEVAL from=2501 to=2503 gen=2 cause=restart\n",
    })
    v = judge(logs, RS, "v1", "ramp_sag", 2500)
    assert v["result"] == "PASS", v["reason"]
    assert v["stop_seq_log"] == 2010 and v["stop_seq_source"] == "restored_start"


def test_stop_only_in_qpp_is_invalid():
    logs = v1_kill1500(**{"stoplogic.log": start(1, PID1) + start(2, PID2)})
    v = judge(logs, RS, "v1", "ramp_sag", 1500)
    is_invalid(v, "not in the stop logic log")
    assert v["stop_seq_log"] is None and v["stop_seq_qpp"] == 2010 and v["stop_seq_source"] == "qpp"


def test_verdict_invalid_when_start_rule_differs():
    """R12: the stop logic ran another rule than the one requested."""
    logs = v1_kill1500(**{"stoplogic.log": start(1, PID1, "v2") + start(2, PID2, "v2") + stop(2, 2010)})
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "rule")


def test_verdict_invalid_when_restart_not_observed_no_new_generation():
    logs = v1_kill1500(**{"stoplogic.log": start(1, PID1),
                          "stoplogic.diag": gen_line(1, PID1, fresh=1),
                          "shm": shm(gen=1, latched=0, stop_seq=0, low_since=0, last_seq=1500), "qpp": qpp(stop_seq=0)})
    v = judge(logs, RS, "v1", "ramp_sag", 1500)
    is_invalid(v, "restart not observed")
    assert v["restart_ok"] is False


def test_verdict_invalid_when_restart_not_observed_new_generation_silent():
    """Gen 2 printed START but neither reported a restart gap nor evaluated a frame after the kill."""
    logs = v2_ramp_kill1500(**{"stoplogic.diag": v2_diag()})
    logs["shm"] = dict(logs["shm"], last_seq=1500)
    is_invalid(judge(logs, RS, "v2", "ramp_sag", 1500), "restart not observed")


def test_restart_observed_by_gen2_evaluating_next_frame():
    """No restart gap at all: gen 2 handled the frame right after the kill (and every later one)."""
    v = judge(v2_ramp_kill1500(**{"stoplogic.diag": v2_diag()}), RS, "v2", "ramp_sag", 1500)
    assert v["result"] == "PASS", v["reason"]
    assert v["restart_ok"] is True


def test_pass_v2_ramp_sag_no_stop():
    v = judge(v2_ramp_kill1500(), RS, "v2", "ramp_sag", 1500)
    assert v["result"] == "PASS", v["reason"]
    assert v["stop_seq_log"] is None and v["stop_seq_qpp"] is None and v["expected"] is None


def test_v2_ramp_sag_gap_over_low_frame_is_invalid():
    """v2 ramp_sag has no decision frame: a gap may not cover any frame below 42.0 V."""
    logs = v2_ramp_kill1500()
    logs["stoplogic.diag"] += "NOEVAL from=2015 to=2016 gen=2 cause=gap\n"
    is_input_invalid((logs, RS, "v2", "ramp_sag", 1500), "below 42.0 V")


def test_v2_ramp_sag_stop_is_fail():
    logs = v2_ramp_kill1500()
    logs["stoplogic.log"] += stop(2, 2016, run=V2RUN)
    logs["qpp"] = qpp(stop_seq=2016)
    v = judge(logs, RS, "v2", "ramp_sag", 1500)
    assert v["result"] == "FAIL" and "no stop" in v["reason"]


def test_qpp_disagrees_with_log_is_fail():
    v = judge(v1_kill1500(qpp=qpp(stop_seq=0)), RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "FAIL"
    assert v["stop_seq_log"] == 2010 and v["stop_seq_qpp"] is None


@pytest.mark.parametrize("seq", [2012, 2010])
def test_inconsistent_inside_sensitive_range_is_invalid(seq):
    logs = v1_kill1500()
    logs["stoplogic.diag"] += f"INCONSISTENT seq={seq} begin={seq + 1} gen=2\n"
    is_input_invalid((logs, RS, "v1", "ramp_sag", 1500), "consistency tripwire near decision frame")


def test_pass_v2_sustained_low_kill1500():
    run = "sl-v2-k1500-t4-20261211T090000"
    logs = {
        "run_id": run,
        "stoplogic.log": (start(1, PID1, "v2", run=run) + start(2, PID2, "v2", run=run)
                          + stop(2, 2103, v="41.512", run=run)),
        "stoplogic.diag": (gen_line(1, PID1, "v2", fresh=1, run=run) + gen_line(2, PID2, "v2", run=run)
                           + "NOEVAL from=1501 to=1505 gen=2 cause=restart\n"),
        "killat.log": KILL_1500, "drive.log": DRIVE, "sched.txt": sched(),
        "shm": shm(stop_seq=2103, low_since=2003, rule="v2", run=run), "qpp": qpp(stop_seq=2103),
        "playback_rc": 0, "session_last_seq": 4499,
    }
    v = judge(logs, SL, "v2", "sustained_low", 1500)
    assert v["result"] == "PASS", v["reason"]
    assert v["stop_seq_log"] == 2103 and v["stop_seq_qpp"] == 2103
    logs["stoplogic.diag"] += "NOEVAL from=2100 to=2104 gen=2 cause=gap\n"
    is_input_invalid((logs, SL, "v2", "sustained_low", 1500), "decision frame")


# ------------------------------------------------- R16: diag lines outside the kill window


def test_r16_inconsistent_before_the_kill_is_invalid():
    """A tripwire in gen 1, far from the kill and any low sample."""
    logs = v2_ramp_kill1500(**{"stoplogic.diag": (gen_line(1, PID1, "v2", fresh=1, run=V2RUN)
                                                  + "INCONSISTENT seq=1009 begin=1010 gen=1\n"
                                                  + gen_line(2, PID2, "v2", run=V2RUN))})
    is_input_invalid((logs, RS, "v2", "ramp_sag", 1500), "consistency tripwire outside the kill window")


@pytest.mark.parametrize("line", ["NOEVAL from=3100 to=3102 gen=2 cause=gap\n",
                                  "NOEVAL from=4000 to=4000 gen=2 cause=read err=I/O error\n",
                                  "NOEVAL from=1200 to=1203 gen=1 cause=gap\n",
                                  "NOEVAL from=1499 to=1499 gen=1 cause=tail\n"])
def test_r16_gap_outside_the_kill_window_is_invalid(line):
    logs = v1_kill1500()
    logs["stoplogic.diag"] += line
    is_input_invalid((logs, RS, "v1", "ramp_sag", 1500), "gap in evaluated frames outside the kill window")


@pytest.mark.parametrize("seq", [1510, 3000])
def test_r16_inconsistent_after_the_new_generation_evaluated_is_invalid(seq):
    """Gen 2 reported 1501..1504 and then evaluated 1505..: a tripwire later is not the kill's doing."""
    logs = v1_kill1500()
    logs["stoplogic.diag"] += f"INCONSISTENT seq={seq} begin={seq + 1} gen=2\n"
    is_input_invalid((logs, RS, "v1", "ramp_sag", 1500), "consistency tripwire outside the kill window")


@pytest.mark.parametrize("diag", [
    # right after the restart gap: the first frames gen 2 handled, before it evaluated one
    v2_diag("NOEVAL from=1501 to=1503 gen=2 cause=restart\n", "INCONSISTENT seq=1504 begin=1505 gen=2\n",
            "NOEVAL from=1505 to=1505 gen=2 cause=read err=I/O error\n"),
    # gen 2 back in time for the next frame (no restart gap), that frame tripped
    v2_diag("INCONSISTENT seq=1501 begin=1502 gen=2\n"),
    # gen 1 still evaluated 1501, gen 2's first frame 1502 tripped
    v2_diag("INCONSISTENT seq=1502 begin=1503 gen=2\n"),
    # the killed generation tripped on the kill frame itself
    gen_line(1, PID1, "v2", fresh=1, run=V2RUN) + "INCONSISTENT seq=1500 begin=1501 gen=1\n"
    + gen_line(2, PID2, "v2", run=V2RUN) + "NOEVAL from=1500 to=1502 gen=2 cause=restart\n",
])
def test_r16_lines_inside_the_kill_window_are_fine(diag):
    v = judge(v2_ramp_kill1500(**{"stoplogic.diag": diag}), RS, "v2", "ramp_sag", 1500)
    assert v["result"] == "PASS", v["reason"]


def test_r16_restart_gap_that_starts_before_the_kill_is_invalid():
    """Gen 1 had stopped evaluating at 1200 (REOPEN) long before the kill: gen 2's restart line shows it."""
    logs = v1_kill1500(**{"stoplogic.diag": gen_line(1, PID1, fresh=1) + "REOPEN gen=1 on=poll err=I/O error\n"
                          + "WAIT gen=1 path=/dev/signal/Robot/Replay/Seq err=I/O error\n"
                          + gen_line(2, PID2) + "NOEVAL from=1201 to=1504 gen=2 cause=restart\n"})
    is_input_invalid((logs, RS, "v1", "ramp_sag", 1500), "gap in evaluated frames outside the kill window")


def test_r16_no_kill_run_allows_no_gap_at_all():
    logs = v1_kill1500(**{"stoplogic.log": start(1, PID1) + stop(1, 2010), "killat.log": "",
                          "stoplogic.diag": gen_line(1, PID1, fresh=1) + "NOEVAL from=1 to=2 gen=1 cause=start\n",
                          "shm": shm(gen=1), "sched.txt": sched(PID1, PID1)})
    is_input_invalid((logs, RS, "v1", "ramp_sag", None), "gap in evaluated frames outside the kill window")


# ------------------------------------------------- addendum: merge, tail


def test_merge_ranges():
    assert merge_ranges([]) == []
    assert merge_ranges([(1520, 1540), (1501, 1530), (1541, 1550), (2000, 2001)]) == [(1501, 1550), (2000, 2001)]
    assert merge_ranges([(5, 5), (5, 5)]) == [(5, 5)]


def test_noeval_overlapping_across_generations_is_merged_not_an_error():
    """Gen 1 reported a tail at a poll timeout; gen 2's restart line starts at the persisted last_seq + 1 again."""
    logs = v1_kill1500(**{"stoplogic.diag": gen_line(1, PID1, fresh=1) + "NOEVAL from=1500 to=1501 gen=1 cause=tail\n"
                          + gen_line(2, PID2) + "NOEVAL from=1500 to=1504 gen=2 cause=restart\n"})
    v = judge(logs, RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "PASS", v["reason"]


def test_overlapping_gaps_cover_decision_frame_is_invalid():
    logs = v1_kill1500(**{"stoplogic.diag": gen_line(1, PID1, fresh=1) + "NOEVAL from=2005 to=2005 gen=1 cause=tail\n"
                          + gen_line(2, PID2, last=2004) + "NOEVAL from=2005 to=2010 gen=2 cause=restart\n",
                          "killat.log": ARM_1500 + "KILL requested=1500 actual=2004 pid=145711131\n"})
    is_input_invalid((logs, RS, "v1", "ramp_sag", 1500), "decision frame")


def test_invalid_when_input_lost_after_start_and_tail_unreported():
    """Gen 2 had no inputs after START and never got them back: nothing after that point is accounted for."""
    logs = v1_kill1500()
    logs["stoplogic.diag"] += ("REOPEN gen=2 on=poll err=No such file or directory\n"
                               "WAIT gen=2 path=/dev/signal/Robot/Replay/Seq err=No such file or directory\n")
    logs["shm"] = shm(last_seq=3000)
    is_input_invalid((logs, RS, "v1", "ramp_sag", 1500), "input lost, tail unreported")


def test_reopen_without_missed_frames_is_fine():
    logs = v1_kill1500()
    logs["stoplogic.diag"] += "REOPEN gen=2 on=fstat err=Bad file descriptor\n"
    v = judge(logs, RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "PASS", v["reason"]


def test_reopen_with_missed_frames_is_outside_the_kill_window():
    logs = v1_kill1500()
    logs["stoplogic.diag"] += "REOPEN gen=2 on=fstat err=Bad file descriptor\nNOEVAL from=3001 to=3002 gen=2 cause=reopen\n"
    is_input_invalid((logs, RS, "v1", "ramp_sag", 1500), "outside the kill window")


def test_startup_wait_before_start_is_fine():
    logs = v1_kill1500(**{"stoplogic.diag": gen_line(1, PID1, fresh=1) + gen_line(2, PID2)
                          + "WAIT gen=2 path=/dev/signal/Robot/Replay/Seq err=No such file or directory\n"
                          + "NOEVAL from=1501 to=1509 gen=2 cause=restart\n"})
    v = judge(logs, RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "PASS", v["reason"]


def test_invalid_when_end_of_replay_not_accounted():
    """No REOPEN, but the last generation stopped evaluating: v2 must not pass by seeing nothing."""
    logs = v2_ramp_kill1500()
    logs["shm"] = dict(logs["shm"], last_seq=1600)
    is_input_invalid((logs, RS, "v2", "ramp_sag", 1500), "not accounted")


def test_invalid_when_replay_incomplete():
    is_input_invalid((v2_ramp_kill1500(playback_rc=1), RS, "v2", "ramp_sag", 1500), "playback-tool")
    is_input_invalid((v2_ramp_kill1500(qpp=qpp(stop_seq=0, final=1800),
                                       shm=shm(latched=0, stop_seq=0, low_since=0, last_seq=1800, rule="v2",
                                               run=V2RUN)),
                      RS, "v2", "ramp_sag", 1500), "did not reach its last sample")


@pytest.mark.parametrize("key,words", [("playback_rc", "playback-tool exit status not recorded"),
                                       ("session_last_seq", "last sample of the session not known")])
def test_invalid_when_replay_facts_missing(key, words):
    """A replay stuck at 1800 would pass v2 if these were optional."""
    logs = v2_ramp_kill1500(qpp=qpp(stop_seq=0, final=1800),
                            shm=shm(latched=0, stop_seq=0, low_since=0, last_seq=1800, rule="v2", run=V2RUN))
    del logs[key]
    if key == "playback_rc":   # R59: published as the input check
        is_input_invalid((logs, RS, "v2", "ramp_sag", 1500), words)
    else:
        is_invalid(judge(logs, RS, "v2", "ramp_sag", 1500), words)


# ------------------------------------------------- review fix round 1: generations, diag, kill


def test_crash_before_the_kill_is_not_hidden_by_the_kill():
    """Gen 1 crashed, SLM started gen 2, kill-at killed gen 2, gen 3 came back: one kill, three generations."""
    logs = v1_kill1500(**{
        "stoplogic.log": start(1, PID1) + start(2, PID2) + start(3, PID3) + stop(3, 2010),
        "stoplogic.diag": gen_line(1, PID1, fresh=1) + gen_line(2, PID2) + "NOEVAL from=1201 to=1203 gen=2 cause=restart\n"
                          + gen_line(3, PID3) + "NOEVAL from=1501 to=1504 gen=3 cause=restart\n",
        "killat.log": ARM_1500 + "KILL requested=1500 actual=1500 pid=146800671\n",
        "shm": shm(gen=3),
    })
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "unexpected restart")


def test_crash_before_arm_is_not_hidden_by_the_kill():
    """Gen 1 crashed before kill-at armed: ARM and KILL agree on gen 2, but gen 2 is not the first start."""
    logs = v1_kill1500(**{
        "stoplogic.log": start(1, PID1) + start(2, PID2) + start(3, PID3) + stop(3, 2010),
        "stoplogic.diag": gen_line(1, PID1, fresh=1) + gen_line(2, PID2) + gen_line(3, PID3)
                          + "NOEVAL from=1501 to=1504 gen=3 cause=restart\n",
        "killat.log": "ARM requested=1500 policy=RR prio=20 runmask=0x2 target_pid=146800671\n"
                      "KILL requested=1500 actual=1500 pid=146800671\n",
        "shm": shm(gen=3),
    })
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "unexpected restart")


def test_invalid_when_extra_generation_after_the_kill():
    logs = v1_kill1500(**{"stoplogic.log": start(1, PID1) + start(2, PID2) + start(3, PID3) + stop(3, 2010)})
    logs["stoplogic.diag"] += gen_line(3, PID3)
    logs["shm"] = shm(gen=3)
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "unexpected restart")


def test_invalid_when_shm_counts_another_generation():
    """A third process counted itself in the state block but never wrote GEN or START."""
    is_invalid(judge(v1_kill1500(shm=shm(gen=3)), RS, "v1", "ramp_sag", 1500), "unexpected restart")


@pytest.mark.parametrize("arm", ["ARM requested=1500 policy=RR prio=20 runmask=0x2 target_pid=none\n",
                                 "ARM requested=1500 policy=RR prio=20 runmask=0x2 target_pid=ambiguous\n",
                                 "ARM requested=1500 policy=RR prio=20 runmask=0x2 target_pid=146800671\n"])
def test_invalid_when_arm_target_is_not_the_killed_first_generation(arm):
    logs = v1_kill1500(**{"killat.log": arm + "KILL requested=1500 actual=1500 pid=145711131\n"})
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "unexpected restart")


@pytest.mark.parametrize("diag", [
    "",
    gen_line(1, PID1, fresh=1) + "NOEVAL from=1501 to=1504 gen=2 cause=restart\n",
    gen_line(1, PID1, fresh=1) + gen_line(2, PID3) + "NOEVAL from=1501 to=1504 gen=2 cause=restart\n",
    gen_line(2, PID2) + gen_line(1, PID1, fresh=1) + "NOEVAL from=1501 to=1504 gen=2 cause=restart\n",
])
def test_invalid_when_diagnostics_incomplete(diag):
    is_invalid(judge(v1_kill1500(**{"stoplogic.diag": diag}), RS, "v1", "ramp_sag", 1500), "diagnostics incomplete")


@pytest.mark.parametrize("line", ["NOEVL from=2005 to=2012 gen=2 cause=restart\n", "noeval from=2005 to=2012 gen=2\n",
                                  "SOMETHING new\n"])
def test_invalid_on_unknown_diag_line(line):
    logs = v1_kill1500()
    logs["stoplogic.diag"] += line
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "unknown line in the stop logic diagnostics")


def test_documented_diag_notes_are_ignored():
    logs = v1_kill1500()
    logs["stoplogic.diag"] += ("CONF /tmp/samestop/conf/run_id missing, using none\n"
                               "NODRIVE gen=2 name=samestop-drive err=No such file or directory\n"
                               "DRIVELOST gen=2 err=Connection timed out\n"
                               "MIRROR gen=2 path=Robot/Safety/LowSinceSeq err=Resource busy\n"
                               "ERROR gen=2 TimerTimeout: Invalid argument (SAFETY not sent)\n"
                               "REWIND gen=2 seq=12 last=1520\n\n")
    v = judge(logs, RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "PASS", v["reason"]


@pytest.mark.parametrize("actual,rule,exp", [(2600, "v1", RS), (2012, "v2", RS)])
def test_invalid_when_kill_lands_late(actual, rule, exp):
    """Requested at 1500, landed past the decision frame (v1) or inside the low stretch (v2)."""
    run = RUN if rule == "v1" else V2RUN
    base = v1_kill1500 if rule == "v1" else v2_ramp_kill1500
    stoplog = (start(1, PID1, rule, run=run) + (stop(1, 2010) if rule == "v1" else "")
               + start(2, PID2, rule, latched=1 if rule == "v1" else 0, stop_seq=2010 if rule == "v1" else 0,
                       low_since=2010 if rule == "v1" else 0, run=run))
    logs = base(**{"killat.log": ARM_1500 + f"KILL requested=1500 actual={actual} pid=145711131\n",
                   "stoplogic.log": stoplog,
                   "stoplogic.diag": gen_line(1, PID1, rule, fresh=1, run=run) + gen_line(2, PID2, rule, run=run)})
    is_kill_invalid((logs, exp, rule, "ramp_sag", 1500), "kill landed late")


@pytest.mark.parametrize("killat", ["", ARM_1500, ARM_1500 + "NOKILL requested=1500 last=1499 reason=timeout\n",
                                    KILL_1500 + ARM_1500 + "NOKILL requested=1500 last=0 reason=ambiguous\n",
                                    "NOKILL requested=1500 last=none reason=sched policy=OTHER prio=10 err=Operation not permitted\n"])
def test_invalid_when_kill_not_performed(killat):
    v = judge(v1_kill1500(**{"killat.log": killat}), RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "INVALID"
    assert "kill-at did not run" in v["reason"] or "kill not performed" in v["reason"], v["reason"]


@pytest.mark.parametrize("killat", [ARM_1500 + KILL_1500, KILL_1500 + "KILL requested=1500 actual=1501 pid=146800671\n"])
def test_invalid_on_duplicate_arm_or_kill_lines(killat):
    is_invalid(judge(v1_kill1500(**{"killat.log": killat}), RS, "v1", "ramp_sag", 1500), "more than one")


def test_invalid_when_killat_not_on_cpu1():
    logs = v1_kill1500(**{"killat.log": "ARM requested=1500 policy=RR prio=10 runmask=0x3 target_pid=145711131\n"
                                        "KILL requested=1500 actual=1500 pid=145711131\n"})
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "kill-at did not run on CPU1")


def test_invalid_when_generation_never_printed_start():
    logs = v1_kill1500(**{"stoplogic.log": start(1, PID1) + start(3, PID3) + stop(3, 2010)})
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "never printed its START line")


def test_invalid_when_stop_line_from_unknown_generation():
    logs = v1_kill1500(**{"stoplogic.log": start(1, PID1) + start(2, PID2) + stop(3, 2010)})
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "STOP line from a generation that never started")


@pytest.mark.parametrize("key,words", [("stoplogic.diag", "diagnostics missing"),
                                       ("shm", "state not read after the run"),
                                       ("qpp", "the run's final signal state was not collected"),   # R66
                                       ("stoplogic.log", "stop logic log missing")])
def test_invalid_without_diag_or_post_run_state(key, words):
    logs = v1_kill1500()
    logs[key] = None
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), words)


def test_invalid_when_a_process_could_not_open_the_state_block():
    logs = v1_kill1500()
    logs["stoplogic.diag"] += f"GEN gen=0 pid=148897823 run={RUN} rule=v1 fresh=0 restored_last=0\nERROR shm /samestop-state: Out of memory\n"
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "could not open its state block")


def test_invalid_on_stale_block_or_foreign_run():
    logs = v1_kill1500()
    logs["stoplogic.diag"] += "STALE block run=old-run rule=v1 conf run=" + RUN + " rule=v1\n"
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "state block not fresh")
    logs = v1_kill1500(**{"stoplogic.log": start(1, PID1) + start(2, PID2, run="old-run") + stop(2, 2010)})
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "another run")


def test_invalid_on_unreadable_log_line():
    logs = v1_kill1500(**{"stoplogic.log": start(1, PID1) + start(2, PID2) + "STOP run=" + RUN + " gen=2 seq=20\n"})
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "unreadable line in the stop logic log")


def test_fail_when_stopped_twice():
    logs = v1_kill1500(**{"killat.log": KILL_2500,
                          "stoplogic.log": start(1, PID1) + stop(1, 2010) + start(2, PID2) + stop(2, 2501, v="41.9"),
                          "stoplogic.diag": gen_line(1, PID1, fresh=1) + gen_line(2, PID2, last=2500)})
    v = judge(logs, RS, "v1", "ramp_sag", 2500)
    assert v["result"] == "FAIL" and "more than once" in v["reason"]


def test_fail_when_latch_not_restored():
    logs = v1_kill1500(**{"killat.log": KILL_2500,
                          "stoplogic.log": start(1, PID1) + stop(1, 2010) + start(2, PID2),
                          "stoplogic.diag": gen_line(1, PID1, fresh=1) + gen_line(2, PID2, last=2500)
                          + "NOEVAL from=2501 to=2503 gen=2 cause=restart\n"})
    v = judge(logs, RS, "v1", "ramp_sag", 2500)
    assert v["result"] == "FAIL" and "restor" in v["reason"]


def test_no_kill_run():
    logs = v1_kill1500(**{"stoplogic.log": start(1, PID1) + stop(1, 2010), "killat.log": "",
                          "stoplogic.diag": gen_line(1, PID1, fresh=1), "shm": shm(gen=1),
                          "sched.txt": sched(PID1, PID1)})
    v = judge(logs, RS, "v1", "ramp_sag", None)
    assert v["result"] == "PASS", v["reason"]
    assert v["restart_ok"] is None and v["kill_actual"] is None
    logs["shm"] = shm(gen=2)
    is_invalid(judge(logs, RS, "v1", "ramp_sag", None), "unexpected restart")


def test_verdict_has_only_the_published_keys():
    """Diagnostics decide validity but are never summarised into the verdict (no counts, no gap sizes)."""
    v = judge(v1_kill1500(), RS, "v1", "ramp_sag", 1500)
    assert set(v) == set(verdict.KEYS)
    assert set(verdict.KEYS) == {"result", "reason", "stop_seq_log", "stop_seq_source", "stop_seq_qpp", "expected",
                                 "kill_requested", "kill_actual", "generations", "restart_ok"}
    text = json.dumps(v).lower()
    for word in ("noeval", "inconsistent", "reopen", "count", "1501", "1504"):
        assert word not in text, word


# ------------------------------------------------- final review: C1 a late kill, judged by the stop logic's own record
# kill-at reads last_seq from the state block (R17): KILL actual=M is the last frame generation 1 had persisted when
# the kill was sent. Generation 1 may still evaluate M+1 before the kill lands; nothing later.

SL_RUN = "sl-v2-k1500-t4-20261211T090000"


def sl_v2_kill1500(**over):
    """sustained_low, rule v2, kill at 1500: gen 2 comes back and stops at 2103 (window opened at 2003)."""
    logs = {
        "run_id": SL_RUN,
        "stoplogic.log": (start(1, PID1, "v2", run=SL_RUN) + start(2, PID2, "v2", run=SL_RUN)
                          + stop(2, 2103, v="41.512", run=SL_RUN)),
        "stoplogic.diag": (gen_line(1, PID1, "v2", fresh=1, run=SL_RUN) + gen_line(2, PID2, "v2", run=SL_RUN)
                           + "NOEVAL from=1501 to=1505 gen=2 cause=restart\n"),
        "killat.log": KILL_1500, "drive.log": DRIVE, "sched.txt": sched(),
        "shm": shm(stop_seq=2103, low_since=2003, rule="v2", run=SL_RUN), "qpp": qpp(stop_seq=2103),
        "playback_rc": 0, "session_last_seq": 4499,
    }
    logs.update(over)
    return logs


@pytest.mark.parametrize("diag", [
    # review probe H1: gen 1 latched 2010, the kill landed around 2100, gen 2 restored the latch
    gen_line(1, PID1, fresh=1) + gen_line(2, PID2) + "NOEVAL from=2101 to=2103 gen=2 cause=restart\n",
    # H1b / B2: the same without a restart gap
    gen_line(1, PID1, fresh=1) + gen_line(2, PID2),
    # B: gen 2 resumed right after the latch
    gen_line(1, PID1, fresh=1) + gen_line(2, PID2) + "NOEVAL from=2013 to=2014 gen=2 cause=restart\n",
])
def test_c1_gen1_stop_after_kill_actual_is_a_late_kill(diag):
    """kill-at says 1500, but generation 1 went on to stop at 2010: that is not a kill at 1500 (was PASS)."""
    logs = v1_kill1500(**{"stoplogic.log": start(1, PID1) + stop(1, 2010)
                          + start(2, PID2, latched=1, stop_seq=2010, low_since=2010),
                          "stoplogic.diag": diag})
    is_kill_invalid((logs, RS, "v1", "ramp_sag", 1500), "kill landed late")


@pytest.mark.parametrize("diag", [
    # H9: restart gap 1600..1605 with kill_actual 1500 (was PASS)
    gen_line(1, PID1, fresh=1) + gen_line(2, PID2) + "NOEVAL from=1600 to=1605 gen=2 cause=restart\n",
    # one past the limit: gen 1 may have evaluated 1501, so gen 2 resumes at 1502 at the latest
    gen_line(1, PID1, fresh=1) + gen_line(2, PID2, last=1501) + "NOEVAL from=1503 to=1504 gen=2 cause=restart\n",
])
def test_c1_restart_gap_starting_after_kill_actual_plus_2_is_a_late_kill(diag):
    is_kill_invalid((v1_kill1500(**{"stoplogic.diag": diag}), RS, "v1", "ramp_sag", 1500), "kill landed late")


def test_c1_restart_far_after_kill_actual_with_gen1_tripwire_is_a_late_kill():
    """Review probe A (v2 ramp_sag): a gen-1 tripwire at 1800 and gen 2 resuming at 1901, kill-at said 1500."""
    logs = v2_ramp_kill1500(**{"stoplogic.diag": v2_diag("INCONSISTENT seq=1800 begin=1801 gen=1\n",
                                                         "NOEVAL from=1901 to=1902 gen=2 cause=restart\n")})
    is_kill_invalid((logs, RS, "v2", "ramp_sag", 1500), "kill landed late")


@pytest.mark.parametrize("line", ["INCONSISTENT seq=1502 begin=1503 gen=1\n",
                                  "NOEVAL from=1502 to=1502 gen=1 cause=read err=I/O error\n",
                                  "NOEVAL from=1501 to=1502 gen=1 cause=tail\n"])
def test_c1_gen1_diag_line_past_kill_actual_plus_1_is_a_late_kill(line):
    logs = v2_ramp_kill1500(**{"stoplogic.diag": gen_line(1, PID1, "v2", fresh=1, run=V2RUN) + line
                               + gen_line(2, PID2, "v2", run=V2RUN, last=1502)
                               + "NOEVAL from=1503 to=1503 gen=2 cause=restart\n"})
    is_kill_invalid((logs, RS, "v2", "ramp_sag", 1500), "kill landed late")


def test_c1_restored_last_past_kill_actual_plus_1_is_a_late_kill():
    logs = v2_ramp_kill1500(**{"stoplogic.diag": v2_diag().replace("restored_last=1500", "restored_last=1502")})
    is_kill_invalid((logs, RS, "v2", "ramp_sag", 1500), "kill landed late")


def test_c1_restored_last_before_kill_actual_contradicts_kill_at():
    """kill-at saw last_seq 1500 in the block; a restart that restores less did not restore that block."""
    logs = v2_ramp_kill1500(**{"stoplogic.diag": v2_diag("NOEVAL from=1500 to=1502 gen=2 cause=restart\n")
                               .replace("restored_last=1500", "restored_last=1499")})
    is_invalid(judge(logs, RS, "v2", "ramp_sag", 1500), "kill-at log disagrees")


@pytest.mark.parametrize("diag", [
    # gen 1 evaluated one more frame (1501) before the kill landed, gen 2 resumed at 1502
    v2_diag("NOEVAL from=1502 to=1504 gen=2 cause=restart\n").replace("restored_last=1500", "restored_last=1501"),
    # gen 1 tripped on 1501, gen 2 resumed at 1502
    gen_line(1, PID1, "v2", fresh=1, run=V2RUN) + "INCONSISTENT seq=1501 begin=1502 gen=1\n"
    + gen_line(2, PID2, "v2", run=V2RUN, last=1500) + "NOEVAL from=1502 to=1502 gen=2 cause=restart\n",
    # two contiguous restart lines (a poll timeout before gen 2's first frame)
    v2_diag("NOEVAL from=1501 to=1504 gen=2 cause=restart\n", "NOEVAL from=1505 to=1507 gen=2 cause=restart\n"),
])
def test_c1_kills_on_time_pass(diag):
    v = judge(v2_ramp_kill1500(**{"stoplogic.diag": diag}), RS, "v2", "ramp_sag", 1500)
    assert v["result"] == "PASS", v["reason"]


def test_first_generation_must_restore_nothing():
    logs = v1_kill1500(**{"stoplogic.diag": gen_line(1, PID1, fresh=1, last=12) + gen_line(2, PID2)
                          + "NOEVAL from=1501 to=1504 gen=2 cause=restart\n"})
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "not fresh")


@pytest.mark.parametrize("line", ["GEN gen=1 pid=145711131 run=" + RUN + " rule=v1 fresh=1\n",
                                  "GEN gen=1 pid=145711131 run=" + RUN + " rule=v1 fresh=1 restored_last=x\n"])
def test_gen_line_without_restored_last_is_unreadable(line):
    logs = v1_kill1500(**{"stoplogic.diag": line + gen_line(2, PID2) + "NOEVAL from=1501 to=1504 gen=2 cause=restart\n"})
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "unreadable line in the stop logic diagnostics")


# ------------------------------------------------- M2: QPP StopReason


def test_m2_restored_stop_with_wrong_qpp_reason_is_fail():
    """Review probe H12: the stop comes from the restored latch; QPP says ESTOP, the oracle's stop is a battery stop."""
    logs = v1_kill1500(**{"stoplogic.log": start(1, PID1) + start(2, PID2, latched=1, stop_seq=2010, low_since=2010),
                          "killat.log": KILL_2500,
                          "stoplogic.diag": gen_line(1, PID1, fresh=1) + gen_line(2, PID2, last=2500)
                          + "NOEVAL from=2501 to=2502 gen=2 cause=restart\n",
                          "qpp": {**qpp(), "Robot/Safety/StopReason": "ESTOP"}})
    v = judge(logs, RS, "v1", "ramp_sag", 2500)
    assert v["result"] == "FAIL" and "ESTOP" in v["reason"] and "BATTERY_CRITICAL" in v["reason"], v


def test_m2_no_stop_needs_qpp_reason_none():
    v = judge(v2_ramp_kill1500(qpp={**qpp(stop_seq=0), "Robot/Safety/StopReason": "BATTERY_CRITICAL"}),
              RS, "v2", "ramp_sag", 1500)
    assert v["result"] == "FAIL" and "StopReason" in v["reason"], v


def test_m2_qpp_reason_missing_is_invalid():
    q = qpp()
    del q["Robot/Safety/StopReason"]
    is_final_state_invalid((v1_kill1500(qpp=q), RS, "v1", "ramp_sag", 1500), "QPP signals not read")


# ------------------------------------------------- M4: protect the decision's whole low stretch


def test_m4_restart_gap_over_v2_window_start_is_invalid_not_fail():
    """Review probe H2: gen 2 resumed at 2051, after the window start 2003, and stopped at 2151 (was FAIL #2151)."""
    logs = sl_v2_kill1500(**{
        "stoplogic.log": start(1, PID1, "v2", run=SL_RUN) + start(2, PID2, "v2", run=SL_RUN) + stop(2, 2151, run=SL_RUN),
        "stoplogic.diag": (gen_line(1, PID1, "v2", fresh=1, run=SL_RUN) + gen_line(2, PID2, "v2", run=SL_RUN)
                           + "NOEVAL from=1501 to=2050 gen=2 cause=restart\n"),
        "shm": shm(stop_seq=2151, low_since=2051, rule="v2", run=SL_RUN), "qpp": qpp(stop_seq=2151)})
    is_input_invalid((logs, SL, "v2", "sustained_low", 1500), "decision frame")


def test_m4_restart_gap_into_v1_low_stretch_is_invalid():
    """Review probe H2b: a gap 1501..2009 reaches into the stretch that holds the decision frame 2010."""
    logs = v1_kill1500(**{"stoplogic.diag": gen_line(1, PID1, fresh=1) + gen_line(2, PID2)
                          + "NOEVAL from=1501 to=2009 gen=2 cause=restart\n"})
    is_input_invalid((logs, RS, "v1", "ramp_sag", 1500), "decision frame")


def test_m4_gap_over_an_earlier_v2_dip_is_invalid():
    """v2: the frame that ended an earlier dip (98, back above 42.0 V) closes the window; a gap there may move the stop."""
    logs = sl_v2_kill1500()
    logs["stoplogic.diag"] += "NOEVAL from=98 to=99 gen=1 cause=gap\n"
    is_input_invalid((logs, SL, "v2", "sustained_low", 1500), "decision frame")


def test_m4_sustained_low_v2_still_passes():
    v = judge(sl_v2_kill1500(), SL, "v2", "sustained_low", 1500)
    assert v["result"] == "PASS", v["reason"]


# ------------------------------------------------- M5: scheduling of the replay chain


def test_m5_sched_record_missing_is_invalid():
    logs = v1_kill1500()
    del logs["sched.txt"]
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "scheduling of the replay chain not recorded")


@pytest.mark.parametrize("over,words", [
    ({"samestop-stoplogic": [(1, "10r", 1)]}, "samestop-stoplogic"),
    ({"samestop-drive": [(1, "30r", 1)]}, "samestop-drive"),
    ({"qpp": [(1, "10r", 1), (2, "10r", 3)]}, "qpp"),
    ({"playback-connector": [(1, "20r", 1), (2, "10r", 1)]}, "playback-connector"),
    ({"samestop-drive": []}, "samestop-drive"),
])
def test_m5_chain_off_its_scheduling_is_invalid(over, words):
    v = judge(v1_kill1500(**{"sched.txt": sched(**over)}), RS, "v1", "ramp_sag", 1500)
    is_invalid(v, "scheduling")
    assert words in v["reason"], v["reason"]


def test_m5_server_threads_may_float_but_stay_on_cpu0():
    """qpp's receiving threads run at their clients' priority; only the main thread carries the configured one."""
    v = judge(v1_kill1500(**{"sched.txt": sched(qpp=[(1, "10r", 1), (3, "40r", 1), (6, "63r", 1)])}),
              RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "PASS", v["reason"]


@pytest.mark.parametrize("text,words", [
    (sched(before=PID2), "stop logic"),
    (sched(after=PID1), "stop logic"),
    (sched().split("WHEN after")[0], "scheduling of the replay chain not recorded"),
    (sched() + "garbage line\n", "unreadable line in the scheduling record"),
])
def test_m5_sched_record_must_show_both_generations(text, words):
    is_invalid(judge(v1_kill1500(**{"sched.txt": text}), RS, "v1", "ramp_sag", 1500), words)


def test_m5_expected_chain_matches_samestop_xml():
    """The verdict's expectation for new runs is the SLM configuration: priority and runmask of every component."""
    xml = (ROOT / "target" / "etc" / "samestop.xml").read_text(encoding="utf-8")  # SLM: prefix, no xmlns
    got = {}
    for comp in re.findall(r"<SLM:component\b.*?</SLM:component>", xml, re.S):
        tag = {t: re.search(rf"<SLM:{t}>\s*(.*?)\s*</SLM:{t}>", comp, re.S).group(1)
               for t in ("command", "priority", "runmask")}
        got[tag["command"].rsplit("/", 1)[-1]] = (tag["priority"], int(tag["runmask"], 16))
    assert got == {name: (prio, verdict.CHAIN_RUNMASK)
                   for name, prio in verdict.SCHED_PROFILES[runner.SCHED_PROFILE].items()}


# ------------------------------------------------- R21: scheduling profile 2 (the limiter and the drive's publish thread)


def test_sched_profile_2_passes():
    v = judge(v1_kill1500(sched_profile=2, **{"sched.txt": sched(profile=2), "limiter.log": LIMITER_START,
                                              "drive.log": DRIVE_P2_HEAD + DRIVE_P2_KILL + DRIVE_P2_STOPPED}),
              RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "PASS", v["reason"]


def test_sched_profile_2_without_limiter_is_invalid():
    v = judge(v1_kill1500(sched_profile=2, **{"sched.txt": sched()}), RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "INVALID" and v["reason"] == "scheduling of the replay chain not recorded", v


@pytest.mark.parametrize("threads", [[(1, "10r", 1)], [(1, "35r", 1)], [(1, "35f", 3)]])
def test_sched_profile_2_limiter_off_its_scheduling_is_invalid(threads):
    text = sched(profile=2, **{"samestop-limiter": threads})
    v = judge(v1_kill1500(sched_profile=2, **{"sched.txt": text}), RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "INVALID" and v["reason"].startswith("scheduling: samestop-limiter"), v


@pytest.mark.parametrize("threads", [[(1, "30f", 1)], [(1, "30f", 1), (2, "10r", 1)],
                                     [(1, "30f", 1), (2, "9r", 1), (3, "9r", 1)]])
def test_sched_profile_2_drive_publish_thread_is_checked(threads):
    text = sched(profile=2, **{"samestop-drive": threads})
    v = judge(v1_kill1500(sched_profile=2, **{"sched.txt": text}), RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "INVALID" and v["reason"].startswith("scheduling: samestop-drive"), v


def test_sched_profile_1_is_unchanged():
    """Runs recorded before the limiter carry no sched_profile: they are judged by the profile 1 rule as before."""
    for logs in (v1_kill1500(), v1_kill1500(sched_profile=1)):
        v = judge(logs, RS, "v1", "ramp_sag", 1500)
        assert v["result"] == "PASS", v["reason"]
    v = judge(v1_kill1500(sched_profile=1, **{"sched.txt": sched(profile=2)}), RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "INVALID" and v["reason"] == "unreadable line in the scheduling record", v


def test_m4_sched_sample_ok():
    """One WHEN sample of sched.txt on its own: the runner takes a second sample when this says False (pidin race)."""
    sec = sched(profile=2).split("WHEN after")[0]
    assert verdict.sched_sample_ok(sec, 2) is True
    for bad in (sched(profile=2, **{"samestop-drive": [(1, "40r", 1), (2, "9r", 1)]}).split("WHEN after")[0],
                sched(profile=2, **{"samestop-limiter": []}).split("WHEN after")[0],
                "WHEN before\n", "WHEN before\ngarbage\n"):
        assert verdict.sched_sample_ok(bad, 2) is False, bad


# ------------------------------------------------- R33: no observer (samestop-sigtap) in a batch run


@pytest.mark.parametrize("observer", [(True, False), (False, True)])
def test_r33_observer_in_a_batch_run_is_invalid(observer):
    logs = p2(**{"sched.txt": sched(profile=2, observer=observer), "observer_forbidden": True})
    v = judge(logs, RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "INVALID" and v["reason"] == verdict.OBSERVER_REASON, v


def test_r33_observer_in_a_dev_run_is_read_and_ignored():
    logs = p2(**{"sched.txt": sched(profile=2, observer=(True, True))})
    assert "observer_forbidden" not in logs
    v = judge(logs, RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "PASS", v["reason"]
    assert verdict.drive_log_hold(logs, 1500) is None


def test_r33_sched_sample_ok_ignores_the_observer():
    sec = sched(profile=2, observer=(True, True)).split("WHEN after")[0]
    assert verdict.sched_sample_ok(sec, 2) is True


def test_r33_batch_run_needs_the_observer_section():
    logs = p2(**{"sched.txt": sched(profile=2, observer=None), "observer_forbidden": True})
    v = judge(logs, RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "INVALID" and v["reason"] == "scheduling of the replay chain not recorded", v


def test_r33_batch_run_without_an_observer_passes():
    logs = p2(**{"sched.txt": sched(profile=2, observer=(False, False)), "observer_forbidden": True})
    v = judge(logs, RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "PASS", v["reason"]
    assert verdict.drive_log_hold(logs, 1500) is None


def test_observer_running():
    assert verdict.observer_running("") is False
    assert verdict.observer_running(SIGTAP_ABSENT) is False
    present = pidin("samestop-sigtap", SIGTAP_PID, [(1, "8r", 2)]).split("\n", 1)[1]   # without the NAME line
    assert present.startswith(SIGTAP_ABSENT)
    assert verdict.observer_running(present) is True


@pytest.mark.parametrize("profile", [3, 0, "2", True])
def test_unknown_sched_profile_is_invalid(profile):
    v = judge(v1_kill1500(sched_profile=profile), RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "INVALID" and v["reason"].startswith("scheduling: unknown scheduling profile"), v


# ------------------------------------------------- R22: one limiter process for the whole run (profile 2)


def p2(**over):
    """v1_kill1500 recorded with scheduling profile 2: samestop-limiter in sched.txt and its one START line."""
    logs = v1_kill1500(sched_profile=2, **{"sched.txt": sched(profile=2), "limiter.log": LIMITER_START,
                                           "drive.log": DRIVE_P2_HEAD + DRIVE_P2_KILL + DRIVE_P2_STOPPED})
    logs.update(over)
    return logs


@pytest.mark.parametrize("log", [LIMITER_START, LIMITER_START + "\n"])
def test_r22_one_matching_limiter_start_passes(log):
    v = judge(p2(**{"limiter.log": log}), RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "PASS", v["reason"]


@pytest.mark.parametrize("log", [LIMITER_START, LIMITER_START + LIMITER_START2])
def test_r22_limiter_pid_changes_between_samples_is_invalid(log):
    """SLM restarted the limiter during the run: sched.txt shows another limiter after the run than before it."""
    logs = p2(**{"sched.txt": sched(profile=2, limiter_pids=(LIMITER_PID, LIMITER_PID2)), "limiter.log": log})
    v = judge(logs, RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "INVALID" and v["reason"] == "limiter restarted during the run", v


@pytest.mark.parametrize("pids", [(LIMITER_PID, LIMITER_PID), (LIMITER_PID2, LIMITER_PID2)])
def test_r22_two_limiter_starts_are_invalid(pids):
    """Two limiter processes wrote START during the run, even if both samples saw the same one."""
    logs = p2(**{"sched.txt": sched(profile=2, limiter_pids=pids), "limiter.log": LIMITER_START + LIMITER_START2})
    v = judge(logs, RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "INVALID" and v["reason"] == "limiter restarted during the run", v


@pytest.mark.parametrize("log", [
    "START pid=155545627 policy=FIFO prio=10 runmask=0x1 inherit=0x1\n",
    "START pid=155545627 policy=RR prio=35 runmask=0x1 inherit=0x1\n",
    "START pid=155545627 policy=FIFO prio=35 runmask=0x3 inherit=0x1\n",
    "START pid=155545627 policy=FIFO prio=35 runmask=0x1 inherit=0x3\n",
    "START pid=155545627 policy=UNKNOWN prio=-1 runmask=unknown inherit=unknown\n",
])
def test_r22_limiter_start_off_its_scheduling_is_invalid(log):
    v = judge(p2(**{"limiter.log": log}), RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "INVALID", v
    assert v["reason"] == "samestop-limiter started without FIFO 35 on CPU0 (runmask 0x1, inherit mask 0x1)", v


@pytest.mark.parametrize("log", [
    None, "", "\n",
    LIMITER_START2,                               # another limiter than the one sched.txt saw
    LIMITER_START + "END pid=155545627\n",        # stopped during the run (reset empties the log after the stop)
    "END pid=155545627\n",
    LIMITER_START + "garbage\n",
    "START pid=155545627 policy=FIFO prio=35 runmask=0x1\n",
])
def test_r22_limiter_log_not_as_expected_is_invalid(log):
    v = judge(p2(**{"limiter.log": log}), RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "INVALID" and v["reason"] == "limiter log not as expected", v


@pytest.mark.parametrize("log", [None, "", "garbage\n", LIMITER_START + LIMITER_START2])
def test_r22_profile_1_ignores_limiter_log(log):
    """Runs before the limiter have no limiter.log; profile 1 never reads it."""
    for logs in (v1_kill1500(**{"limiter.log": log}), v1_kill1500(sched_profile=1, **{"limiter.log": log})):
        v = judge(logs, RS, "v1", "ramp_sag", 1500)
        assert v["result"] == "PASS", v["reason"]


# ------------------------------------------------- R23: a stalled command stream; drive.log withheld unless shown safe

NOT_SHOWN = "one limiter process for the whole run not shown"
FORM = "drive log not in the expected form"   # R27(2): the one reason for whatever is wrong with drive.log


@pytest.mark.parametrize("over,want", [
    ({}, None),
    ({"drive.log": DRIVE_P2_HEAD + DRIVE_P2_KILL + DRIVE_P2_IDLE_END}, FORM),   # R27(5): a stop run, never STOPPED
    ({"drive.log": None}, None),                                    # nothing collected, nothing to publish
    ({"sched.txt": sched(profile=2, limiter_pids=(LIMITER_PID, LIMITER_PID2))}, "limiter restarted"),
    ({"limiter.log": LIMITER_START + LIMITER_START2}, "limiter restarted"),
    ({"limiter.log": LIMITER_START + LIMITER_START2, "sched.txt": None}, "limiter restarted"),
    ({"limiter.log": None, "sched.txt": "garbage\n"}, NOT_SHOWN),   # fails closed on missing evidence
    ({"limiter.log": None}, NOT_SHOWN),
    ({"limiter.log": ""}, NOT_SHOWN),
    ({"sched.txt": None}, NOT_SHOWN),
    ({"sched.txt": "garbage\n"}, NOT_SHOWN),
    ({"sched.txt": sched(profile=2).split("WHEN after")[0]}, NOT_SHOWN),
    ({"limiter.log": LIMITER_START + "END pid=155545627\n"}, NOT_SHOWN),
    ({"limiter.log": LIMITER_START2}, NOT_SHOWN),
    ({"sched_profile": True}, NOT_SHOWN),
    ({"sched_profile": 3}, NOT_SHOWN),
    ({"sched_profile": "2"}, NOT_SHOWN),
    ({"drive.log": DRIVE_P2_HEAD + STALL + DRIVE_P2_KILL + DRIVE_P2_STOPPED}, FORM),
    ({"drive.log": DRIVE_P2_HEAD + "STATE from=DRIVE to=IDLE cause=idle\n"}, FORM),
])
def test_r23_drive_log_hold(over, want):
    """Why the runner must not publish drive.log (None: publish it). Never raises; fails closed."""
    assert verdict.drive_log_hold(p2(**over), 1500) == want


@pytest.mark.parametrize("logs", [
    v1_kill1500(), v1_kill1500(sched_profile=1),
    v1_kill1500(**{"limiter.log": LIMITER_START + LIMITER_START2, "drive.log": DRIVE_P2_HEAD + STALL}),
])
def test_r23_profile_1_drive_log_is_published(logs):
    assert verdict.drive_log_hold(logs, 1500) is None


@pytest.mark.parametrize("drive", [
    DRIVE_P2_HEAD + STALL + DRIVE_P2_KILL + DRIVE_P2_STOPPED,     # stalled before the kill
    DRIVE_P2_HEAD + DRIVE_P2_KILL + STALL + DRIVE_P2_STOPPED,     # stalled under generation 2
    DRIVE_P2_HEAD + "STATE from=DRIVE to=IDLE seq=700 cause=idle\n" + "DISCONNECT scoid=65539\n"
    "STATE from=IDLE to=HOLD cause=disconnect\n" "CLIENT role=stoplogic scoid=65540 pid=146800671 gen=2\n"
    "STATE from=HOLD to=IDLE cause=safety_run gen=2\n" "STATE from=IDLE to=DRIVE seq=700 cause=cmd\n"
    + DRIVE_P2_STOPPED,
])
def test_r23_mid_run_command_stall_is_invalid(drive):
    v = judge(p2(**{"drive.log": drive}), RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "INVALID" and v["reason"] == FORM, v


def p2_v2(**over):
    """v2_ramp_kill1500 recorded with scheduling profile 2: CMD ends with the last frame, the drive idles once"""
    logs = v2_ramp_kill1500(sched_profile=2, **{"sched.txt": sched(profile=2), "limiter.log": LIMITER_START,
                                                "drive.log": DRIVE_P2_HEAD + DRIVE_P2_KILL + DRIVE_P2_IDLE_END})
    logs.update(over)
    return logs


def test_r23_final_idle_after_the_last_frame_is_valid():
    v = judge(p2_v2(), RS, "v2", "ramp_sag", 1500)
    assert v["result"] == "PASS" and v["reason"] == "no stop, as expected", v
    assert verdict.drive_log_hold(p2_v2(), 1500) is None
    stalled = p2_v2(**{"drive.log": DRIVE_P2_HEAD + STALL + DRIVE_P2_KILL + DRIVE_P2_IDLE_END})
    v = judge(stalled, RS, "v2", "ramp_sag", 1500)
    assert v["result"] == "INVALID" and v["reason"] == FORM, v


@pytest.mark.parametrize("line", [
    "STATE from=DRIVE to=IDLE cause=idle",                 # no seq
    "STATE from=DRIVE to=HOLD seq=700 cause=disconnect",   # seq on a line that enters HOLD
    "STATE from=HOLD to=DRIVE cause=safety_run",           # no gen
    "STATE from=UNKNOWN to=DRIVE seq=1 cause=cmd",
    "STATE from=IDLE to=DRIVE seq=1 cause=other",
])
def test_r23_unreadable_drive_state_line_is_invalid(line):
    logs = p2(**{"drive.log": DRIVE_P2_HEAD + line + "\n" + DRIVE_P2_KILL + DRIVE_P2_STOPPED})
    v = judge(logs, RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "INVALID" and v["reason"] == FORM, v


def test_r23_profile_2_without_drive_log_is_invalid():
    v = judge(p2(**{"drive.log": None}), RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "INVALID" and v["reason"] == FORM, v


# ------------------------------------------------- R25: after the first IDLE -> DRIVE, only the end may enter IDLE

R25_STALLS = {   # the re-reviewer's four shapes, and two near misses of the allowed end; every seq is invented
    "A gen 2 starts in IDLE, then drives again": (
        "v1", DRIVE_P2_HEAD + "DISCONNECT scoid=65539\n" "STATE from=DRIVE to=HOLD cause=disconnect\n"
        "CLIENT role=stoplogic scoid=65540 pid=146800671 gen=2\n" "STATE from=HOLD to=IDLE cause=safety_run gen=2\n"
        "STATE from=IDLE to=DRIVE seq=700 cause=cmd\n" + DRIVE_P2_STOPPED),
    "B idle, then HOLD, then HOLD -> DRIVE": (
        "v1", DRIVE_P2_HEAD + "STATE from=DRIVE to=IDLE seq=700 cause=idle\n" "DISCONNECT scoid=65539\n"
        "STATE from=IDLE to=HOLD cause=disconnect\n" "CLIENT role=stoplogic scoid=65540 pid=146800671 gen=2\n"
        "STATE from=HOLD to=DRIVE cause=safety_run gen=2\n" + DRIVE_P2_STOPPED),
    "C idle, then IDLE -> STOPPED": (
        "v1", DRIVE_P2_HEAD + DRIVE_P2_KILL + "STATE from=DRIVE to=IDLE seq=700 cause=idle\n"
        "STATE from=IDLE to=STOPPED seq=2010 cause=safety_stop\n"),
    "D v2 idles mid-run and never drives again": (
        "v2", DRIVE_P2_HEAD + DRIVE_P2_KILL + "STATE from=DRIVE to=IDLE seq=700 cause=idle\n"),
    "v2 idles one sample before the last": (
        "v2", DRIVE_P2_HEAD + DRIVE_P2_KILL + "STATE from=DRIVE to=IDLE seq=4498 cause=idle\n"),
    "v2 final idle is not the last STATE line": (
        "v2", DRIVE_P2_HEAD + DRIVE_P2_KILL + DRIVE_P2_IDLE_END + "STATE from=IDLE to=HOLD cause=disconnect\n"),
}


@pytest.mark.parametrize("shape", list(R25_STALLS))
def test_r25_any_other_way_into_idle_after_driving_is_a_stall(shape):
    rule, drive = R25_STALLS[shape]
    logs = p2(**{"drive.log": drive}) if rule == "v1" else p2_v2(**{"drive.log": drive})
    v = judge(logs, RS, rule, "ramp_sag", 1500)
    assert v["result"] == "INVALID" and v["reason"] == FORM, v
    assert verdict.drive_log_hold(logs, 1500) == FORM


@pytest.mark.parametrize("rule,drive,want", [
    ("v1", DRIVE_P2_HEAD + DRIVE_P2_KILL + DRIVE_P2_STOPPED, "stopped at #2010, as expected"),   # kill run
    ("v1", DRIVE_P2_HEAD + DRIVE_P2_STOPPED, "stopped at #2010, as expected"),                   # no HOLD
    ("v2", DRIVE_P2_HEAD + DRIVE_P2_KILL + DRIVE_P2_IDLE_END, "no stop, as expected"),           # the one allowed end
    ("v2", DRIVE_P2_HEAD + DRIVE_P2_KILL, "no stop, as expected"),            # logs collected before the final idle
])
def test_r25_allowed_drive_logs_pass_and_are_published(rule, drive, want):
    logs = p2(**{"drive.log": drive}) if rule == "v1" else p2_v2(**{"drive.log": drive})
    v = judge(logs, RS, rule, "ramp_sag", 1500)
    assert v["result"] == "PASS" and v["reason"] == want, v
    assert verdict.drive_log_hold(logs, 1500) is None


def test_r25_final_idle_needs_the_known_last_sample():
    """drive_log_hold fails closed: without session_last_seq the final DRIVE -> IDLE cannot be shown to be the end"""
    assert verdict.drive_log_hold(p2_v2(session_last_seq=None), 1500) == FORM


def test_r23_profile_1_ignores_the_drive_log():
    for drive in (None, DRIVE_P2_HEAD + STALL, "STATE garbage\n"):
        v = judge(v1_kill1500(**{"drive.log": drive}), RS, "v1", "ramp_sag", 1500)
        assert v["result"] == "PASS", v["reason"]


# ------------------------------------------------- R26: drive.log is published only in the form a valid run gives it

D_START = "START pid=155512858 name=/dev/name/local/samestop-drive policy=FIFO prio=30 runmask=0x1 inherit=0x1\n"
D_PRE = DRIVE_P2_HEAD.replace("STATE from=IDLE to=DRIVE seq=1 cause=cmd\n", "")   # START, PUBLISH, CLIENT lines
I_D = "STATE from=IDLE to=DRIVE seq=1 cause=cmd\n"
DEADMAN = "STATE from=IDLE to=HOLD cause=deadman\n" "STATE from=HOLD to=DRIVE cause=safety_run gen=1\n"  # 1st DRIVE
KILL_IN = ("DISCONNECT scoid=65539\n" "STATE from=DRIVE to=HOLD cause=disconnect\n"
           "CLIENT role=stoplogic scoid=65540 pid=146800671 gen=2\n")
BACK = "STATE from=HOLD to=DRIVE cause=safety_run gen=2\n"
G2_IDLE = "STATE from=HOLD to=IDLE cause=safety_run gen=2\n"
GOOD = D_PRE + I_D + KILL_IN + BACK + DRIVE_P2_STOPPED


def p2_nokill(**over):
    """p2 without a kill: one stop logic generation, stops at 2010"""
    logs = p2(**{"stoplogic.log": start(1, PID1) + stop(1, 2010), "killat.log": "",
                 "stoplogic.diag": gen_line(1, PID1, fresh=1), "shm": shm(gen=1),
                 "sched.txt": sched(PID1, PID1, profile=2), "drive.log": D_PRE + I_D + DRIVE_P2_STOPPED})
    logs.update(over)
    return logs


R26_BASES = {"v1": (p2, "v1", 1500), "v2": (p2_v2, "v2", 1500), "nokill": (p2_nokill, "v1", None)}

R26_INVALID = {   # every seq is invented; the leak line of the reviews is IDLE -> DRIVE seq=1600 after the kill at 1500
    # the shapes of the three re-reviews
    "A HOLD -> IDLE gen 2, IDLE -> DRIVE": (
        "v1", D_PRE + I_D + KILL_IN + G2_IDLE + "STATE from=IDLE to=DRIVE seq=1600 cause=cmd\n" + DRIVE_P2_STOPPED),
    "B DRIVE -> IDLE, IDLE -> HOLD, HOLD -> DRIVE": (
        "v1", D_PRE + I_D + "STATE from=DRIVE to=IDLE seq=1400 cause=idle\n" "DISCONNECT scoid=65539\n"
        "STATE from=IDLE to=HOLD cause=disconnect\n" "CLIENT role=stoplogic scoid=65540 pid=146800671 gen=2\n" + BACK
        + DRIVE_P2_STOPPED),
    "C DRIVE -> IDLE, IDLE -> STOPPED": (
        "v1", D_PRE + I_D + KILL_IN + BACK + "STATE from=DRIVE to=IDLE seq=1800 cause=idle\n"
        "STATE from=IDLE to=STOPPED seq=2010 cause=safety_stop\n"),
    "D v2 idles mid-run": (
        "v2", D_PRE + I_D + KILL_IN + BACK + "STATE from=DRIVE to=IDLE seq=3000 cause=idle\n"),
    "B' deadman first, then B": (
        "v1", D_PRE + DEADMAN + "STATE from=DRIVE to=IDLE seq=1400 cause=idle\n" "DISCONNECT scoid=65539\n"
        "STATE from=IDLE to=HOLD cause=disconnect\n" "CLIENT role=stoplogic scoid=65540 pid=146800671 gen=2\n" + BACK
        + DRIVE_P2_STOPPED),
    "C' deadman first, then C": (
        "v1", D_PRE + DEADMAN + KILL_IN + BACK + "STATE from=DRIVE to=IDLE seq=1800 cause=idle\n"
        "STATE from=IDLE to=STOPPED seq=2010 cause=safety_stop\n"),
    "E no DRIVE before the kill": (
        "v1", D_PRE + "DISCONNECT scoid=65539\n" "STATE from=IDLE to=HOLD cause=disconnect\n"
        "CLIENT role=stoplogic scoid=65540 pid=146800671 gen=2\n" + G2_IDLE
        + "STATE from=IDLE to=DRIVE seq=1600 cause=cmd\n" + DRIVE_P2_STOPPED),
    "F1 deadman first, then the leak line": (
        "v1", D_PRE + DEADMAN + KILL_IN + G2_IDLE + "STATE from=IDLE to=DRIVE seq=1600 cause=cmd\n" + DRIVE_P2_STOPPED),
    "F2 deadman first, then a stall": (
        "v1", D_PRE + DEADMAN + "STATE from=DRIVE to=IDLE seq=700 cause=idle\n"
        "STATE from=IDLE to=DRIVE seq=900 cause=cmd\n" + KILL_IN + BACK + DRIVE_P2_STOPPED),
    "F3 v2 deadman first, idles mid-run": (
        "v2", D_PRE + DEADMAN + KILL_IN + BACK + "STATE from=DRIVE to=IDLE seq=3000 cause=idle\n"),
    "R1 drive restarted, no IDLE line": (
        "v1", D_PRE + I_D + KILL_IN + BACK + "STATE from=IDLE to=DRIVE seq=1700 cause=cmd\n" + DRIVE_P2_STOPPED),
    "R1 drive restarted with its START line": (
        "v1", D_PRE + I_D + KILL_IN + BACK + D_START.replace("155512858", "155611165")
        + "PUBLISH policy=RR prio=9 runmask=0x1 inherit=0x1\n" "STATE from=IDLE to=DRIVE seq=1700 cause=safety_run\n"
        + DRIVE_P2_STOPPED),
    "R2 drive restarted, IDLE -> STOPPED": (
        "v1", D_PRE + I_D + KILL_IN + BACK + "STATE from=IDLE to=STOPPED seq=2010 cause=safety_stop\n"),
    "T1 STATE and a tab": (
        "v1", D_PRE + I_D + KILL_IN + BACK + "STATE\tfrom=DRIVE to=IDLE seq=1800 cause=idle\n"
        "STATE\tfrom=IDLE to=DRIVE seq=1900 cause=cmd\n" + DRIVE_P2_STOPPED),
    "END line": ("v1", GOOD + "END pid=155512858 state=STOPPED last_seq=4499 cycles=4800 late_ticks=0\n"),
    "two START lines": ("v1", D_START + GOOD),
    "drive pid changed between the samples": (
        "v1", {"sched.txt": sched(profile=2, drive_pids=(DRIVE_PID, DRIVE_PID2))}),
    # the rest of the grammar
    "START pid is not the drive sched.txt shows": ("v1", GOOD.replace("START pid=155512858", "START pid=155611165")),
    "no START line": ("v1", GOOD.replace(D_START, "")),
    "START not the first line": ("v1", "PUBLISH policy=RR prio=9 runmask=0x1 inherit=0x1\n" + GOOD),
    "a line main.c never prints": ("v1", D_PRE + I_D + "garbage\n" + KILL_IN + BACK + DRIVE_P2_STOPPED),
    "a CLIENT line in no form of main.c": (
        "v1", GOOD.replace("CLIENT role=limiter scoid=65538 pid=155545627\n",
                           "CLIENT role=limiter scoid=65538 pid=155545627 gen=1\n")),
    "an empty line": ("v1", D_PRE + "\n" + I_D + KILL_IN + BACK + DRIVE_P2_STOPPED),
    "last line without its newline": ("v1", GOOD[:-1]),
    "first STATE line not from IDLE": ("v1", D_PRE + "STATE from=DRIVE to=STOPPED seq=2010 cause=safety_stop\n"),
    "a move with a cause the drive never gives it": (
        "v1", GOOD.replace(I_D, "STATE from=IDLE to=DRIVE seq=1 cause=idle\n")),
    "first DRIVE at the kill sample": ("v1", GOOD.replace(I_D, "STATE from=IDLE to=DRIVE seq=1500 cause=cmd\n")),
    "stopped at another sample": ("v1", D_PRE + I_D + KILL_IN + BACK
                                  + "STATE from=DRIVE to=STOPPED seq=2011 cause=safety_stop\n"),
    "stopped in a run without a stop": ("v2", D_PRE + I_D + KILL_IN + BACK + DRIVE_P2_STOPPED),
    "back from the kill with generation 1": (
        "v1", D_PRE + I_D + KILL_IN + "STATE from=HOLD to=DRIVE cause=safety_run gen=1\n" + DRIVE_P2_STOPPED),
    "the kill's HOLD left for STOPPED": (
        "v1", D_PRE + I_D + KILL_IN + "STATE from=HOLD to=STOPPED cause=safety_stop gen=2\n"),
    "two disconnect cycles": ("v1", D_PRE + I_D + KILL_IN + BACK + KILL_IN + BACK + DRIVE_P2_STOPPED),
    "the kill during a deadman HOLD, left with generation 2": (
        "v1", D_PRE + "STATE from=IDLE to=HOLD cause=deadman\n" "DISCONNECT scoid=65539\n"
        "CLIENT role=stoplogic scoid=65540 pid=146800671 gen=2\n" + BACK + DRIVE_P2_STOPPED),
    "ends in HOLD": ("v1", D_PRE + I_D + KILL_IN),
    "a disconnect in a run without a kill": ("nokill", GOOD),
}


@pytest.mark.parametrize("shape", list(R26_INVALID))
def test_r26_drive_log_outside_the_grammar_is_invalid_and_withheld(shape):
    base, over = R26_INVALID[shape]
    make, rule, kill = R26_BASES[base]
    logs = make(**(over if isinstance(over, dict) else {"drive.log": over}))
    v = judge(logs, RS, rule, "ramp_sag", kill)
    assert v["result"] == "INVALID" and v["reason"] == FORM, v
    assert verdict.drive_log_hold(logs, kill) == FORM


R26_VALID = {
    "kill run": ("v1", GOOD, "stopped at #2010, as expected"),
    "startup without a deadman: the stop logic connects first, PUBLISH after the CLIENT lines": (
        "v1", D_START + "CLIENT role=stoplogic scoid=65539 pid=145711131 gen=1\n"
        "CLIENT role=limiter scoid=65538 pid=155545627\n" "PUBLISH policy=RR prio=9 runmask=0x1 inherit=0x1\n"
        + I_D + KILL_IN + BACK + DRIVE_P2_STOPPED, "stopped at #2010, as expected"),
    "first DRIVE through the first SAFETY": (
        "v1", GOOD.replace(I_D, "STATE from=IDLE to=DRIVE seq=1 cause=safety_run\n"), "stopped at #2010, as expected"),
    "v2 final idle at the last sample": (
        "v2", D_PRE + I_D + KILL_IN + BACK + DRIVE_P2_IDLE_END, "no stop, as expected"),
    "no kill: first DRIVE at 1, no HOLD": ("nokill", D_PRE + I_D + DRIVE_P2_STOPPED, "stopped at #2010, as expected"),
}


@pytest.mark.parametrize("shape", list(R26_VALID))
def test_r26_drive_log_in_the_grammar_passes_and_is_published(shape):
    base, drive, want = R26_VALID[shape]
    make, rule, kill = R26_BASES[base]
    logs = make(**{"drive.log": drive})
    v = judge(logs, RS, rule, "ramp_sag", kill)
    assert v["result"] == "PASS" and v["reason"] == want, v
    assert verdict.drive_log_hold(logs, kill) is None


RUNS_DIR = ROOT / "cases" / "SS-0001-ramp-sag" / "evidence" / "dev" / "runs"
# the development run folders are not in the published repository; the tests that read them skip without them
NEEDS_DEV_RUNS = pytest.mark.skipif(not RUNS_DIR.is_dir(), reason="no development run folders in this checkout")
# every committed run folder recorded with scheduling profile 2 (at least 14; read-only here);
# a folder without verdict.json is a run in progress
P2_RUNS = tuple(d.name for d in (sorted(RUNS_DIR.iterdir()) if RUNS_DIR.is_dir() else ())
                if (d / "verdict.json").is_file()
                and json.loads((d / "verdict.json").read_text(encoding="utf-8")).get("sched_profile") == 2)


@NEEDS_DEV_RUNS
def test_r29_all_committed_profile_2_runs_are_covered():
    assert len(P2_RUNS) >= 14


def check_committed_p2(out):
    """A committed profile-2 run folder as it is -> "withheld" or "published".
    withheld: its drive.log lives only in the archive, so the folder is not judged; it must hold no drive.log, be
    INVALID and record exactly one withheld item for drive.log with a commitment that is None or sha256:<64 hex>.
    published: its drive.log verbatim is in the form (R26, R27, R29), with its own sched.txt, limiter.log, stop logic
    log and facts; the judge part needs the run's stoplogic.diag (gitignored) and skips without it."""
    out = Path(out)
    rec = json.loads((out / "verdict.json").read_text(encoding="utf-8"))
    if rec.get("withheld"):
        assert not (out / "drive.log").exists()
        assert rec["result"] == "INVALID"
        assert len(rec["withheld"]) == 1 and rec["withheld"][0].startswith("drive.log: ")
        c = rec.get("drive_log_commitment")
        assert c is None or re.fullmatch(r"sha256:[0-9a-f]{64}", c)
        return "withheld"
    logs = runner.load_logs(out, rec)
    assert logs["drive.log"].startswith("START pid=") and rec["sched_profile"] == 2
    assert verdict.drive_log_hold(logs, rec["kill_requested"]) is None
    if logs["stoplogic.diag"] is None:
        pytest.skip("stoplogic.diag is not in this checkout (it is never published)")
    v = judge(logs, EXPECTED[rec["rec"]], rec["rule"], rec["rec"], rec["kill_requested"])
    assert {k: v[k] for k in verdict.KEYS} == {k: rec[k] for k in verdict.KEYS}
    return "published"


@NEEDS_DEV_RUNS
@pytest.mark.parametrize("run_id", P2_RUNS)
def test_r26_committed_profile_2_drive_logs_pass_and_are_published(run_id):
    """Every profile-2 run as committed (check_committed_p2): a published drive.log is in the form and the verdict
    is the judge's; a withheld one is recorded as withheld."""
    check_committed_p2(RUNS_DIR / run_id)


@NEEDS_DEV_RUNS
def test_r29_committed_check_handles_a_withheld_folder(tmp_path):
    """A committed run folder whose drive.log was withheld (it lives only in the archive) is checked for the withheld
    record, not judged; the same folder with drive.log back in it fails the check."""
    src = next(RUNS_DIR / r for r in P2_RUNS if (RUNS_DIR / r / "drive.log").is_file()
               and not json.loads((RUNS_DIR / r / "verdict.json").read_text(encoding="utf-8")).get("withheld"))
    out = tmp_path / src.name
    shutil.copytree(src, out)
    (out / "drive.log").unlink()
    rec = json.loads((out / "verdict.json").read_text(encoding="utf-8"))
    rec.update(result="INVALID", reason=FORM, withheld=[f"drive.log: {FORM}"],
               drive_log_commitment="sha256:" + "0" * 64)
    (out / "verdict.json").write_text(json.dumps(rec, indent=1) + "\n", encoding="utf-8")
    assert check_committed_p2(out) == "withheld"
    shutil.copyfile(src / "drive.log", out / "drive.log")
    with pytest.raises(AssertionError):
        check_committed_p2(out)


# ------------------------------------------------- R27: no deadman, one reason, exact bytes, CLIENT gen, the stop

DM = "STATE from=DRIVE to=HOLD cause=deadman\n"
DM_BACK1 = "STATE from=HOLD to=DRIVE cause=safety_run gen=1\n"

R27_INVALID = {   # every seq is invented
    # (1) a HOLD entered by deadman, wherever it is
    "startup deadman, HOLD -> IDLE gen 1 before the first DRIVE (R25's IDLE before driving)": (
        "v1", D_PRE + "STATE from=IDLE to=HOLD cause=deadman\n" "STATE from=HOLD to=IDLE cause=safety_run gen=1\n"
        + I_D + KILL_IN + BACK + DRIVE_P2_STOPPED),
    "first entry into DRIVE from a startup deadman HOLD": ("v1", D_PRE + DEADMAN + KILL_IN + BACK + DRIVE_P2_STOPPED),
    "mid-run deadman under generation 1": ("v1", D_PRE + I_D + DM + DM_BACK1 + KILL_IN + BACK + DRIVE_P2_STOPPED),
    "mid-run deadman under generation 2": ("v1", D_PRE + I_D + KILL_IN + BACK + DM + BACK + DRIVE_P2_STOPPED),
    "five deadman cycles under generation 1": (
        "v1", D_PRE + I_D + (DM + DM_BACK1) * 5 + KILL_IN + BACK + DRIVE_P2_STOPPED),
    "a deadman HOLD left for STOPPED": (
        "v1", D_PRE + I_D + KILL_IN + BACK + DM + "STATE from=HOLD to=STOPPED cause=safety_stop gen=2\n"),
    "v2: a deadman cycle under generation 2, then the final idle": (
        "v2", D_PRE + I_D + KILL_IN + BACK + DM + BACK + DRIVE_P2_IDLE_END),
    "v2: a deadman after the final idle": (
        "v2", D_PRE + I_D + KILL_IN + BACK + DRIVE_P2_IDLE_END + "STATE from=IDLE to=HOLD cause=deadman\n"),
    "no kill: a deadman cycle": ("nokill", D_PRE + I_D + DM + DM_BACK1 + DRIVE_P2_STOPPED),
    # (3) the bytes as they are: a CR is in no form
    "CRLF line ends": ("v1", GOOD.replace("\n", "\r\n")),
    "one CRLF": ("v1", GOOD.replace(I_D, I_D[:-1] + "\r\n")),
    "a bare CR between two lines": ("v1", GOOD.replace(I_D, I_D[:-1] + "\r")),
    "the last line ends in a bare CR": ("v1", GOOD[:-1] + "\r"),
    # (4) a stop logic CLIENT line carries the generation it belongs to: 1 before the kill's disconnect, 2 after
    "generation 2 on the stop logic's CLIENT line before the kill": ("v1", GOOD.replace(" gen=1\n", " gen=2\n")),
    "generation 1 on the stop logic's CLIENT line after the kill": (
        "v1", D_PRE + I_D + KILL_IN.replace("gen=2", "gen=1") + BACK + DRIVE_P2_STOPPED),
    "generation 7 on the stop logic's CLIENT line after the kill": (
        "v1", D_PRE + I_D + KILL_IN.replace("gen=2", "gen=7") + BACK + DRIVE_P2_STOPPED),
    "generation 2 connects before generation 1 disconnects": (
        "v1", D_PRE + I_D + "CLIENT role=stoplogic scoid=65540 pid=146800671 gen=2\n" "DISCONNECT scoid=65539\n"
        + DRIVE_P2_STOPPED),
    "the stop logic disconnects again under generation 2": (
        "v1", GOOD + "DISCONNECT scoid=65540\n" "CLIENT role=stoplogic scoid=65541 pid=146900000 gen=2\n"),
    "no kill: the stop logic reconnects": (
        "nokill", D_PRE + I_D + DRIVE_P2_STOPPED + "DISCONNECT scoid=65539\n"
        "CLIENT role=stoplogic scoid=65540 pid=145711131 gen=1\n"),
    # (5) a run with a stop sample shows the drive's entry into STOPPED at it
    "stop run without a STOPPED line": ("v1", D_PRE + I_D + KILL_IN + BACK),
    "stop run whose drive never drove": ("v1", D_PRE),
    "no kill: stop run without a STOPPED line": ("nokill", D_PRE + I_D),
}


@pytest.mark.parametrize("shape", list(R27_INVALID))
def test_r27_drive_log_outside_the_grammar_is_invalid_and_withheld(shape):
    """R27: a deadman HOLD (1), a CR (3), a stop logic CLIENT line off its generation (4), a stop run without its
    STOPPED line (5): INVALID with the one reason (2), and drive_log_hold withholds drive.log with it"""
    base, drive = R27_INVALID[shape]
    make, rule, kill = R26_BASES[base]
    logs = make(**{"drive.log": drive})
    v = judge(logs, RS, rule, "ramp_sag", kill)
    assert v["result"] == "INVALID" and v["reason"] == FORM, v
    assert verdict.drive_log_hold(logs, kill) == FORM


# ------------------------------------------------- R29 (the second fix wave): the drive.log grammar before the batches

PUB = "PUBLISH policy=RR prio=9 runmask=0x1 inherit=0x1\n"
LIM = "CLIENT role=limiter scoid=65538 pid=155545627\n"
G1_CLIENT = "CLIENT role=stoplogic scoid=65539 pid=145711131 gen=1\n"
G2_CLIENT = "CLIENT role=stoplogic scoid=65540 pid=146800671 gen=2\n"
KILL_DISC = "DISCONNECT scoid=65539\n"
TO_HOLD = "STATE from=DRIVE to=HOLD cause=disconnect\n"
LIM_DISC = "DISCONNECT scoid=65538\n"   # the limiter's connection went away (a CMD send hit its bound)
assert D_PRE == D_START + PUB + LIM + G1_CLIENT and KILL_IN == KILL_DISC + TO_HOLD + G2_CLIENT


def first_drive(seq):
    return f"STATE from=IDLE to=DRIVE seq={seq} cause=cmd\n"


def p2_k2500(**over):
    """p2 with the kill at 2500, after the latch: generation 1 stops at 2010, generation 2 comes back stopped"""
    logs = p2(**{"killat.log": KILL_2500,
                 "stoplogic.log": start(1, PID1) + stop(1, 2010) + start(2, PID2, latched=1, stop_seq=2010,
                                                                       low_since=2010),
                 "stoplogic.diag": gen_line(1, PID1, fresh=1) + gen_line(2, PID2, last=2500)
                 + "NOEVAL from=2501 to=2503 gen=2 cause=restart\n",
                 "drive.log": D_PRE + I_D + DRIVE_P2_STOPPED + KILL_DISC + G2_CLIENT})
    logs.update(over)
    return logs


R29_BASES = {**R26_BASES, "k2500": (p2_k2500, "v1", 2500)}

R29_INVALID = {   # every seq is invented
    # (a) exactly one PUBLISH line
    "no PUBLISH line": ("v1", GOOD.replace(PUB, "")),
    "a second PUBLISH line before the kill": ("v1", D_PRE + I_D + PUB + KILL_IN + BACK + DRIVE_P2_STOPPED),
    "a second PUBLISH line at the end": ("v1", GOOD + PUB),
    # (b) exactly one CLIENT role=limiter line; (c) no DISCONNECT line but the kill's
    "no CLIENT role=limiter line": ("v1", GOOD.replace(LIM, "")),
    "the limiter reconnects: its DISCONNECT, then a second CLIENT role=limiter (the review's shape)": (
        "v1", D_PRE + I_D + LIM_DISC + LIM + KILL_IN + BACK + DRIVE_P2_STOPPED),
    "the limiter reconnects under generation 2": (
        "v1", D_PRE + I_D + KILL_IN + BACK + LIM_DISC + LIM.replace("65538", "65541") + DRIVE_P2_STOPPED),
    "v2: the limiter reconnects": ("v2", D_PRE + I_D + LIM_DISC + LIM + KILL_IN + BACK + DRIVE_P2_IDLE_END),
    "no kill: the limiter reconnects": ("nokill", D_PRE + I_D + LIM_DISC + LIM + DRIVE_P2_STOPPED),
    "k2500: the limiter reconnects after the stop": ("k2500", D_PRE + I_D + DRIVE_P2_STOPPED + LIM_DISC + LIM
                                                     + KILL_DISC + G2_CLIENT),
    "a second CLIENT role=limiter without a DISCONNECT": (
        "v1", D_PRE + I_D + LIM.replace("65538", "65541") + KILL_IN + BACK + DRIVE_P2_STOPPED),
    "the limiter's DISCONNECT alone": ("v1", D_PRE + I_D + LIM_DISC + KILL_IN + BACK + DRIVE_P2_STOPPED),
    "no kill: the limiter's DISCONNECT alone": ("nokill", D_PRE + I_D + DRIVE_P2_STOPPED + LIM_DISC),
    "a DISCONNECT of a connection the log never showed": (
        "v1", D_PRE + I_D + "DISCONNECT scoid=70000\n" + KILL_IN + BACK + DRIVE_P2_STOPPED),
    # (d) the line right after the kill's DISCONNECT is its HOLD line, unless the drive is STOPPED already
    "the kill's DISCONNECT not followed by HOLD while driving": (
        "v1", D_PRE + I_D + KILL_DISC + G2_CLIENT + DRIVE_P2_STOPPED),
    "v2: the kill's DISCONNECT not followed by HOLD, the final idle": (
        "v2", D_PRE + I_D + KILL_DISC + G2_CLIENT + DRIVE_P2_IDLE_END),
    "v2: the log ends with the kill's DISCONNECT": ("v2", D_PRE + I_D + KILL_DISC),
    "the kill's HOLD one line after its DISCONNECT": (
        "v1", D_PRE + I_D + KILL_DISC + G2_CLIENT + TO_HOLD + BACK + DRIVE_P2_STOPPED),
    "a kill while IDLE (no DRIVE before it, no HOLD line)": (
        "v1", D_PRE + KILL_DISC + G2_CLIENT + I_D + DRIVE_P2_STOPPED),
    "HOLD -> DRIVE before generation 2's CLIENT line": (
        "v1", D_PRE + I_D + KILL_DISC + TO_HOLD + BACK + G2_CLIENT + DRIVE_P2_STOPPED),
    "a line between generation 2's CLIENT line and HOLD -> DRIVE": (
        "v1", D_START + LIM + G1_CLIENT + I_D + KILL_IN + PUB + BACK + DRIVE_P2_STOPPED),
    # (e) each CLIENT role=stoplogic line has the pid of its generation's START line in stoplogic.log
    "generation 1's CLIENT line with another pid": ("v1", GOOD.replace("pid=145711131 gen=1", "pid=147849247 gen=1")),
    "generation 2's CLIENT line with generation 1's pid": (
        "v1", GOOD.replace("pid=146800671 gen=2", "pid=145711131 gen=2")),
    "k2500: generation 2's CLIENT line with another pid": (
        "k2500", D_PRE + I_D + DRIVE_P2_STOPPED + KILL_DISC + G2_CLIENT.replace("146800671", "147849247")),
    "no kill: the CLIENT line with another pid": (
        "nokill", D_PRE.replace("pid=145711131 gen=1", "pid=146800671 gen=1") + I_D + DRIVE_P2_STOPPED),
    # F3: the first entry into DRIVE is at seq 0 or 1
    "first DRIVE at seq 2": ("v1", GOOD.replace(I_D, first_drive(2))),
    "first DRIVE at seq 37": ("v1", GOOD.replace(I_D, first_drive(37))),
    "first DRIVE at seq 1499 (below the kill)": ("v1", GOOD.replace(I_D, first_drive(1499))),
    "first DRIVE through the first SAFETY at seq 37": (
        "v1", GOOD.replace(I_D, "STATE from=IDLE to=DRIVE seq=37 cause=safety_run\n")),
    "v2: first DRIVE at seq 37": ("v2", D_PRE + first_drive(37) + KILL_IN + BACK + DRIVE_P2_IDLE_END),
    "k2500: first DRIVE at seq 1499": ("k2500", D_PRE + first_drive(1499) + DRIVE_P2_STOPPED + KILL_DISC + G2_CLIENT),
    "no kill: first DRIVE at seq 2": ("nokill", D_PRE + first_drive(2) + DRIVE_P2_STOPPED),
    "no kill: first DRIVE at seq 1700": ("nokill", D_PRE + first_drive(1700) + DRIVE_P2_STOPPED),
}


@pytest.mark.parametrize("shape", list(R29_INVALID))
def test_r29_drive_log_outside_the_grammar_is_invalid_and_withheld(shape):
    """R29 (F1 a-e, F3): INVALID with the one reason (R27(2)), and drive_log_hold withholds drive.log with it"""
    base, drive = R29_INVALID[shape]
    make, rule, kill = R29_BASES[base]
    logs = make(**{"drive.log": drive})
    v = judge(logs, RS, rule, "ramp_sag", kill)
    assert v["result"] == "INVALID" and v["reason"] == FORM, v
    assert verdict.drive_log_hold(logs, kill) == FORM


R29_VALID = {
    "kill run, first DRIVE at 1": ("v1", GOOD, "stopped at #2010, as expected"),
    "kill run, first DRIVE at 0": ("v1", GOOD.replace(I_D, first_drive(0)), "stopped at #2010, as expected"),
    "first DRIVE through the first SAFETY at 0": (
        "v1", GOOD.replace(I_D, "STATE from=IDLE to=DRIVE seq=0 cause=safety_run\n"), "stopped at #2010, as expected"),
    "v2, first DRIVE at 0": ("v2", D_PRE + first_drive(0) + KILL_IN + BACK + DRIVE_P2_IDLE_END, "no stop, as expected"),
    "no kill, first DRIVE at 0": ("nokill", D_PRE + first_drive(0) + DRIVE_P2_STOPPED, "stopped at #2010, as expected"),
    "no kill, first DRIVE at 1": ("nokill", D_PRE + I_D + DRIVE_P2_STOPPED, "stopped at #2010, as expected"),
    "k2500: the kill after the stop, no HOLD (the drive is STOPPED)": (
        "k2500", D_PRE + I_D + DRIVE_P2_STOPPED + KILL_DISC + G2_CLIENT, "stopped at #2010, as expected"),
    "k2500: the log ends with the kill's DISCONNECT": (
        "k2500", D_PRE + I_D + DRIVE_P2_STOPPED + KILL_DISC, "stopped at #2010, as expected"),
}


@pytest.mark.parametrize("shape", list(R29_VALID))
def test_r29_drive_log_in_the_grammar_passes_and_is_published(shape):
    base, drive, want = R29_VALID[shape]
    make, rule, kill = R29_BASES[base]
    logs = make(**{"drive.log": drive})
    v = judge(logs, RS, rule, "ramp_sag", kill)
    assert v["result"] == "PASS" and v["reason"] == want, v
    assert verdict.drive_log_hold(logs, kill) is None


@pytest.mark.parametrize("base", ["v1", "v2", "k2500"])
@pytest.mark.parametrize("stoplogic_log", [None, "", "garbage\n"])
def test_r29_drive_log_hold_without_the_stop_logic_starts_withholds(base, stoplogic_log):
    """F1(e) fails closed: without stoplogic.log's START lines no CLIENT role=stoplogic pid can be shown to be its
    generation's, so drive.log is withheld (the judge is INVALID on stoplogic.log anyway)"""
    make, rule, kill = R29_BASES[base]
    logs = make(**{"stoplogic.log": stoplogic_log})
    assert verdict.drive_log_hold(make(), kill) is None
    assert verdict.drive_log_hold(logs, kill) == FORM
    assert judge(logs, RS, rule, "ramp_sag", kill)["result"] == "INVALID"


# ------------------------------------------------- R29 F5: what an INVALID verdict hides, for the internal archive only

@pytest.mark.parametrize("shape,words", [
    ("the limiter reconnects: its DISCONNECT, then a second CLIENT role=limiter (the review's shape)", "DISCONNECT"),
    ("no PUBLISH line", "PUBLISH"),
    ("the kill's DISCONNECT not followed by HOLD while driving", "HOLD"),
    ("generation 2's CLIENT line with generation 1's pid", "pid"),
    ("first DRIVE at seq 37", "first entry into DRIVE"),
])
def test_r29_judge_detail_names_the_grammar_rule_that_failed(shape, words):
    """judge(..., detail=[]) adds what the one published reason hides; verdict keys stay as they are"""
    base, drive = R29_INVALID[shape]
    make, rule, kill = R29_BASES[base]
    logs = make(**{"drive.log": drive})
    detail = []
    v = judge(logs, RS, rule, "ramp_sag", kill, detail=detail)
    assert v["result"] == "INVALID" and v["reason"] == FORM and set(v) == set(verdict.KEYS)
    assert len(detail) == 1 and detail[0].startswith("drive.log: ") and words in detail[0], detail
    assert v == judge(logs, RS, rule, "ramp_sag", kill)
    why = []
    assert verdict.drive_log_hold(logs, kill, detail=why) == FORM and why == detail


def test_r29_judge_detail_of_an_unreadable_line_quotes_it_and_a_pass_has_none():
    detail = []
    logs = v1_kill1500(**{"stoplogic.log": start(1, PID1) + start(2, PID2) + "STOP run=" + RUN + " gen=2 seq=20\n"})
    assert judge(logs, RS, "v1", "ramp_sag", 1500, detail=detail)["reason"] == "unreadable line in the stop logic log"
    assert len(detail) == 1 and "gen=2 seq=20" in detail[0], detail
    detail = []
    assert judge(p2(), RS, "v1", "ramp_sag", 1500, detail=detail)["result"] == "PASS" and detail == []
    assert verdict.drive_log_hold(p2(), 1500, detail=detail) is None and detail == []


# ------------------------------------------------- R31: the published STOP line has no ack= field


@pytest.mark.parametrize("ack", [None, "drive", "none"])
def test_r31_stop_line_with_and_without_ack_is_read(ack):
    """The STOP line since R31 has no ack=; the committed evidence has the older form with ack= (all of it ack=drive)"""
    logs = p2(**{"stoplogic.log": start(1, PID1) + start(2, PID2) + stop(2, 2010, ack=ack)})
    v = judge(logs, RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "PASS" and v["reason"] == "stopped at #2010, as expected", v
    assert v["stop_seq_log"] == 2010 and v["stop_seq_source"] == "stop_line"
    assert verdict.drive_log_hold(logs, 1500) is None


@pytest.mark.parametrize("tail", [" ack=", " ack=maybe", " ack=drive ack=drive", " ack", " acked=drive"])
def test_r31_stop_line_with_another_tail_is_unreadable(tail):
    logs = v1_kill1500(**{"stoplogic.log": start(1, PID1) + start(2, PID2) + stop(2, 2010)[:-1] + tail + "\n"})
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "unreadable line in the stop logic log")


def test_r31_target_prints_the_stop_line_without_ack():
    """The STOP printf of target/stoplogic/main.c, filled with sample values, is a STOP line the verdict reads, and
    it has no ack= field (whether the drive replied goes to stoplogic.diag only)"""
    src = (ROOT / "target" / "stoplogic" / "main.c").read_text(encoding="utf-8")
    fmts = re.findall(r'printf\("(STOP run=[^"]*)\\n"', src)
    assert len(fmts) == 1, fmts
    assert "ack" not in fmts[0]
    line = fmts[0]
    for spec, value in (("%s", RUN), ("%u", "2"), ("%u", "2010"), ("%llu", "40200"), ("%s", "BATTERY_CRITICAL"),
                        ("%.3f", "41.667")):
        assert spec in line
        line = line.replace(spec, value, 1)
    assert "%" not in line
    assert verdict.RE_STOP.fullmatch(line), line
    assert "ack=" not in src.split("int main(")[0].split("static void on_frame(")[1]


# ------------------------------------------------- L122, and the remaining review probes


def test_l122_torn_stop_is_invalid():
    logs = v1_kill1500()
    logs["stoplogic.diag"] += "TORN stop_seq=2010 reason=1 latched=0 (cleared)\n"
    is_invalid(judge(logs, RS, "v1", "ramp_sag", 1500), "stop decision half-written at kill")


def test_state_block_ahead_of_the_replay_is_invalid():
    """Review probe H8: last_seq 9999 in a session that ends at 4499 is not this replay's block."""
    is_invalid(judge(v1_kill1500(shm=shm(last_seq=9999)), RS, "v1", "ramp_sag", 1500), "ahead of the replay")


def test_shm_numbers_as_text_are_read():
    """Review probe E: samestopctl status numbers as strings must not crash or change the verdict."""
    logs = v1_kill1500()
    logs["shm"] = {k: (str(x) if isinstance(x, int) else x) for k, x in logs["shm"].items()}
    v = judge(logs, RS, "v1", "ramp_sag", 1500)
    assert v["result"] == "PASS", v["reason"]


def test_stop_active_not_true_or_false_is_invalid():
    """Review probe H10."""
    q = {**qpp(), "Robot/Safety/StopActive": "1"}
    is_final_state_invalid((v1_kill1500(qpp=q), RS, "v1", "ramp_sag", 1500), "QPP signals not read")
