"""Verdict for one replay run: PASS, FAIL or INVALID, with the reason in words.

judge() reads what the target wrote during the run and what it holds after it (keys of `logs`, all required):
  stoplogic.log     START / STOP / END lines of samestop-stoplogic (published with the run)
  stoplogic.diag    GEN / NOEVAL / INCONSISTENT / REOPEN / WAIT / STALE notes of the stop logic (plus the notes
                    in DIAG_IGNORED). They decide whether the run counts; nothing from them is copied into the
                    verdict (no counts, no spans).
  killat.log        ARM / KILL / NOKILL lines of samestopctl kill-at. KILL actual=M: the last frame the stop
                    logic had persisted in its state block (last_seq) when kill-at sent the kill (R17)
  sched.txt         the replay chain's scheduling, sampled by the runner before the replay (WHEN before) and after
                    the run (WHEN after): NAME <process> followed by pidin -p <process> -F "%a %b %N %p %i"; since
                    R33 each sample ends with the section of the observer samestop-sigtap (OBSERVERS)
  observer_forbidden (optional) True for a batch run (R33): no observer may run; absent or not True = allowed
  sched_profile     (optional) the scheduling the replay chain must show (SCHED_PROFILES): 2 for runs with
                    samestop-limiter (runner.SCHED_PROFILE); absent or None = 1, the chain before the limiter
  limiter.log       (profile 2) the START line of samestop-limiter; profile 1 never reads it
  drive.log         (profile 2) samestop-drive's stdout (target/drive/main.c); profile 1 never reads it
  shm               samestopctl status after the run (the stop logic's state block), as a dict
  qpp               {"Robot/Safety/StopSeq": .., "Robot/Safety/StopActive": .., "Robot/Safety/StopReason": ..,
                     "Robot/Replay/Seq": ..} after the run
  playback_rc       playback-tool's exit status
  session_last_seq  the last Replay.Seq of the replayed session
  run_id            (optional) every START / STOP / END / GEN line must carry it

One kill per run at most: with a kill, generation 1 is the one kill-at arms on and kills, and generation 2 is
the only restart. Generation 1 may evaluate one frame past kill_actual before the kill lands; nothing later.

INVALID - the run does not count, whatever it stopped on:
  - the stack did not start fresh, the stop logic ran another rule, or a generation ran without FIFO 40 on
    CPU0 (runmask 0x1); a process of the replay chain (qpp, playback-connector, samestop-drive,
    samestop-stoplogic) was off its SLM scheduling (CHAIN_SCHED, runmask 0x1) before the replay or after it;
    with scheduling profile 2 also samestop-limiter (35f), and samestop-drive did not have exactly one thread
    besides its main thread, its publish thread at 9r (DRIVE_PUBLISH_PRIO); the profile is not one of
    SCHED_PROFILES;
  - a batch run (observer_forbidden, R33) whose sched.txt lacks the observer section in a sample, or lists a
    samestop-sigtap thread in one (OBSERVER_REASON);
  - with scheduling profile 2: the limiter restarted during the run (another samestop-limiter pid after the run
    than before it, or more than one START line in limiter.log), its log is not exactly the START line of the
    process sched.txt shows, or that line does not say FIFO 35 on CPU0 (LIMITER_SCHED) (ruling R22); the drive
    log is missing or not in the one form a valid run gives it (rulings R26, R27, R29: a whole-file grammar,
    _drive_log_fault, with one reason whatever is wrong: "drive log not in the expected form");
  - the logs are incomplete or contain a line nobody documented; a stop decision was half-written at a kill (TORN);
    QPP's signals after the run were not read (published as FINAL_STATE_REASON only, R66; the specific text goes to
    the detail);
  - the kill was not performed on generation 1, landed late (past the decision sample or into a low stretch;
    generation 1 went on past kill_actual + 1; generation 2 restored a last_seq past kill_actual + 1 or resumed
    after kill_actual + 2), or the restart after it was not observed; a restart nobody asked for happened. A
    kill that landed late publishes one reason only, KILL_LATE_REASON (R54); which check failed goes to the detail;
  - the replay's last Replay.Seq is not the session's last sample;
  - a gap in evaluated frames covers the decision frame or the low stretch that leads to it (every sensitive
    range up to the one holding the decision frame: for v2 that includes the window start and the samples that
    closed earlier windows; with no decision frame: any sample near or below 42.0 V), or a consistency tripwire
    fired near a low sample;
  - the end of the replay is not accounted for (input lost);
  - a NOEVAL or INCONSISTENT line lies outside the kill window (design 5.6(4), ruling R16). The kill window
    runs from the sample kill-at saw (kill_actual) to the new generation's first evaluated frame: its restart
    gap and the lines that follow it without an evaluated frame in between. Without a restart gap the new
    generation's first frame may be one past kill_actual + 1 (the killed generation may have evaluated that).
  The last five (the replay's end and the stop logic's input checks) publish one reason only, INPUT_CHECK_REASON
  (R49, R54); which check failed goes to the detail.
FAIL    - a valid run whose stop is not the oracle's (stop logic log, QPP, or both), a stop that happened
          twice or was not restored after a restart.
PASS    - StopSeq from the log (STOP line, or a restarted generation's restored latch) == QPP StopSeq ==
          oracle with QPP StopReason BATTERY_CRITICAL, or no stop anywhere (QPP StopSeq 0, StopActive false,
          StopReason NONE) when the oracle expects none.

judge(..., detail=[]) and drive_log_hold(..., detail=[]) add what a reason hides (which line, which grammar rule)
to the list, for the runner's internal archive (invalid-detail.txt); it never goes into verdict.json (R29 F5).
"""
import re

KEYS = ("result", "reason", "stop_seq_log", "stop_seq_source", "stop_seq_qpp", "expected",
        "kill_requested", "kill_actual", "generations", "restart_ok")

