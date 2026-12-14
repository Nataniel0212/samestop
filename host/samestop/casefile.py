"""case.yaml of a case folder: its top-level scalars and its classes, the evidence matrix that samestop batch runs
count times and samestop test once.

A class is one expectation: a recording (rec), a stop rule (v1 or v2), the input sample at which samestop-stoplogic
is killed (kill_at) and the stop sample the run must show (expect_stop; null = no stop). Its id is
<rec code>-<rule>-k<kill_at>, e.g. rs-v1-k1500. class_problems checks every expect_stop against the oracle on the
class's session and against sessions/expected.json, and refuses a kill_at inside a sensitive range or on a decision
frame of its recording.

The scalars id, title, synthetic, frame_period_ms, battery_threshold_v and v2_hold_ms stay at column 0 as plain
scalars: the live bridge reads them with RE_SCALAR, so load_case checks that the regex reads what YAML reads.
"""
import json
import re
from pathlib import Path

import yaml

from .oracle import expected as oracle_expected
from .runner import REC_CODES

CLASS_KEYS = ("id", "rec", "rule", "kill_at", "expect_stop", "short", "label")
RE_SCALAR = re.compile(r"^(id|title|synthetic|frame_period_ms|battery_threshold_v|v2_hold_ms):[ \t]*(.*?)[ \t]*$", re.M)
SCALARS = ("id", "title", "synthetic", "frame_period_ms", "battery_threshold_v", "v2_hold_ms")
RULES = ("v1", "v2")


class CaseError(ValueError):
    """case.yaml is not what samestop batch, samestop test and samestop report need"""


def _unquote(s):
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        return s[1:-1]
    return s


def _is_int(x):
    return isinstance(x, int) and not isinstance(x, bool)


def _one_line(x):
    return isinstance(x, str) and x.strip() != "" and "\n" not in x and "\r" not in x


def _null(x):
    return "null" if x is None else str(x)


def _scalar_problems(c, text):
    problems = []
    found = {}
    for k, v in RE_SCALAR.findall(text):
        found.setdefault(k, []).append(v)
    for k in SCALARS:
        vals = found.get(k, [])
        if len(vals) != 1:
            problems.append(f"{k} must be on one line at column 0 as a plain scalar (found {len(vals)} such lines)")
            continue
        if k not in c:
            problems.append(f"{k} is missing")
            continue
        want = str(c[k]).lower() if isinstance(c[k], bool) else str(c[k])
        if _unquote(vals[0]) != want:
            problems.append(f"{k}: the line reads {vals[0]!r} but YAML reads {c[k]!r}")
    if "synthetic" in c and not isinstance(c["synthetic"], bool):
        problems.append("synthetic must be true or false")
    for k in ("id", "title"):
        if k in c and not _one_line(c[k]):
            problems.append(f"{k} must be one non-empty line")
    return problems


