#!/usr/bin/env python3
"""Writes summary_fixture.json and summary_long_claims.json next to this file: batch summaries (schema
samestop.summary/1) for the live page tests (python3 host/tests/fixtures/gen_summary_fixture.py).

Both batches are made up and never ran: the four classes of case SS-0001-ramp-sag's case.yaml, 20 planned
runs each on t1 and t2.
- summary_fixture.json, batch b1: every run is PASS except slot 27 (INVALID), slot 48 (FAIL, stop #2104)
  and slot 80, which is pending.
- summary_long_claims.json, internal batch det-9: in every class 10 runs FAIL and 10 are INVALID, so each
  class shows the longest text its claim can have with 20 runs (" in 0/20 (10 FAIL, 10 INVALID)"), and the
  cells show the longest cell texts ("no stop", "INVALID"); for the scoreboard layout checks.
Claims, counts, stops, totals and the headline are computed from the runs, so they always agree with each
other. Standard library only.
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "summary_fixture.json"
OUT_LONG = HERE / "summary_long_claims.json"

SCHEMA = "samestop.summary/1"
BATCH = "b1"
COUNT = 20
VMS = ["t1", "t2"]
CLASSES = [  # as listed in cases/SS-0001-ramp-sag/case.yaml (expect_stop -> expected_stop)
    {"id": "rs-v1-k1500", "rec": "ramp_sag", "rule": "v1", "kill_at": 1500, "expected_stop": 2010,
     "short": "ramp_sag v1 (as shipped)",
     "label": "v1 as shipped – ramp_sag – stop logic killed at input sample 1500"},
    {"id": "rs-v1-k2500", "rec": "ramp_sag", "rule": "v1", "kill_at": 2500, "expected_stop": 2010,
     "short": "ramp_sag v1, killed after the stop",
     "label": "v1 as shipped – ramp_sag – stop logic killed at input sample 2500, after the stop"},
    {"id": "rs-v2-k1500", "rec": "ramp_sag", "rule": "v2", "kill_at": 1500, "expected_stop": None,
     "short": "ramp_sag v2 (fix)",
     "label": "v2 fix – ramp_sag – stop logic killed at input sample 1500"},
    {"id": "sl-v2-k1500", "rec": "sustained_low", "rule": "v2", "kill_at": 1500, "expected_stop": 2103,
     "short": "sustained_low v2 (truly low battery)",
     "label": "v2 fix – sustained_low, a truly low battery – stop logic killed at input sample 1500"},
]
PASS_REASON = {2010: "stopped at #2010, as expected", None: "no stop, as expected", 2103: "stopped at #2103, as expected"}
# what a new INVALID verdict of the stop logic's input checks publishes (host/samestop/verdict.py INPUT_CHECK_REASON)
INVALID_REASON = "a validity check of the stop logic's input failed (details kept in the internal archive)"
NOT_PASS = {  # slot -> (result, stop, reason)
    27: ("INVALID", None, INVALID_REASON),
    48: ("FAIL", 2104, "stopped at #2104 (QPP #2104), expected #2103"),
}
PENDING = {80}


def claim(cls):
    e = cls["expected_stop"]
    if e is None:
        return "no stop"
    if cls["kill_at"] > e:
        return f"still stopped at #{e}"
    return f"STOP at #{e}"


def segment(c):
    """The class's headline segment: <short>: <claim> in <PASS>/<runs> (<F> FAIL, <I> INVALID)."""
    counts = c["counts"]
    text = f"{c['short']}: {c['claim']} in {counts['PASS']}/{len(c['runs'])}"
    extra = [f"{counts[k]} {k}" for k in ("FAIL", "INVALID") if counts[k]]
    return text + (f" ({', '.join(extra)})" if extra else "")


def stops(runs):
    """Stop samples of the PASS and FAIL runs: count descending, then stop ascending, null last."""
    tally = {}
    for r in runs:
        if r["result"] in ("PASS", "FAIL"):
            tally[r["stop"]] = tally.get(r["stop"], 0) + 1
    order = sorted(tally.items(), key=lambda kv: (-kv[1], kv[0] is None, kv[0] or 0))
    return [{"stop": s, "count": n} for s, n in order]