SERVICE_SCHED = ("FIFO", 40, "0x1")  # samestop-stoplogic: FIFO 40 on CPU0
KILLAT_SCHED = ("RR", 20, "0x2")     # samestopctl kill-at: RR 20 on CPU1
STOP_REASON = "BATTERY_CRITICAL"     # the oracle models the battery rule only
NO_STOP_REASON = "NONE"              # QPP Safety.StopReason while nothing latched (catalog default)
# stoplogic.diag notes that do not take part in the verdict (target/stoplogic/main.c); any other word is INVALID
DIAG_IGNORED = {"CONF", "ERROR", "REWIND", "NODRIVE", "DRIVELOST", "MIRROR"}
# the replay chain as target/etc/samestop.xml configures it: main thread's pidin priority, runmask of every thread
# (server threads of qpp and the connector run at their clients' priority; they must stay on CPU0)
CHAIN_SCHED = {"qpp": "10r", "playback-connector": "10r", "samestop-drive": "30f", "samestop-stoplogic": "40f"}
CHAIN_RUNMASK = 0x1
# the run's sched_profile (R21; absent = 1): 1 = CHAIN_SCHED, the runs before the limiter; 2 = samestop-limiter at
# 35f joins the chain and samestop-drive has exactly one thread besides its main thread, its publish thread at
# DRIVE_PUBLISH_PRIO (every thread on CPU0, as in profile 1)
SCHED_PROFILES = {1: CHAIN_SCHED, 2: {**CHAIN_SCHED, "samestop-limiter": "35f"}}
DRIVE_PUBLISH_PRIO = "9r"
# samestop-limiter's START line (profile 2): policy, prio, runmask, inherit mask as target/etc/samestop.xml sets them
LIMITER_SCHED = ("FIFO", 35, "0x1", "0x1")
SCHED_WHEN = {"before": "before the replay", "after": "after the run"}
# R33: observers of the stack that sched.txt also lists (the runner's last NAME section of each sample); none may run
# during a batch run (observer_forbidden). Their sections are read, never part of the chain.
OBSERVERS = ("samestop-sigtap",)
OBSERVER_REASON = "an observer (samestop-sigtap) was running during a batch run"
# R49: the one published reason of every INVALID that the stop logic's input-validity checks cause (a gap in what it
# evaluated, a consistency tripwire, input lost, the end of the replay not accounted for; R54: a replay that did not
# reach its last sample; R59: a playback-tool exit status that is missing or not 0); which check failed, and where,
# goes to the detail only (the runner's invalid-detail.txt in the internal archive)
INPUT_CHECK_REASON = "a validity check of the stop logic's input failed (details kept in the internal archive)"
# R54: the one published reason of every INVALID whose kill did not land where the run planned it (past the decision
# sample, inside a low stretch, or with a generation that went on, restored or resumed past the sample kill-at saw);
# which check failed, and the samples, go to the detail only
KILL_LATE_REASON = "the kill did not land where the run planned it (details kept in the internal archive)"
# R66: the one published reason when QPP's signals after the run (StopSeq, StopActive, StopReason, Replay.Seq) were
# not read; the specific text, with what was read, goes to the detail only
FINAL_STATE_REASON = "the run's final signal state was not collected (details kept in the internal archive)"

RE_START = re.compile(r"START run=(?P<run>\S+) gen=(?P<gen>\d+) pid=(?P<pid>-?\d+) rule=(?P<rule>\S+) "
                      r"policy=(?P<policy>\S+) prio=(?P<prio>-?\d+) runmask=(?P<runmask>\S+) "
                      r"restored_latched=(?P<restored_latched>[01]) stop_seq=(?P<stop_seq>\d+) "
                      r"low_since=(?P<low_since>\d+)")
# R31: the STOP line has no ack= field since the STEG 2 fix wave (whether the drive replied goes to stoplogic.diag
# only); the committed evidence has the older form, which ends in ack=drive or ack=none. Both are read.
RE_STOP = re.compile(r"STOP run=(?P<run>\S+) gen=(?P<gen>\d+) seq=(?P<seq>\d+) t_rec_ms=\d+ "
                     r"reason=(?P<reason>\S+) v=\S+(?: ack=(?:drive|none))?")
RE_END = re.compile(r"END run=(?P<run>\S+) gen=(?P<gen>\d+)")
# drive.log (profile 2, R26/R27): the only lines it may hold, by kind, exactly as target/drive/main.c prints them;
# numbers as printf prints %u / %d (ASCII digits, no leading zero). END (with cycles and late_ticks) is not among them.
_U, _D = r"(?:0|[1-9][0-9]*)", r"-?(?:0|[1-9][0-9]*)"
_POLICY, _MASK = r"(?:FIFO|RR|OTHER|SPORADIC|UNKNOWN)", r"(?:0x[0-9a-f]+|unknown)"
_STATES = r"(?:IDLE|DRIVE|STOPPED)"
DRIVE_LINES = (
    ("START", re.compile(rf"START pid=(?P<pid>{_D}) name=/dev/name/local/samestop-drive policy={_POLICY} "
                         rf"prio={_D} runmask={_MASK} inherit={_MASK}")),
    ("PUBLISH", re.compile(rf"PUBLISH policy={_POLICY} prio={_D} runmask={_MASK} inherit={_MASK}")),
    ("STOPLOGIC", re.compile(rf"CLIENT role=stoplogic scoid=(?P<scoid>{_D}) pid=(?P<pid>{_D}) gen=(?P<gen>{_U})")),
    ("LIMITER", re.compile(rf"CLIENT role=limiter scoid={_D} pid={_D}")),
    ("DISCONNECT", re.compile(rf"DISCONNECT scoid=(?P<scoid>{_D})")),
    # the three forms of drive_state_line (target/drive/drive_model.c), with the causes main.c passes it
    ("STATE", re.compile(rf"STATE from=(?P<a>{_STATES}) to=(?P<b>{_STATES}) seq=(?P<seq>{_U}) "
                         r"cause=(?P<cause>safety_run|safety_stop|cmd|idle)")),
    ("STATE", re.compile(rf"STATE from=(?P<a>{_STATES}) to=(?P<b>HOLD) cause=(?P<cause>disconnect|deadman)")),
    ("STATE", re.compile(rf"STATE from=(?P<a>HOLD) to=(?P<b>{_STATES}) cause=(?P<cause>safety_run|safety_stop) "
                         rf"gen=(?P<gen>{_U})")),
)
# the only moves drive.log may show, of the drive model's (drive_model.c: STOPPED > HOLD > IDLE > DRIVE, STOPPED kept
# until a restart), each with the cause main.c gives it. No other: no HOLD but the kill's (no deadman, R27(1)), no
# way back into IDLE but the end, so IDLE -> DRIVE is the first entry into DRIVE and the only one.
DRIVE_LOG_MOVES = {("IDLE", "DRIVE"): {"cmd", "safety_run"},   # the first CMD or SAFETY: the drive starts
                   ("DRIVE", "HOLD"): {"disconnect"},           # the kill closed generation 1's connection
                   ("HOLD", "DRIVE"): {"safety_run"},           # generation 2's first SAFETY
                   ("DRIVE", "STOPPED"): {"safety_stop"},       # the stop
                   ("DRIVE", "IDLE"): {"idle"}}                 # the end: CMD ended with the last frame
DRIVE_LOG_FORM = "drive log not in the expected form"   # R27(2): the one reason for whatever is wrong with drive.log
RE_LIMITER_START = re.compile(r"START pid=(?P<pid>\d+) policy=(?P<policy>\S+) prio=(?P<prio>-?\d+) "
                              r"runmask=(?P<runmask>\S+) inherit=(?P<inherit>\S+)")