def _class_shape_problems(case_dir, c):
    problems = []
    sessions = c.get("sessions")
    if not isinstance(sessions, dict) or not sessions:
        problems.append("sessions must map each recording to its session file")
        sessions = {}
    classes = c.get("classes")
    if not isinstance(classes, list) or not classes:
        return problems + ["classes must be a non-empty list"]
    seen = set()
    for i, k in enumerate(classes, 1):
        if not isinstance(k, dict):
            problems.append(f"class #{i} is not a mapping")
            continue
        name = k.get("id") if isinstance(k.get("id"), str) else f"#{i}"
        where = f"class {name}"
        if list(k) != list(CLASS_KEYS):
            missing = [x for x in CLASS_KEYS if x not in k]
            extra = [str(x) for x in k if x not in CLASS_KEYS]
            problems.append(f"{where}: keys must be exactly {', '.join(CLASS_KEYS)} in this order"
                            + (f"; missing {', '.join(missing)}" if missing else "")
                            + (f"; extra {', '.join(extra)}" if extra else ""))
        rec, rule, kill_at = k.get("rec"), k.get("rule"), k.get("kill_at")
        if "rec" in k:
            if not isinstance(rec, str) or rec not in sessions or rec not in REC_CODES:
                problems.append(f"{where}: rec {rec!r} has no session in case.yaml sessions")
            elif not (Path(case_dir) / "sessions" / f"{rec}.jsonl").is_file():
                problems.append(f"{where}: rec {rec!r}: sessions/{rec}.jsonl is missing")
        if "rule" in k and rule not in RULES:
            problems.append(f"{where}: rule must be v1 or v2, not {rule!r}")
        if "kill_at" in k and not (_is_int(kill_at) and kill_at >= 1):
            problems.append(f"{where}: kill_at must be an integer >= 1 (every class kills), not {kill_at!r}")
        if "expect_stop" in k and not (k["expect_stop"] is None or _is_int(k["expect_stop"])):
            problems.append(f"{where}: expect_stop must be an integer or null, not {k['expect_stop']!r}")
        for f in ("short", "label"):
            if f in k and not _one_line(k[f]):
                problems.append(f"{where}: {f} must be one non-empty line")
        if isinstance(rec, str) and rec in REC_CODES and rule in RULES and _is_int(kill_at):
            want = f"{REC_CODES[rec]}-{rule}-k{kill_at}"
            if k.get("id") != want:
                problems.append(f"{where}: id must be {want} (<rec code>-<rule>-k<kill_at>)")
        if isinstance(k.get("id"), str):
            if k["id"] in seen:
                problems.append(f"{where} appears twice")
            seen.add(k["id"])
    return problems


def load_case(case_dir):
    """case_dir/case.yaml -> its YAML mapping, with every scalar and class checked; CaseError lists every problem"""
    path = Path(case_dir) / "case.yaml"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise CaseError(f"case.yaml: cannot read {path}: {e}") from None
    try:
        c = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise CaseError(f"case.yaml: not YAML: {e}") from None
    if not isinstance(c, dict):
        raise CaseError("case.yaml: not a mapping")
    problems = _scalar_problems(c, text) + _class_shape_problems(case_dir, c)
    if problems:
        raise CaseError("case.yaml: " + "; ".join(problems))
    return c


def select_classes(case, spec="all"):
    """"all", or ids separated by commas -> those classes of the loaded case, in case.yaml order"""
    classes = case["classes"]
    if spec == "all":
        return list(classes)
    names = [x.strip() for x in str(spec).split(",")]
    ids = [k["id"] for k in classes]
    for x in names:
        if x not in ids:
            raise CaseError(f"unknown class {x!r} (case.yaml has {', '.join(ids)})")
        if names.count(x) > 1:
            raise CaseError(f"class {x} named twice")
    return [k for k in classes if k["id"] in names]


def class_problems(case_dir, classes):
    """every class's expect_stop against the oracle on its session (first) and against sessions/expected.json; its
    kill_at against the sensitive ranges and the decision frames of its recording -> problems (empty: none)"""
    case_dir = Path(case_dir)
    problems, oracle = [], {}
    try:
        stored = json.loads((case_dir / "sessions" / "expected.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return [f"sessions/expected.json unreadable: {e}"]
    for k in classes:
        rec, rule, kill_at, want = k["rec"], k["rule"], k["kill_at"], k["expect_stop"]
        where = f"class {k['id']}"
        if rec not in oracle:
            oracle[rec] = oracle_expected(str(case_dir / "sessions" / f"{rec}.jsonl"))
        exp = oracle[rec]
        mine = (stored.get(rec) or {}) if isinstance(stored, dict) else {}
        if want != exp[rule]:
            problems.append(f"{where}: expect_stop {_null(want)} differs from the oracle ({_null(exp[rule])})")
        elif rule not in mine:
            problems.append(f"{where}: expected.json has no {rec} {rule}")
        elif want != mine[rule]:
            problems.append(f"{where}: expect_stop {_null(want)} differs from expected.json ({_null(mine[rule])})")
        for a, b in exp["sensitive_ranges"]:
            if a <= kill_at <= b:
                problems.append(f"{where}: kill_at {kill_at} lies in a sensitive range [{a}, {b}]")
        if kill_at in [f for f in exp["decision_frames"].values() if f is not None]:
            problems.append(f"{where}: kill_at {kill_at} is a decision frame")
    return problems
