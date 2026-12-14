"""samestop report <batch dir>: summary.json and summary.md of a batch folder (cases/<case>/evidence/<batch>/).

summary.json (schema samestop.summary/1) is closed: every key is required and no other is allowed, so nothing about
time can enter it. It lists every run of the batch, FAIL and INVALID included; a class's fraction is always PASS over
its runs. summary.md shows the same with every count linked to its class section or to the list of all runs, and
every run linked to its folder. The same folder always gives byte-identical files.

Refused, nothing written: no batch.json, or one that fails its schema (exit 2); a slot's run folder without
verdict.json (run samestop batch <id> --resume first), a folder under runs/ that no slot names, or a verdict whose
case, rec, rule, run_id, vm, kill_requested, speed, dev, git_commit, git_dirty (not for rt batches), catalog_sha256,
mapping_sha256 or session_sha256 differs from batch.json and its slot (exit 1).
"""
import json
import os
import sys
from collections import Counter
from pathlib import Path

from . import batch as batchmod
from .casefile import CaseError, load_case

SUMMARY_SCHEMA = "samestop.summary/1"
TOP_KEYS = ("schema", "case", "case_id", "case_title", "batch", "purpose", "synthetic", "git_commit", "git_dirty", "tool",
            "catalog_sha256", "mapping_sha256", "mapping_digest", "sessions", "vms", "complete", "totals", "headline",
            "classes")
CLASS_KEYS = ("id", "label", "short", "rec", "rule", "kill_at", "expected_stop", "claim", "planned", "counts", "stops",
              "killed", "runs")
RUN_KEYS = ("n", "run_id", "vm", "result", "stop", "killed", "reason", "path")
TOTAL_KEYS = ("planned", "runs", "pending", "PASS", "FAIL", "INVALID", "killed")
RESULTS = ("PASS", "FAIL", "INVALID")
SYNTHETIC_LINE = ("**SYNTHETIC RECORDING – not customer data.** Modelled on publicly reported failure mechanisms. "
                  "Electrical figures are an illustrative model.")
INTERNAL_LINE = "Internal batch – not published evidence."
EVERY_RUN_LINE = ("Every run of the batch is listed below, FAIL and INVALID included; none is left out. INVALID = the run "
                  "does not count; its verdict.json says why.")
KILL_SEGMENT = "samestop-stoplogic killed mid-replay in {k}/{r} runs"
# the Stop sample cell of an INVALID run in summary.md: the run does not count, whatever its verdict recorded
NOT_COUNTED = "– (INVALID, does not count)"
# verdict keys that must equal what batch.json and the slot say (git_dirty not for rt batches)
VERDICT_CHECKS = ("case", "rec", "rule", "run_id", "vm", "kill_requested", "speed", "dev", "git_commit", "git_dirty",
                  "catalog_sha256", "mapping_sha256", "session_sha256")


class ReportError(Exception):
    """samestop report refuses; code 2: batch.json missing or invalid, code 1: the run folders do not match it"""

    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


def claim(expected_stop, kill_at):
    """what a class's runs must show: no stop, STOP at #E, or (killed after the stop) still stopped at #E"""
    if expected_stop is None:
        return "no stop"
    if kill_at > expected_stop:
        return f"still stopped at #{expected_stop}"
    return f"STOP at #{expected_stop}"


def _same(a, b):
    return a == b and isinstance(a, bool) == isinstance(b, bool)


def _paren(counts):
    parts = [f"{counts[r]} {r}" for r in ("FAIL", "INVALID") if counts[r]]
    return f" ({', '.join(parts)})" if parts else ""


def class_segment(c):
    return f"{c['short']}: {c['claim']} in {c['counts']['PASS']}/{len(c['runs'])}{_paren(c['counts'])}"


def headline(classes, totals):
    h = " · ".join([class_segment(c) for c in classes] + [KILL_SEGMENT.format(k=totals["killed"], r=totals["runs"])])
    if totals["pending"]:
        h += f" · batch incomplete: {totals['runs']} of {totals['planned']} planned runs"
    return h


def stops_of(runs):
    """the stop samples of the PASS and FAIL runs: count descending, then stop ascending, no stop last"""
    n = Counter(r["stop"] for r in runs if r["result"] in ("PASS", "FAIL"))
    order = sorted(n, key=lambda s: (-n[s], s is None, s or 0))
    return [{"stop": s, "count": n[s]} for s in order]