RE_DIAG = {
    "GEN": re.compile(r"GEN gen=(?P<gen>\d+) pid=(?P<pid>-?\d+) run=(?P<run>\S+) rule=(?P<rule>\S+) fresh=(?P<fresh>[01]) "
                      r"restored_last=(?P<restored_last>\d+)"),
    "NOEVAL": re.compile(r"NOEVAL from=(?P<a>\d+) to=(?P<b>\d+) gen=(?P<gen>\d+) cause=(?P<cause>\w+)(?: .*)?"),
    "INCONSISTENT": re.compile(r"INCONSISTENT seq=(?P<seq>\d+) begin=\d+ gen=(?P<gen>\d+)"),
    "REOPEN": re.compile(r"REOPEN gen=(?P<gen>\d+) on=(?P<on>\w+) err=.*"),
    "WAIT": re.compile(r"WAIT gen=(?P<gen>\d+) path=.*"),
    "STALE": re.compile(r"STALE .*"),
}

RE_ARM = re.compile(r"ARM requested=(?P<req>\d+) policy=(?P<policy>\S+) prio=(?P<prio>-?\d+) "
                    r"runmask=(?P<runmask>\S+) target_pid=(?P<target>\S+)")
RE_KILL = re.compile(r"KILL requested=(?P<req>\d+) actual=(?P<actual>\d+) pid=(?P<pid>\d+)")

# sched.txt: pidin -p <name> -F "%a %b %N %p %i" -> header, then per thread "pid tid name prio" and its masks
RE_PIDIN_HEADER = re.compile(r"pid\s+tid\s+name\s+prio")
RE_PIDIN_THREAD = re.compile(r"(?P<pid>\d+)\s+(?P<tid>\d+)\s+(?P<name>\S+)\s+(?P<prio>\d+[a-z])")
RE_PIDIN_RUNMASK = re.compile(r"Runmask\s*:\s*(?P<mask>0x[0-9a-fA-F]+)")
RE_PIDIN_INHERIT = re.compile(r"Inherit Mask\s*:\s*0x[0-9a-fA-F]+")

INT_FIELDS = ("gen", "pid", "prio", "restored_latched", "stop_seq", "low_since", "seq", "a", "b", "fresh", "req",
              "actual", "restored_last")


class _Verdict(Exception):
    """result and published reason; detail: what the reason hides (which line, which rule), internal only (R29 F5)"""

    def __init__(self, result, reason, detail=None):
        super().__init__(reason)
        self.result, self.reason, self.detail = result, reason, detail


def _invalid(reason, detail=None):
    raise _Verdict("INVALID", reason, detail)


def _invalid_input(specific, detail=None):
    """R49: INVALID with the published reason INPUT_CHECK_REASON; the specific reason, and what it hides, go to the
    detail only"""
    raise _Verdict("INVALID", INPUT_CHECK_REASON, f"{specific}: {detail}" if detail else specific)


def _invalid_kill(specific, detail=None):
    """R54: INVALID with the published reason KILL_LATE_REASON; the specific reason, and what it hides, go to the
    detail only"""
    raise _Verdict("INVALID", KILL_LATE_REASON, f"{specific}: {detail}" if detail else specific)


def _fail(reason):
    raise _Verdict("FAIL", reason)


def _fields(m):
    d = m.groupdict()
    return {k: (int(x) if k in INT_FIELDS else x) for k, x in d.items()}


def merge_ranges(ranges):
    """Inclusive (a, b) ranges -> sorted, overlapping and adjacent ones merged. Frames are never counted."""
    out = []
    for a, b in sorted(ranges):
        if out and a <= out[-1][1] + 1:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _inside(ranges, x):
    return any(a <= x <= b for a, b in ranges)


def _overlaps(ranges, others):
    return any(a <= d and c <= b for a, b in ranges for c, d in others)


def _parse_stoplogic(text):
    starts, stops, ends = [], [], []
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        for rx, dst in ((RE_START, starts), (RE_STOP, stops), (RE_END, ends)):
            m = rx.fullmatch(line)
            if m:
                dst.append(_fields(m))
                break
        else:
            _invalid("unreadable line in the stop logic log", f"stoplogic.log line {n}: {line!r}")
    return starts, stops, ends


def _parse_diag(text):
    d = {"gens": [], "noeval": [], "inconsistent": [], "trouble": set(), "stale": False}
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        word = line.split(" ", 1)[0]
        if word == "TORN":  # restore() found stop_seq / reason without the latch: killed in the middle of a stop
            _invalid("stop decision half-written at kill", f"stoplogic.diag line {n}: {line!r}")
        if word in DIAG_IGNORED:
            continue
        rx = RE_DIAG.get(word)
        if rx is None:
            _invalid("unknown line in the stop logic diagnostics", f"stoplogic.diag line {n}: {line!r}")
        m = rx.fullmatch(line)
        if not m:
            _invalid("unreadable line in the stop logic diagnostics", f"stoplogic.diag line {n}: {line!r}")
        f = _fields(m)
        if word == "GEN":
            d["gens"].append(f)
        elif word == "NOEVAL":
            d["noeval"].append(f)
        elif word == "INCONSISTENT":
            d["inconsistent"].append(f)
        elif word == "STALE":
            d["stale"] = True
        elif word == "REOPEN" and f["on"] != "snapshot":
            # a REOPEN from the poll loop: after START. Startup WAIT / REOPEN on=snapshot come before START.
            d["trouble"].add(f["gen"])
    return d


def _parse_killat(text):
    k = {"arms": [], "kills": [], "nokill": False}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        word = line.split(" ", 1)[0]
        if word == "NOKILL":
            k["nokill"] = True
            continue
        rx = {"ARM": RE_ARM, "KILL": RE_KILL}.get(word)
        m = rx.fullmatch(line) if rx else None
        if not m:
            _invalid("unreadable line in the kill-at log", f"killat.log: {line!r}")
        k["arms" if word == "ARM" else "kills"].append(_fields(m))
    return k


def observer_running(pidin_text):
    """R33: pidin -p <observer> -F "%a %b %N %p %i" output -> True if it lists a thread (any RE_PIDIN_THREAD line);
    the header alone, or nothing, is False"""
    return any(RE_PIDIN_THREAD.fullmatch(line.strip()) for line in (pidin_text or "").splitlines())