def b1_outcome(n, r, cls):
    """summary_fixture.json: (result, stop, reason) of slot n, None while it is pending."""
    if n in PENDING:
        return None
    return NOT_PASS.get(n, ("PASS", cls["expected_stop"], PASS_REASON[cls["expected_stop"]]))


def long_outcome(n, r, cls):
    """summary_long_claims.json: even rounds FAIL (no stop where one is expected, #2011 where none is), odd INVALID."""
    if r % 2:
        return ("INVALID", None, INVALID_REASON)
    e = cls["expected_stop"]
    if e is None:
        return ("FAIL", 2011, "stopped at #2011 (QPP #2011), expected no stop")
    return ("FAIL", None, f"stopped at no stop (QPP no stop), expected #{e}")


def build(batch=BATCH, purpose="evidence", outcome=b1_outcome):
    classes = []
    for c, cls in enumerate(CLASSES):
        runs = []
        for r in range(COUNT):
            n = r * len(CLASSES) + c + 1
            got = outcome(n, r, cls)
            if got is None:
                continue
            vm = VMS[(r + c) % len(VMS)]
            run_id = f"{batch}-{n:03d}-{cls['id']}-{vm}"
            result, stop, reason = got
            runs.append({"n": n, "run_id": run_id, "vm": vm, "result": result, "stop": stop, "killed": True,
                         "reason": reason, "path": f"runs/{run_id}/"})
        counts = {k: sum(1 for x in runs if x["result"] == k) for k in ("PASS", "FAIL", "INVALID")}
        classes.append({"id": cls["id"], "label": cls["label"], "short": cls["short"], "rec": cls["rec"],
                        "rule": cls["rule"], "kill_at": cls["kill_at"], "expected_stop": cls["expected_stop"],
                        "claim": claim(cls), "planned": COUNT, "counts": counts, "stops": stops(runs),
                        "killed": sum(1 for x in runs if x["killed"]), "runs": runs})
    planned = COUNT * len(CLASSES)
    nruns = sum(len(c["runs"]) for c in classes)
    totals = {"planned": planned, "runs": nruns, "pending": planned - nruns}
    for k in ("PASS", "FAIL", "INVALID"):
        totals[k] = sum(c["counts"][k] for c in classes)
    totals["killed"] = sum(c["killed"] for c in classes)
    headline = " · ".join(segment(c) for c in classes)
    headline += f" · samestop-stoplogic killed mid-replay in {totals['killed']}/{nruns} runs"
    if totals["pending"] > 0:
        headline += f" · batch incomplete: {nruns} of {planned} planned runs"
    return {
        "schema": SCHEMA,
        "case": "SS-0001-ramp-sag",
        "case_id": "SS-0001",
        "case_title": "Pallet robot stopped mid-aisle at 19% battery",
        "batch": batch,
        "purpose": purpose,
        "synthetic": True,
        "git_commit": "0123456789abcdef0123456789abcdef01234567",
        "git_dirty": False,
        "tool": "samestop 0.1",
        "catalog_sha256": "1" * 64,
        "mapping_sha256": "2" * 64,
        "mapping_digest": "3" * 64,
        "sessions": {
            "ramp_sag": {"sha256": "4" * 64, "recording_id": "ramp_sag.mcap#7da3153d", "synthetic": True},
            "sustained_low": {"sha256": "5" * 64, "recording_id": "sustained_low.mcap#2ca21fad", "synthetic": True},
        },
        "vms": sorted({r["vm"] for c in classes for r in c["runs"]}),
        "complete": totals["pending"] == 0,
        "totals": totals,
        "headline": headline,
        "classes": classes,
    }


def render(obj):
    return json.dumps(obj, indent=1, ensure_ascii=False) + "\n"


def build_long():
    return build("det-9", "internal", long_outcome)


if __name__ == "__main__":
    for out, obj in ((OUT, build()), (OUT_LONG, build_long())):
        out.write_text(render(obj), encoding="utf-8", newline="\n")
        print(f"written {out}")