def _verdicts(batch_dir, obj):
    """the run folders against batch.json -> {run_id: verdict}; ReportError(code 1) at the first mismatch"""
    runs = Path(batch_dir) / "runs"
    named = {s["run_id"]: s for s in obj["slots"] if s["run_id"]}
    if runs.is_dir():
        for p in sorted(runs.iterdir()):
            if p.name not in named:
                raise ReportError(f"runs/{p.name}/: no slot of batch.json names this folder")
    classes = {c["id"]: c for c in obj["classes"]}
    out = {}
    for s in obj["slots"]:
        rid = s["run_id"]
        if not rid or not (runs / rid).exists():
            continue
        path = runs / rid / "verdict.json"
        if not path.is_file():
            raise ReportError(f"runs/{rid}/ has no verdict.json: run samestop batch {obj['batch']} --resume first")
        try:
            v = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise ReportError(f"runs/{rid}/verdict.json unreadable: {e}") from None
        c = classes[s["class"]]
        want = {"case": obj["case"], "rec": c["rec"], "rule": c["rule"], "run_id": rid, "vm": s["vm"],
                "kill_requested": c["kill_at"], "speed": 1.0, "dev": False, "git_commit": obj["git_commit"],
                "git_dirty": obj["git_dirty"], "catalog_sha256": obj["catalog_sha256"],
                "mapping_sha256": obj["mapping_sha256"], "session_sha256": obj["sessions"][c["rec"]]["sha256"]}
        for k in VERDICT_CHECKS:
            if k == "git_dirty" and batchmod.batch_kind(obj["batch"]) == "rt":
                continue
            if not isinstance(v, dict) or not _same(v.get(k), want[k]):
                got = v.get(k) if isinstance(v, dict) else None
                raise ReportError(f"runs/{rid}/verdict.json: {k} {got!r} differs from batch.json ({want[k]!r})")
        if v.get("result") not in RESULTS or not isinstance(v.get("reason"), str):
            raise ReportError(f"runs/{rid}/verdict.json: no result and reason")
        out[rid] = v
    return out


def build_summary(batch_dir):
    """batch.json and the run folders of a batch -> the summary object (contract 4). The path is resolved first, so
    `samestop report .` works from inside the batch folder."""
    batch_dir = Path(batch_dir).resolve()
    if len(batch_dir.parents) < 3:
        raise ReportError(f"{batch_dir} is not a batch folder (cases/<case>/evidence/<batch>)", code=2)
    try:
        obj = batchmod.load_batch(batch_dir)
    except batchmod.BatchRefusal as e:
        raise ReportError(str(e), code=2) from None
    case_dir = batch_dir.parents[1]
    if obj["case"] != case_dir.name:
        raise ReportError(f"batch.json names case {obj['case']}, the folder is in {case_dir.name}", code=2)
    try:
        case = load_case(case_dir)
    except CaseError as e:
        raise ReportError(str(e), code=2) from None
    verdicts = _verdicts(batch_dir, obj)
    classes = []
    for c in obj["classes"]:
        runs = []
        for s in obj["slots"]:
            if s["class"] != c["id"] or s["run_id"] not in verdicts:
                continue
            v = verdicts[s["run_id"]]
            stop = v.get("stop_seq_log") if v.get("stop_seq_log") is not None else v.get("stop_seq_qpp")
            runs.append({"n": s["n"], "run_id": s["run_id"], "vm": s["vm"], "result": v["result"], "stop": stop,
                         "killed": v.get("kill_actual") is not None, "reason": v["reason"],
                         "path": f"runs/{s['run_id']}/"})
        counts = {r: sum(1 for x in runs if x["result"] == r) for r in RESULTS}
        classes.append({"id": c["id"], "label": c["label"], "short": c["short"], "rec": c["rec"], "rule": c["rule"],
                        "kill_at": c["kill_at"], "expected_stop": c["expect_stop"],
                        "claim": claim(c["expect_stop"], c["kill_at"]), "planned": obj["count"], "counts": counts,
                        "stops": stops_of(runs), "killed": sum(1 for x in runs if x["killed"]), "runs": runs})
    n_runs = sum(len(c["runs"]) for c in classes)
    totals = {"planned": len(obj["slots"]), "runs": n_runs, "pending": len(obj["slots"]) - n_runs,
              **{r: sum(c["counts"][r] for c in classes) for r in RESULTS},
              "killed": sum(c["killed"] for c in classes)}
    synthetic = case.get("synthetic") is True and all(s["synthetic"] is True for s in obj["sessions"].values())
    return {"schema": SUMMARY_SCHEMA, "case": obj["case"], "case_id": case["id"], "case_title": case["title"],
            "batch": obj["batch"], "purpose": obj["purpose"], "synthetic": synthetic, "git_commit": obj["git_commit"],
            "git_dirty": obj["git_dirty"], "tool": obj["tool"], "catalog_sha256": obj["catalog_sha256"],
            "mapping_sha256": obj["mapping_sha256"], "mapping_digest": obj["mapping_digest"],
            "sessions": json.loads(json.dumps(obj["sessions"])),
            "vms": sorted({r["vm"] for c in classes for r in c["runs"]}), "complete": totals["pending"] == 0,
            "totals": totals, "headline": headline(classes, totals), "classes": classes}