def _parse_sched(text, chain):
    """sched.txt -> {when: {process name: [{"pid", "tid", "name", "prio", "runmask"}, ...]}} for the names in chain
    and in OBSERVERS"""
    out, when, name, thread = {}, None, None, None
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        word, _, rest = line.partition(" ")
        if word == "WHEN" and rest in SCHED_WHEN and rest not in out:
            when, name, out[rest] = rest, None, {}
            continue
        if word == "NAME" and when is not None and (rest in chain or rest in OBSERVERS) and rest not in out[when]:
            name, thread, out[when][rest] = rest, None, []
            continue
        if name is None:
            _invalid("unreadable line in the scheduling record", f"sched.txt: {line!r} outside a WHEN / NAME section")
        if RE_PIDIN_HEADER.fullmatch(line) or RE_PIDIN_INHERIT.fullmatch(line):
            continue
        m = RE_PIDIN_THREAD.fullmatch(line)
        if m:
            thread = {"pid": int(m["pid"]), "tid": int(m["tid"]), "name": m["name"], "prio": m["prio"], "runmask": None}
            out[when][name].append(thread)
            continue
        m = RE_PIDIN_RUNMASK.fullmatch(line)
        if m and thread is not None and thread["runmask"] is None:
            thread["runmask"] = int(m["mask"], 16)
            continue
        _invalid("unreadable line in the scheduling record", f"sched.txt ({when}, {name}): {line!r}")
    return out


def _check_sched_when(rec, when, chain, profile):
    """One sample (when) of the parsed sched.txt: every process of the chain found as one process (a process with no
    section counts as not found), its main thread at the chain's prio and every thread on CPU0; profile 2 also: the
    drive's one publish thread at DRIVE_PUBLISH_PRIO. Raises _Verdict (INVALID) on the first thing off."""
    when_text = SCHED_WHEN[when]
    sample = rec.get(when, {})
    for name, want in chain.items():
        threads = sample.get(name, [])
        main = [t for t in threads if t["tid"] == 1]
        seen = f"sched.txt ({when}, {name}): {threads}"
        if len(main) != 1 or len({t["pid"] for t in threads}) != 1 or \
                any(t["name"] != name or t["runmask"] is None for t in threads):
            _invalid(f"scheduling record: {name} not found as one process {when_text}", seen)
        if main[0]["prio"] != want or any(t["runmask"] != CHAIN_RUNMASK for t in threads):
            _invalid(f"scheduling: {name} ran off {want} on CPU0 (runmask 0x{CHAIN_RUNMASK:x}) {when_text}", seen)
    if profile >= 2:
        publish = [t for t in sample.get("samestop-drive", []) if t["tid"] != 1]
        if len(publish) != 1 or publish[0]["prio"] != DRIVE_PUBLISH_PRIO:
            _invalid(f"scheduling: samestop-drive without exactly one {DRIVE_PUBLISH_PRIO} publish thread "
                     f"{when_text}", f"sched.txt ({when}, samestop-drive): {sample.get('samestop-drive')}")


def sched_sample_ok(section, profile):
    """M4: one WHEN sample of sched.txt as the runner takes it ("WHEN <when>" and its NAME sections) -> True if the
    chain of the scheduling profile is on its SLM scheduling in it (_check_sched_when), False for anything else (an
    unreadable line, no sample or more than one, an unknown profile). The runner samples once more on False."""
    if type(profile) is not int or profile not in SCHED_PROFILES:
        return False
    chain = SCHED_PROFILES[profile]
    try:
        rec = _parse_sched(section or "", chain)
        if len(rec) != 1:
            return False
        _check_sched_when(rec, next(iter(rec)), chain, profile)
    except _Verdict:
        return False
    return True


def _check_sched(text, starts, profile, observer_forbidden=False):
    """M5: the replay chain of the run's scheduling profile (SCHED_PROFILES; None = 1) on its SLM scheduling, before
    the replay (generation 1) and after the run (the last generation). Profile 1: qpp, playback-connector,
    samestop-drive and samestop-stoplogic; profile 2 adds samestop-limiter and the drive's one publish thread.
    R33, observer_forbidden (a batch run): both samples must hold the section of every observer (OBSERVERS), and
    none may list a thread (OBSERVER_REASON). Without it an observer section is read and ignored.
    -> (profile, the parsed record)"""
    if profile is None:
        profile = 1
    if type(profile) is not int or profile not in SCHED_PROFILES:
        _invalid(f"scheduling: unknown scheduling profile {profile!r}")
    chain = SCHED_PROFILES[profile]
    if not text or not text.strip():
        _invalid("scheduling of the replay chain not recorded")
    rec = _parse_sched(text, chain)
    if observer_forbidden:
        if any(w not in rec or o not in rec[w] for w in SCHED_WHEN for o in OBSERVERS):
            _invalid("scheduling of the replay chain not recorded",
                     "sched.txt: an observer section is missing in a batch run")
        for when in SCHED_WHEN:
            for o in OBSERVERS:
                if rec[when][o]:
                    _invalid(OBSERVER_REASON, f"sched.txt ({when}, {o}): {rec[when][o]}")
    if set(rec) != set(SCHED_WHEN) or any(set(rec[w]) - set(OBSERVERS) != set(chain) for w in rec):
        _invalid("scheduling of the replay chain not recorded")
    for when in SCHED_WHEN:
        _check_sched_when(rec, when, chain, profile)
    if rec["before"]["samestop-stoplogic"][0]["pid"] != starts[0]["pid"] or \
            rec["after"]["samestop-stoplogic"][0]["pid"] != starts[-1]["pid"]:
        _invalid("scheduling record does not show this run's stop logic generations",
                 f"sched.txt stop logic pids {rec['before']['samestop-stoplogic'][0]['pid']} / "
                 f"{rec['after']['samestop-stoplogic'][0]['pid']}, START pids {[s['pid'] for s in starts]}")
    return profile, rec


def _limiter_lines(text):
    """limiter.log -> its non-empty lines and how many of them are START lines"""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return lines, sum(line.split(" ", 1)[0] == "START" for line in lines)


def _check_limiter(rec, text):
    """R22 (profile 2): one samestop-limiter process for the whole run. sched.txt shows the same pid before the
    replay and after the run, and limiter.log is exactly that process's START line: reset empties the log before
    the run and the runner collects it while the limiter still runs, so a second START line is a restart by SLM
    and an END line a stop (neither is accepted)."""
    pids = [rec[when]["samestop-limiter"][0]["pid"] for when in SCHED_WHEN]
    lines, n_start = _limiter_lines(text)
    seen = f"limiter pids in sched.txt {pids}; limiter.log {lines!r}"
    if pids[0] != pids[1] or n_start > 1:
        _invalid("limiter restarted during the run", seen)
    m = RE_LIMITER_START.fullmatch(lines[0]) if len(lines) == 1 else None
    if m is None or int(m["pid"]) != pids[0]:
        _invalid("limiter log not as expected", seen)
    if (m["policy"], int(m["prio"]), m["runmask"], m["inherit"]) != LIMITER_SCHED:
        _invalid("samestop-limiter started without FIFO 35 on CPU0 (runmask 0x1, inherit mask 0x1)", seen)


def _pids(rec, name):
    """the parsed sched.txt -> (pid before the replay, pid after the run) of one process of the chain, or None unless
    both samples show it as one process"""
    pids = [{t["pid"] for t in rec.get(when, {}).get(name, [])} for when in SCHED_WHEN]
    return (min(pids[0]), min(pids[1])) if all(len(p) == 1 for p in pids) else None


def _stop_sample(starts, stops):
    """the stop sample of the stop logic's log, as the verdict takes it: the STOP line's seq, else the stop_seq a
    restarted generation restored, else None (no stop)"""
    if stops:
        return stops[0]["seq"]
    restored = next((s for s in starts if s["restored_latched"]), None)
    return restored["stop_seq"] if restored else None


def _drive_line(line):
    """one line of drive.log -> (kind, fields) by DRIVE_LINES, or None if it is in none of their forms"""
    for kind, rx in DRIVE_LINES:
        m = rx.fullmatch(line)
        if m:
            return kind, m.groupdict()
    return None


FIRST_DRIVE_SEQS = (0, 1)   # R29 (F3): the first entry into DRIVE comes with the first SAFETY's seq (0) or frame 1


def _generation_pids(starts):
    """stoplogic.log's START lines -> {generation: pid}, None if a generation has more than one START line"""
    pids = {}
    for s in starts:
        if s["gen"] in pids:
            return None
        pids[s["gen"]] = s["pid"]
    return pids


def _drive_log_fault(text, drive_pids, kill_requested, stop_seq, last_seq, stoplogic_pids):
    """R26/R27/R29 (profile 2): None if drive.log is in the one form a valid run gives it, else what is wrong with it
    (for the internal archive only; the published reason is always DRIVE_LOG_FORM). The text is taken exactly as
    collected (a CR is in no form) and whatever the grammar does not know fails closed:
      1. every line ends in a newline and is in a form of DRIVE_LINES; the first is the drive's START line and the
         only one, with the samestop-drive pid both samples of sched.txt show (drive_pids); no END line; exactly one
         PUBLISH line and exactly one CLIENT role=limiter line (R29: the limiter never lost its connection);
      2. the stop logic's generation is 1 until the kill and 2 from it on. The kill is the DISCONNECT of the stop
         logic's connection (the scoid of its last CLIENT line): once, and only in a kill run; there is no other
         DISCONNECT line (R29). Each CLIENT role=stoplogic line carries the generation of its time and the pid of
         that generation's START line in stoplogic.log (stoplogic_pids, R29), and so does the SAFETY that leaves HOLD;
      3. the STATE lines chain from IDLE (each from is the previous to) through DRIVE_LOG_MOVES only: IDLE -> DRIVE at
         seq 0 or 1 (FIRST_DRIVE_SEQS, R29); DRIVE -> HOLD on the line right after the kill's DISCONNECT, and that
         line is it unless the drive is STOPPED already (R29); HOLD -> DRIVE on the line right after generation 2's
         CLIENT line (R29); DRIVE -> STOPPED at the stop sample (stop_seq); DRIVE -> IDLE as the last STATE line, at
         the session's last sample (last_seq);
      4. the drive ends in STOPPED exactly when the run has a stop sample, and never in HOLD.
    So each seq published is 0 or 1, the stop sample or the last sample, and no line shows a connection that was
    dropped after a send got no reply: no published line can be read against another to bound how long a restart or
    a send took (licence 4.6(i), M9)."""
    if not isinstance(text, str):
        return "not collected"
    if kill_requested is not None and type(kill_requested) is not int:
        return f"the run's requested kill {kill_requested!r} is not a sample number"
    lines = text.split("\n")
    if lines[-1]:
        return f"the last line {lines[-1]!r} does not end in a newline"
    tokens = [_drive_line(line) for line in lines[:-1]]
    if not tokens:
        return "empty"
    bad = next((i for i, t in enumerate(tokens) if t is None), None)
    if bad is not None:
        return f"line {bad + 1} {lines[bad]!r} is in no form of target/drive/main.c"
    if tokens[0][0] != "START":
        return f"line 1 {lines[0]!r} is not the drive's START line"
    if drive_pids != (int(tokens[0][1]["pid"]),) * 2:
        return f"the START pid is not the one samestop-drive pid both samples of sched.txt show ({drive_pids})"
    last = max((i for i, (kind, _) in enumerate(tokens) if kind == "STATE"), default=0)
    state, gen, scoid, kill_line, need_hold = "IDLE", 1, None, None, False
    once = {"PUBLISH": 0, "LIMITER": 0}
    for i, (kind, f) in enumerate(tokens[1:], 1):
        at = f"line {i + 1} {lines[i]!r}"
        if need_hold and (kind, f.get("a"), f.get("b")) != ("STATE", "DRIVE", "HOLD"):
            return f"{at}: the line right after the kill's DISCONNECT is not its STATE from=DRIVE to=HOLD line"
        need_hold = False
        if kind == "START":
            return f"{at}: a second START line (the drive restarted)"
        if kind in once:
            once[kind] += 1
            if once[kind] > 1:
                return f"{at}: a second {'PUBLISH' if kind == 'PUBLISH' else 'CLIENT role=limiter'} line"
        elif kind == "STOPLOGIC":
            g, pid = int(f["gen"]), int(f["pid"])
            if g != gen:
                return f"{at}: CLIENT role=stoplogic of generation {g} while generation {gen} is current"
            if stoplogic_pids is None or stoplogic_pids.get(g) != pid:
                return (f"{at}: pid {pid} is not the pid on stoplogic.log's START line of generation {g} "
                        f"({None if stoplogic_pids is None else stoplogic_pids.get(g)})")
            scoid = f["scoid"]
        elif kind == "DISCONNECT":
            if scoid is None or f["scoid"] != scoid:
                return f"{at}: a DISCONNECT that is not the kill's (the stop logic's connection is scoid {scoid})"
            if not kill_requested or kill_line is not None:
                return f"{at}: the stop logic's connection went away " + (
                    "a second time" if kill_requested else "in a run without a kill")
            gen, scoid, kill_line, need_hold = 2, None, i, state != "STOPPED"
        elif kind == "STATE":
            move, seq = (f["a"], f["b"]), int(f["seq"]) if f.get("seq") is not None else None
            if f["a"] != state:
                return f"{at}: from={f['a']} does not chain on the drive's state {state}"
            if f["cause"] not in DRIVE_LOG_MOVES.get(move, ()):
                return f"{at}: a move or cause the drive.log grammar does not allow"
            if move == ("IDLE", "DRIVE") and seq not in FIRST_DRIVE_SEQS:
                return f"{at}: the first entry into DRIVE at seq {seq}, not at 0 or 1"
            if move == ("DRIVE", "HOLD") and kill_line != i - 1:
                return f"{at}: DRIVE -> HOLD is not on the line right after the kill's DISCONNECT"
            if move == ("HOLD", "DRIVE") and (int(f["gen"]) != gen or tokens[i - 1][0] != "STOPLOGIC"):
                return f"{at}: HOLD -> DRIVE is not on the line right after generation {gen}'s CLIENT line"
            if move == ("DRIVE", "STOPPED") and seq != stop_seq:
                return f"{at}: STOPPED at another sample than the stop sample {stop_seq}"
            if move == ("DRIVE", "IDLE") and not (i == last and type(last_seq) is int and seq == last_seq):
                return f"{at}: DRIVE -> IDLE is not the last STATE line at the session's last sample {last_seq}"
            state = f["b"]
    if need_hold:
        return "the log ends right after the kill's DISCONNECT, without the drive's HOLD line"
    if once["PUBLISH"] != 1:
        return "no PUBLISH line"
    if once["LIMITER"] != 1:
        return "no CLIENT role=limiter line"
    if state == "HOLD":
        return "the drive ends in HOLD"
    if (state == "STOPPED") != (stop_seq is not None):
        return f"the drive ends in {state} although the stop sample is {stop_seq}"
    return None