def _cell(text):
    return str(text).replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _stop_text(stop):
    return "no stop" if stop is None else f"#{stop}"


def _linked_headline(s):
    segs = []
    for c in s["classes"]:
        a = f"#class-{c['id']}"
        parts = [f"[{c['counts'][r]} {r}]({a})" for r in ("FAIL", "INVALID") if c["counts"][r]]
        paren = f" ({', '.join(parts)})" if parts else ""
        segs.append(f"{c['short']}: {c['claim']} in [{c['counts']['PASS']}/{len(c['runs'])}]({a}){paren}")
    t = s["totals"]
    segs.append(f"samestop-stoplogic killed mid-replay in [{t['killed']}/{t['runs']}](#all-runs) runs")
    h = " · ".join(segs)
    if t["pending"]:
        h += f" · batch incomplete: [{t['runs']} of {t['planned']}](#all-runs) planned runs"
    return f"**{h}**"


def render_md(summary, batch_dir=None):
    """summary.md (contract 5). With batch_dir, a run's stop sample links to its stoplogic.log only where the folder
    has one (else to the folder); without, always to stoplogic.log. An INVALID run's stop sample cell reads
    NOT_COUNTED (never "no stop" or a sample)."""
    s = summary
    L = [f"# SameStop evidence: batch {s['batch']}, case {s['case_id']}", "", SYNTHETIC_LINE]
    if s["purpose"] == "internal":
        L += ["", INTERNAL_LINE]
    L += ["", f"Case {s['case_id']}: {s['case_title']}", "", _linked_headline(s), "", EVERY_RUN_LINE, "",
          "| Class | Recording | Rule | Kill at sample | Expected | Runs | PASS | FAIL | INVALID "
          "| Stop samples (PASS and FAIL runs) |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for c in s["classes"]:
        a = f"#class-{c['id']}"
        stops = ", ".join(f"{_stop_text(x['stop'])} × {x['count']}" for x in c["stops"])
        L.append(f"| [{_cell(c['short'])}]({a}) | {c['rec']} | {c['rule']} | {c['kill_at']} "
                 f"| {_stop_text(c['expected_stop'])} | [{len(c['runs'])} of {c['planned']}]({a}) "
                 + " ".join(f"| [{c['counts'][r]}]({a})" for r in RESULTS)
                 + (f" | [{stops}]({a}) |" if stops else " | – |"))
    t = s["totals"]
    L.append(f"| **All** | | | | | [{t['runs']} of {t['planned']}](#all-runs) "
             + " ".join(f"| [{t[r]}](#all-runs)" for r in RESULTS) + " | |")
    if t["pending"]:
        L += ["", f"Pending: {t['pending']} planned runs not run."]
    commit = f"`{s['git_commit']}`" + (" (uncommitted changes)" if s["git_dirty"] else "")
    L += ["", "Plan and provenance: [batch.json](batch.json) · machine-readable: [summary.json](summary.json)", "",
          "| Provenance | |", "|---|---|", f"| Commit | {commit} |",
          f"| Mapping approval digest | `{s['mapping_digest']}` |"]
    for rec, x in s["sessions"].items():
        L.append(f"| Session {rec} | `{x['recording_id']}` · sha256 `{x['sha256']}` |")
    L += [f"| Catalog sha256 | `{s['catalog_sha256']}` |", f"| VMs | {', '.join(s['vms']) or '–'} |",
          f"| Tool | {s['tool']} |", "", "## All runs"]
    for c in s["classes"]:
        L += ["", f"### Class {c['id']}", "", f"{c['label']}. Expected: {c['claim']}.", "",
              "| # | Run | VM | Result | Stop sample | Reason |", "|---|---|---|---|---|---|"]
        for r in c["runs"]:
            p = r["path"]
            log = p + "stoplogic.log"
            if batch_dir is not None and not (Path(batch_dir) / p / "stoplogic.log").is_file():
                log = p
            stop = NOT_COUNTED if r["result"] == "INVALID" else _stop_text(r["stop"])
            L.append(f"| [{r['n']}]({p}) | [{r['run_id']}]({p}) | {r['vm']} | [{r['result']}]({p}verdict.json) "
                     f"| [{stop}]({log}) | {_cell(r['reason'])} |")
    return "\n".join(L) + "\n"


def _is_int(x):
    return isinstance(x, int) and not isinstance(x, bool)


def _hex(x, n):
    return isinstance(x, str) and len(x) == n and all(ch in "0123456789abcdef" for ch in x)


def _run_problems(s, c, r, seen):
    p = []
    if not isinstance(r, dict) or list(r) != list(RUN_KEYS):
        return [f"class {c.get('id')}: a run's keys must be exactly {', '.join(RUN_KEYS)}"]
    if not _is_int(r["n"]) or r["n"] < 1 or r["n"] in seen:
        p.append(f"class {c['id']}: run n {r['n']!r} is not a new slot number")
    seen.add(r["n"])
    if not isinstance(r["vm"], str) or not batchmod.VM_RE.fullmatch(r["vm"]):
        p.append(f"class {c['id']}: run vm {r['vm']!r}")
    elif _is_int(r["n"]) and r["run_id"] != batchmod.slot_run_id(s["batch"], r["n"], c["id"], r["vm"]):
        p.append(f"class {c['id']}: run_id {r['run_id']!r} is not <batch>-<nnn>-<class>-<vm>")
    if r["result"] not in RESULTS:
        p.append(f"class {c['id']}: result {r['result']!r}")
    if not (r["stop"] is None or _is_int(r["stop"])) or not isinstance(r["killed"], bool) \
            or not isinstance(r["reason"], str):
        p.append(f"class {c['id']}: run {r['run_id']}: stop, killed or reason of the wrong type")
    if r["path"] != f"runs/{r['run_id']}/":
        p.append(f"class {c['id']}: run path {r['path']!r} is not runs/<run_id>/")
    return p


def _class_problems(s, c, seen):
    if not isinstance(c, dict) or list(c) != list(CLASS_KEYS):
        return [f"a class's keys must be exactly {', '.join(CLASS_KEYS)}"]
    p = []
    if not all(isinstance(c[k], str) and c[k] for k in ("id", "label", "short", "rec", "rule")) \
            or not _is_int(c["kill_at"]) or not (c["expected_stop"] is None or _is_int(c["expected_stop"])) \
            or not _is_int(c["planned"]) or not _is_int(c["killed"]) or not isinstance(c["runs"], list) \
            or not isinstance(c["stops"], list) or not isinstance(c["counts"], dict):
        return [f"class {c.get('id')}: a value of the wrong type"]
    if c["claim"] != claim(c["expected_stop"], c["kill_at"]):
        p.append(f"class {c['id']}: claim is not {claim(c['expected_stop'], c['kill_at'])!r}")
    for r in c["runs"]:
        p += _run_problems(s, c, r, seen)
    if p:
        return p
    ns = [r["n"] for r in c["runs"]]
    if ns != sorted(ns):
        p.append(f"class {c['id']}: runs are not sorted by n")
    if list(c["counts"]) != list(RESULTS) or any(c["counts"][r] != sum(1 for x in c["runs"] if x["result"] == r)
                                                 for r in RESULTS):
        p.append(f"class {c['id']}: counts do not match its runs")
    if c["stops"] != stops_of(c["runs"]):
        p.append(f"class {c['id']}: stops do not match its PASS and FAIL runs (or their order)")
    if c["killed"] != sum(1 for x in c["runs"] if x["killed"]):
        p.append(f"class {c['id']}: killed does not match its runs")
    if len(c["runs"]) > c["planned"]:
        p.append(f"class {c['id']}: more runs than planned")
    return p


def validate_summary(obj):
    """summary.json's closed schema and every rule of contract 4 (headline recomputed) -> problems (empty: valid)"""
    if not isinstance(obj, dict) or list(obj) != list(TOP_KEYS):
        return [f"keys must be exactly {', '.join(TOP_KEYS)} in this order"]
    s, p = obj, []
    if s["schema"] != SUMMARY_SCHEMA:
        p.append(f"schema must be {SUMMARY_SCHEMA}")
    for k in ("case", "case_id", "case_title", "tool"):
        if not isinstance(s[k], str) or not s[k]:
            p.append(f"{k} must be a non-empty string")
    try:
        kind = batchmod.batch_kind(s["batch"])
    except batchmod.BatchRefusal as e:
        return p + [str(e)]
    if s["purpose"] != ("evidence" if kind == "b" else "internal"):
        p.append("purpose does not match the batch id")
    for k in ("synthetic", "git_dirty", "complete"):
        if not isinstance(s[k], bool):
            p.append(f"{k} must be true or false")
    if not _hex(s["git_commit"], 40):
        p.append("git_commit must be 40 lowercase hex digits")
    for k in ("catalog_sha256", "mapping_sha256", "mapping_digest"):
        if not _hex(s[k], 64):
            p.append(f"{k} must be 64 lowercase hex digits")
    if not isinstance(s["sessions"], dict) or not s["sessions"] or any(
            not isinstance(x, dict) or list(x) != ["sha256", "recording_id", "synthetic"] or not _hex(x["sha256"], 64)
            or not isinstance(x["recording_id"], str) or not isinstance(x["synthetic"], bool)
            for x in s["sessions"].values()):
        p.append("sessions must map each recording to {sha256, recording_id, synthetic}")
    if not isinstance(s["classes"], list) or not s["classes"]:
        return p + ["classes must be a non-empty list"]
    seen = set()
    for c in s["classes"]:
        p += _class_problems(s, c, seen)
    t = s["totals"]
    if not isinstance(t, dict) or list(t) != list(TOTAL_KEYS) or not all(_is_int(t[k]) for k in TOTAL_KEYS):
        return p + [f"totals keys must be exactly {', '.join(TOTAL_KEYS)}, integers"]
    if p:
        return p
    C = s["classes"]
    runs = [r for c in C for r in c["runs"]]
    want = {"planned": sum(c["planned"] for c in C), "runs": len(runs), "pending": sum(c["planned"] for c in C) - len(runs),
            **{r: sum(c["counts"][r] for c in C) for r in RESULTS}, "killed": sum(c["killed"] for c in C)}
    if t != want:
        p.append(f"totals do not add up: {want}")
    if s["complete"] != (t["pending"] == 0):
        p.append("complete must say whether no run is pending")
    if s["vms"] != sorted({r["vm"] for r in runs}):
        p.append("vms must be the sorted, unique VMs of the runs")
    if s["headline"] != headline(C, t):
        p.append("headline does not match the classes and totals")
    return p


def _write_text(path, text):
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def write_report(batch_dir):
    """summary.json, then summary.md, into the batch folder, each written whole (temp file and os.replace), and only
    once the summary is built and valid -> the summary"""
    batch_dir = Path(batch_dir).resolve()
    s = build_summary(batch_dir)
    problems = validate_summary(s)
    if problems:
        raise ReportError("summary does not follow its schema: " + "; ".join(problems))
    md = render_md(s, batch_dir)
    batchmod.write_json(batch_dir / "summary.json", s)
    _write_text(batch_dir / "summary.md", md)
    return s


def cmd_report(a):
    try:
        s = write_report(a.batch_dir)
    except ReportError as e:
        print(f"samestop report: {e}", file=sys.stderr)
        raise SystemExit(e.code)
    except Exception as e:   # never exit 1 (that code means the run folders do not match batch.json)
        print(f"samestop report: {type(e).__name__}: {e}", file=sys.stderr)
        raise SystemExit(2)
    print(s["headline"])
    print(f"written {Path(a.batch_dir)}/summary.json, summary.md")
    raise SystemExit(0)