def _check_drive_log(text, drive_pids, kill_requested, stop_seq, last_seq, stoplogic_pids):
    """R26/R27/R29 (profile 2): drive.log collected and in the expected form (_drive_log_fault); one reason for
    whatever is wrong with it, a missing log included; what is wrong goes into the internal detail only"""
    fault = _drive_log_fault(text, drive_pids, kill_requested, stop_seq, last_seq, stoplogic_pids)
    if fault is not None:
        _invalid(DRIVE_LOG_FORM, f"drive.log: {fault}")


def drive_log_hold(logs, kill_requested, detail=None):
    """R22/R23/R26/R27/R29: why this run's drive.log must not be published (the runner keeps it in the internal
    archive), or None. Profile 1 (no limiter): None. Otherwise withholding fails closed: drive.log is published only
    when one limiter process for the whole run is shown (limiter.log collected with exactly one line, the START line
    of the single samestop-limiter pid both readable samples of sched.txt show) and drive.log is in the expected form
    (_drive_log_fault: with the kill the run requested, the stop sample and the START pids of stoplogic.log, none of
    them known if that is unreadable, and the session's last sample); if it is not, the one reason DRIVE_LOG_FORM.
    detail (a list): gets what is wrong with drive.log, for the internal archive only. Never raises."""
    profile = logs.get("sched_profile")
    if profile is None or (type(profile) is int and profile == 1):
        return None
    if type(profile) is not int or profile not in SCHED_PROFILES:
        return "one limiter process for the whole run not shown"
    try:
        rec = _parse_sched(logs.get("sched.txt") or "", SCHED_PROFILES[profile])
    except _Verdict:
        rec = {}
    text = logs.get("limiter.log")
    lines, n_start = _limiter_lines(text)
    pids = _pids(rec, "samestop-limiter")
    if n_start > 1 or (pids is not None and pids[0] != pids[1]):
        return "limiter restarted"
    m = RE_LIMITER_START.fullmatch(lines[0]) if text is not None and len(lines) == 1 else None
    if m is None or pids is None or int(m["pid"]) != pids[0]:
        return "one limiter process for the whole run not shown"
    if logs.get("drive.log") is None:
        return None   # nothing collected, nothing to publish
    try:
        starts, stops, _ = _parse_stoplogic(logs.get("stoplogic.log") or "")
        stop_seq, stoplogic_pids = _stop_sample(starts, stops), _generation_pids(starts)
    except _Verdict:
        # no stop sample and no START pid known: a DRIVE -> STOPPED or CLIENT role=stoplogic line cannot be shown right
        stop_seq = stoplogic_pids = None
    fault = _drive_log_fault(logs["drive.log"], _pids(rec, "samestop-drive"), kill_requested, stop_seq,
                             logs.get("session_last_seq"), stoplogic_pids)
    if fault is None:
        return None
    if detail is not None:
        detail.append(f"drive.log: {fault}")
    return DRIVE_LOG_FORM


def _sched(s):
    return (s["policy"], s["prio"], s["runmask"])


def _int_or_none(x):
    try:
        return int(str(x).strip())
    except (TypeError, ValueError):
        return None


def judge(logs, expected, rule, rec, kill_requested, run_id=None, detail=None):
    """-> dict with the keys in KEYS; result PASS | FAIL | INVALID and reason in words (no diagnostics).
    detail (a list): gets what the reason hides, if anything (which line, which rule failed): for the internal archive
    only (runner: invalid-detail.txt), never for verdict.json (R29 F5)."""
    v = {k: None for k in KEYS}
    v.update(result="INVALID", reason="", expected=expected[rule], kill_requested=kill_requested or None,
             generations=[])
    try:
        _judge(v, logs, expected, rule, rec, kill_requested or None, run_id or logs.get("run_id"))
    except _Verdict as d:
        v["result"], v["reason"] = d.result, d.reason
        if detail is not None and d.detail:
            detail.append(d.detail)
    return v


def _judge(v, logs, expected, rule, rec, kill_requested, run_id):
    # --- the replay itself
    if logs.get("playback_rc") is None:   # R59: published as the input check (R49), the specific text to the detail
        _invalid_input("playback-tool exit status not recorded")
    if logs["playback_rc"] != 0:
        _invalid_input("playback-tool did not finish the replay", f"exit status {logs['playback_rc']}")
    if logs.get("session_last_seq") is None:
        _invalid("last sample of the session not known")
    text = logs.get("stoplogic.log")
    if not text or not text.strip():
        _invalid("stop logic log missing or empty")
    starts, stops, ends = _parse_stoplogic(text)
    v["generations"] = [{k: s[k] for k in ("gen", "pid", "policy", "prio", "runmask", "restored_latched", "stop_seq",
                                           "low_since")} for s in starts]
    if not starts:
        _invalid("the stop logic never started (no START line)")
    if logs.get("stoplogic.diag") is None:
        _invalid("stop logic diagnostics missing")
    diag = _parse_diag(logs["stoplogic.diag"])
    kill = _parse_killat(logs.get("killat.log"))
    shm = dict(logs["shm"]) if isinstance(logs.get("shm"), dict) else None
    if shm is not None:  # numbers as samestopctl status prints them; text is read too, never compared as text
        for key in ("generation", "last_seq"):
            shm[key] = _int_or_none(shm.get(key))

    # --- what the restart after the kill looks like (decided below, in order)
    if kill_requested:
        killed_gen = nxt = None
        if len(kill["kills"]) == 1:
            v["kill_actual"] = kill["kills"][0]["actual"]
            killed_gen = next((s["gen"] for s in starts if s["pid"] == kill["kills"][0]["pid"]), None)
        if killed_gen is not None:
            nxt = next((s for s in starts if s["gen"] == killed_gen + 1), None)
        seen = nxt is not None and (
            any(n["gen"] == nxt["gen"] and n["cause"] == "restart" for n in diag["noeval"])
            or any(s["gen"] >= nxt["gen"] for s in stops)
            or (shm is not None and _int_or_none(shm.get("generation")) is not None
                and shm["generation"] >= nxt["gen"] and _int_or_none(shm.get("last_seq")) is not None
                and shm["last_seq"] > v["kill_actual"]))
        v["restart_ok"] = bool(seen and _sched(nxt) == SERVICE_SCHED)

    # --- a fresh stack, this run, this rule, the designed scheduling, complete logs
    if run_id and any(x["run"] != run_id for x in starts + stops + ends + diag["gens"]):
        _invalid("log lines from another run")
    first = starts[0]
    if first["gen"] != 1 or first["restored_latched"] or first["stop_seq"] or first["low_since"]:
        _invalid("first start not fresh: state left from an earlier run")
    if diag["stale"]:
        _invalid("state block not fresh: it belongs to another run or rule")
    if any(g["gen"] == 0 for g in diag["gens"]):
        _invalid("a stop logic process could not open its state block")
    for s in starts + diag["gens"]:
        if s["rule"] != rule:
            _invalid(f"the stop logic ran rule {s['rule']}, not the requested {rule}")
    for s in starts:
        if _sched(s) != SERVICE_SCHED:
            who = "generation 1" if s["gen"] == 1 else f"restarted generation {s['gen']}"
            _invalid(f"{who} ran without FIFO 40 on CPU0 (runmask 0x1)")
    if [s["gen"] for s in starts] != list(range(1, len(starts) + 1)) or \
            any(g["gen"] > len(starts) for g in diag["gens"]):
        _invalid("a stop logic generation never printed its START line")
    if any(s["gen"] > len(starts) for s in stops + ends):
        _invalid("STOP line from a generation that never started")
    if [(g["gen"], g["pid"]) for g in diag["gens"]] != [(s["gen"], s["pid"]) for s in starts]:
        _invalid("stop logic diagnostics incomplete")
    if not diag["gens"][0]["fresh"] or diag["gens"][0]["restored_last"]:
        _invalid("first start not fresh: state block kept from an earlier run")

    # --- the kill and the restart
    df = expected["decision_frames"][rule]
    sens = [tuple(r) for r in expected["sensitive_ranges"]]
    if kill_requested:
        if kill["nokill"]:
            _invalid("kill not performed")
        if not kill["arms"]:
            _invalid("kill-at did not run")
        if len(kill["arms"]) > 1 or len(kill["kills"]) > 1:
            _invalid("kill-at log has more than one ARM or KILL line")
        if not kill["kills"]:
            _invalid("kill not performed")
        arm, k = kill["arms"][0], kill["kills"][0]
        if arm["req"] != kill_requested or k["req"] != kill_requested:
            _invalid("kill-at was armed for another sample")
        if _sched(arm) != KILLAT_SCHED:
            _invalid("kill-at did not run on CPU1 at RR 20")
        if k["actual"] < kill_requested:
            _invalid("kill-at log inconsistent: killed before the requested sample")
        if not (arm["target"] == str(k["pid"]) == str(first["pid"])):
            _invalid("kill-at did not arm on and kill generation 1 (unexpected restart or several stop logic copies)")
        where = f"kill requested {kill_requested}, kill-at saw {k['actual']}"
        if df is not None and kill_requested <= df <= k["actual"]:
            _invalid_kill("kill landed late, past the decision sample", f"{where}, decision sample {df}")
        if _overlaps([(kill_requested, k["actual"])], sens):
            _invalid_kill("kill landed late, inside a stretch near or below 42.0 V", f"{where}, stretches {sens}")
        # R17: kill_actual is the last frame generation 1 had persisted when kill-at sent the kill. Generation 1
        # may evaluate one more frame before the kill lands; generation 2 restores at most that and resumes after it.
        ka, g1 = k["actual"], first["gen"]
        if any(s["gen"] == g1 and s["seq"] > ka + 1 for s in stops) or \
                any(n["gen"] == g1 and n["b"] > ka + 1 for n in diag["noeval"]) or \
                any(i["gen"] == g1 and i["seq"] > ka + 1 for i in diag["inconsistent"]):
            _invalid_kill("kill landed late: the killed generation went on past the sample kill-at saw", where)
        g2 = next((g for g in diag["gens"] if g["gen"] == g1 + 1), None)
        if g2 is not None and g2["restored_last"] > ka + 1:
            _invalid_kill("kill landed late: the restarted generation restored a later sample than kill-at saw",
                          f"{where}, restored_last {g2['restored_last']}")
        if g2 is not None and g2["restored_last"] < ka:
            _invalid("kill-at log disagrees with the state the restarted generation restored")
        restart_from = [n["a"] for n in diag["noeval"] if n["gen"] == g1 + 1 and n["cause"] == "restart"]
        if restart_from and min(restart_from) > ka + 2:
            _invalid_kill("kill landed late: the restarted generation resumed after a later sample",
                          f"{where}, resumed after {min(restart_from)}")
        if len(starts) == 1:
            _invalid("restart not observed after the kill")
        if len(starts) > 2:
            _invalid("unexpected restart of the stop logic")
        if not v["restart_ok"]:
            _invalid("restart not observed after the kill")
    else:
        if kill["arms"] or kill["kills"] or kill["nokill"]:
            _invalid("kill-at ran in a run without a kill")
        if len(starts) != 1:
            _invalid("unexpected restart of the stop logic")

    # --- state after the run
    qpp = logs.get("qpp") if isinstance(logs.get("qpp"), dict) else None
    if shm is None or shm.get("shm") != "present" or _int_or_none(shm.get("last_seq")) is None \
            or _int_or_none(shm.get("generation")) is None:
        _invalid("stop logic state not read after the run")
    if shm["generation"] != len(starts):
        _invalid("unexpected restart: the state block counts another generation")
    q_seq, q_active, q_reason = (None, None, None) if qpp is None else (
        qpp.get("Robot/Safety/StopSeq"), qpp.get("Robot/Safety/StopActive"), qpp.get("Robot/Safety/StopReason"))
    final = None if qpp is None else _int_or_none(qpp.get("Robot/Replay/Seq"))
    if _int_or_none(q_seq) is None or q_active not in ("true", "false") or final is None or \
            not isinstance(q_reason, str) or not q_reason.strip():   # R66: the specific text to the detail
        _invalid(FINAL_STATE_REASON, f"QPP signals not read after the run: {logs.get('qpp')!r}")
    if final != logs["session_last_seq"]:
        _invalid_input("the replay did not reach its last sample",
                       f"QPP Replay.Seq {final} after the run, last sample {logs['session_last_seq']}")
    if shm["last_seq"] > final:
        _invalid("stop logic state is ahead of the replay (not this run's block)")
    profile, sched = _check_sched(logs.get("sched.txt"), starts, logs.get("sched_profile"),
                                  logs.get("observer_forbidden") is True)
    if profile >= 2:
        _check_limiter(sched, logs.get("limiter.log"))
        _check_drive_log(logs.get("drive.log"), _pids(sched, "samestop-drive"), kill_requested,
                         _stop_sample(starts, stops), logs["session_last_seq"], _generation_pids(starts))

    # --- luckregel: no gap over the decision frame (or, without one, over a low sample); no tripwire near it
    gaps = merge_ranges([(n["a"], n["b"]) for n in diag["noeval"]])
    if df is not None:
        # the stretch that holds the decision frame (for v2: from the window start) and every earlier one (for v2:
        # the samples that closed earlier windows); frames after the latch cannot change the stop
        end = next((b for a, b in sens if a <= df <= b), df)
        if _overlaps(gaps, merge_ranges([r for r in sens if r[1] <= end] + [(df, df)])):
            _invalid_input("gap in evaluated frames covers the decision frame or the low stretch leading to it",
                           f"stoplogic.diag gaps {gaps}")
    elif _overlaps(gaps, sens):
        _invalid_input("gap in evaluated frames covers a sample near or below 42.0 V", f"stoplogic.diag gaps {gaps}")
    for i in diag["inconsistent"]:
        if i["seq"] == df or _inside(sens, i["seq"]):
            _invalid_input("consistency tripwire near decision frame" if df is not None
                           else "consistency tripwire near a sample below 42.0 V",
                           f"stoplogic.diag INCONSISTENT seq={i['seq']} gen={i['gen']}")

    # --- the end of the replay must be accounted for (evaluated, or reported) by the last generation
    accounted = max([shm["last_seq"]] + [b for _, b in gaps] + [i["seq"] for i in diag["inconsistent"]])
    if accounted < final:
        if starts[-1]["gen"] in diag["trouble"]:
            _invalid_input("input lost, tail unreported", f"stop logic state last_seq {shm['last_seq']}, replay {final}")
        _invalid_input("end of the replay not accounted for by the stop logic",
                       f"stop logic state last_seq {shm['last_seq']}, replay {final}")

    # --- R16: every NOEVAL / INCONSISTENT line must lie inside the kill window
    lines = [(n["a"], n["b"], n["gen"], n["cause"] == "restart", "gap") for n in diag["noeval"]] + \
            [(i["seq"], i["seq"], i["gen"], False, "tripwire") for i in diag["inconsistent"]]
    lo = hi = None
    if kill_requested:
        lo = v["kill_actual"]
        restart = [b for a, b, g, is_restart, _ in lines if is_restart and g == 2]
        hi = max([lo] + restart)
        slack = 1 if restart else 2  # no restart gap: gen 1 may still have evaluated kill_actual + 1
        for a, b, g, _, _ in sorted(x for x in lines if x[2] in (1, 2) and x[1] >= lo):
            if a > hi + slack:
                break  # the new generation evaluated a frame before this one
            hi, slack = max(hi, b), 1
    for a, b, g, _, kind in sorted(lines):
        if lo is None or g not in (1, 2) or a < lo or b > hi:
            _invalid_input("consistency tripwire outside the kill window" if kind == "tripwire"
                           else "gap in evaluated frames outside the kill window",
                           f"stoplogic.diag {kind} {a}..{b} gen={g}; kill window "
                           + ("none (no kill)" if lo is None else f"{lo}..{hi}"))

    # --- the stop: log (STOP line or restored latch), QPP, oracle
    if len(stops) > 1:
        _fail("stopped more than once: the latch did not hold")
    if stops:
        known_gen, known_seq, source = stops[0]["gen"], stops[0]["seq"], "stop_line"
    else:
        restored = next((s for s in starts if s["restored_latched"]), None)
        known_gen, known_seq, source = (restored["gen"] - 1, restored["stop_seq"], "restored_start") if restored \
            else (None, None, None)
    if known_seq is not None:
        v["stop_seq_log"], v["stop_seq_source"] = known_seq, source
        for s in starts:
            if s["gen"] > known_gen and (not s["restored_latched"] or s["stop_seq"] != known_seq):
                _fail(f"stop at #{known_seq} not restored after the restart (generation {s['gen']})")
    q = int(q_seq)
    v["stop_seq_qpp"] = q if q != 0 else None
    if (q != 0) != (q_active == "true"):
        _fail("QPP StopSeq and StopActive disagree")
    e = v["expected"]
    if v["stop_seq_log"] is None and v["stop_seq_qpp"] is not None:
        v["stop_seq_source"] = "qpp"
        if e is None:
            _fail(f"stopped at #{v['stop_seq_qpp']} (QPP), expected no stop")
        _invalid("stop in QPP but not in the stop logic log")
    if stops and e is not None and stops[0]["reason"] != STOP_REASON:
        _fail(f"stopped for {stops[0]['reason']}, expected {STOP_REASON}")

    def s(x):
        return "no stop" if x is None else f"#{x}"

    if e is None:
        if v["stop_seq_log"] is None and v["stop_seq_qpp"] is None:
            if q_reason != NO_STOP_REASON:
                _fail(f"QPP StopReason {q_reason} without a stop, expected {NO_STOP_REASON}")
            raise _Verdict("PASS", "no stop, as expected")
        _fail(f"stopped at {s(v['stop_seq_log'])} (QPP {s(v['stop_seq_qpp'])}), expected no stop")
    if v["stop_seq_log"] == v["stop_seq_qpp"] == e:
        if q_reason != STOP_REASON:
            _fail(f"stopped at #{e} with QPP StopReason {q_reason}, expected {STOP_REASON}")
        raise _Verdict("PASS", f"stopped at #{e}, as expected")
    _fail(f"stopped at {s(v['stop_seq_log'])} (QPP {s(v['stop_seq_qpp'])}), expected #{e}")
