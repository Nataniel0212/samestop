"""MCAP -> QPP playback JSONL through an approved mapping.

Frame layout (all lines of frame k carry ts = k * frame_ms):
    Replay.SeqBegin = k, changed signals in catalog order, Replay.Seq = k   (Seq is always last)
Frame 0 is the prelude: every replay-owned signal at its catalog default (or the recorded value of the first
frame), Replay.FrameCount, then Replay.Seq = 0. Rules never evaluate Seq 0.
"""
import json
import math
import os
import sys

import yaml

from . import TOOL
from .catalog import coerce, load_catalog
from .mapping import REJECT_FAIL_FRACTION, covered, digest, structural_checks
from .mcapio import apply_entry, inventory, open_reader
from .util import refuse, sha256_file

MAX_LINE_BYTES = 4000  # keep lines short: upper limit in bytes, newline included
SEQ_BEGIN, SEQ, FRAME_COUNT = "Robot.Replay.SeqBegin", "Robot.Replay.Seq", "Robot.Replay.FrameCount"


def rounded(leaf, v, nd):
    return round(v, nd) if leaf["datatype"] in ("float", "double") else v


def cmd_convert(a):
    m = yaml.safe_load(open(a.mapping, encoding="utf-8"))
    leaves = load_catalog(a.catalog)
    inv = inventory(a.mcap)
    problems = []
    ap_ = m.get("approval")
    if not ap_:
        refuse(["mapping has no approval block (run samestop approve)"])
    if digest(m) != ap_.get("digest"):
        problems.append("mapping was edited after approval (digest mismatch): re-approve")
    if sha256_file(a.catalog) != ap_["catalog_sha256"]:
        problems.append("catalog changed since approval: re-approve")
    problems += [f"entry {e['id']} ({e['source']} -> {e['target']}) is not approved" for e in m["entries"] if e.get("approved") is not True]
    problems += [f"ignore rule {g['source']} is not approved" for g in m["ignore"] if g.get("approved") is not True]
    for tp, t in inv["topics"].items():
        appr = m["schemas"].get(tp)
        if appr is None:
            problems.append(f"topic {tp} ({t['schema']}) was not in the approved recording schemas")
        elif appr["sha256"] != t["schema_sha256"]:
            problems.append(f"topic {tp}: message definition {t['schema']} differs from the approved one "
                            f"({t['schema_sha256'][:12]} != {appr['sha256'][:12]}): re-run draft/lint/approve")
    problems += [f"{w}: {msg}" for lvl, w, msg in structural_checks(m, inv, leaves) if lvl == "ERROR"]
    if problems:
        refuse(problems)

    frame_ms = int(m["frame_ms"])
    frame_ns = frame_ms * 1_000_000
    synthetic = inv["metadata"].get("samestop.provenance", {}).get("synthetic") == "true"
    rec_id = f"{inv['file']}#{inv['sha256'][:8]}"
    order = [p for p in leaves if leaves[p]["owner"] == "replay"]
    rank = {p: i for i, p in enumerate(order)}
    special = {SEQ_BEGIN, SEQ, FRAME_COUNT}
    by_topic = {}
    for e in m["entries"]:
        by_topic.setdefault(e["source"].split(".", 1)[0], []).append(e)

    # ---- pass 1: recording -> {frame k: {target: value}}
    frames = {}
    rej, merges, nmsg = {}, {}, {}
    t_start = None
    f, r = open_reader(a.mcap)
    for schema, ch, msg, ros in r.iter_decoded_messages(log_time_order=True):
        if t_start is None:
            t_start = msg.log_time - (msg.log_time % frame_ns)
        k = (msg.log_time - t_start) // frame_ns
        pending = frames.setdefault(k, {})
        nmsg[ch.topic] = nmsg.get(ch.topic, 0) + 1
        for e in by_topic.get(ch.topic, []):
            leaf = leaves[e["target"]]
            try:
                v = apply_entry(e, ros)
                ok, v, why = coerce(leaf, v)
            except Exception as ex:  # noqa: BLE001
                ok, why = False, f"error {type(ex).__name__}"
            if ok:
                v = rounded(leaf, v, int(e.get("round", 4)))
                ok, v, why = coerce(leaf, v)
            if not ok:
                d = rej.setdefault(e["target"], {"rejected": 0, "reasons": {}, "examples": []})
                d["rejected"] += 1
                d["reasons"][why] = d["reasons"].get(why, 0) + 1
                if len(d["examples"]) < 3:
                    d["examples"].append({"frame": int(k), "t_s": round(k * frame_ms / 1000, 3), "source": e["source"],
                                          "value": None if isinstance(v, float) and not math.isfinite(v) else v,
                                          "raw_repr": repr(v)})
                continue
            if e["target"] in pending:
                merges[e["target"]] = merges.get(e["target"], 0) + 1
            pending[e["target"]] = v
    f.close()
    ks = sorted(frames)
    if not ks:
        refuse(["recording has no messages"], 5)
    if ks[0] != 0:
        refuse([f"first recorded frame is {ks[0]}, expected 0"], 5)

    # ---- pass 2: lines
    lines, counts, suppressed, last = [], {}, {}, {}

    def emit(path, value, ts):
        leaf = leaves[path]
        ok, v, why = coerce(leaf, value)
        if not ok:
            refuse([f"internal: {path}={value!r} failed final check ({why})"], 5)
        line = json.dumps({"path": path, "value": v, "ts": int(ts)}, allow_nan=False)
        nbytes = len(line.encode("utf-8")) + 1  # newline included
        if nbytes > MAX_LINE_BYTES:
            refuse([f"line for {path} is {nbytes} bytes > {MAX_LINE_BYTES}"], 5)
        if lines and int(ts) < lines[-1][1]:
            refuse([f"ts went backwards at {path}"], 5)
        lines.append((line, int(ts)))
        counts[path] = counts.get(path, 0) + 1
        last[path] = v

    # frame 0 = prelude: catalog defaults (replay identity), overlaid with what the recording says at frame 0
    emit(SEQ_BEGIN, 0, 0)
    first = frames[0]
    for p in order:
        if p in special:
            continue
        v = leaves[p].get("default")
        if p.endswith("Replay.RecordingId"):
            v = rec_id
        elif p.endswith("Replay.Synthetic"):
            v = synthetic
        elif p.endswith("Replay.FramePeriodMs"):
            v = frame_ms
        v = first.get(p, v)
        if v is not None:
            emit(p, v, 0)
    emit(FRAME_COUNT, len(ks) - 1, 0)
    emit(SEQ, 0, 0)
    prelude_lines = len(lines)

    for k in ks[1:]:
        ts = k * frame_ms
        emit(SEQ_BEGIN, k, ts)
        for p in sorted(frames[k], key=rank.get):
            v = frames[k][p]
            if p in last and last[p] == v:
                suppressed[p] = suppressed.get(p, 0) + 1
                continue
            emit(p, v, ts)
        emit(SEQ, k, ts)

    with open(a.out, "w", encoding="utf-8", newline="\n") as fo:
        for line, _ in lines:
            fo.write(line + "\n")

    # ---- report
    samples = {}
    for e in m["entries"]:
        samples[e["target"]] = nmsg.get(e["source"].split(".", 1)[0], 0)
    fail = []
    for p, d in rej.items():
        d["of_samples"] = samples.get(p, 0)
        d["fraction"] = round(d["rejected"] / max(1, samples.get(p, 1)), 5)
        if d["fraction"] > REJECT_FAIL_FRACTION:
            fail.append(f"{p}: {d['rejected']}/{samples.get(p)} samples rejected {d['reasons']}")
    coverage = {}
    for tp, t in inv["topics"].items():
        c = coverage.setdefault(tp, {"messages": t["count"], "mapped": [], "ignored": []})
        for p in t["fields"]:
            kind, obj = covered(f"{tp}.{p}", m)
            if kind == "entry":
                c["mapped"].append(f"{p} -> {obj['target']}")
            else:
                c["ignored"].append(p)
    rep = {
        "tool": TOOL, "recording": inv["file"], "recording_sha256": inv["sha256"], "synthetic": synthetic,
        "recording_metadata": inv["metadata"], "mapping": os.path.basename(a.mapping), "mapping_digest": ap_["digest"],
        "approved_by": ap_["by"], "catalog_sha256": ap_["catalog_sha256"], "frame_ms": frame_ms,
        "output": os.path.basename(a.out), "output_sha256": sha256_file(a.out),
        "lines": len(lines), "prelude_lines": prelude_lines,
        "frames": counts.get(SEQ, 0), "duration_s": round(lines[-1][1] / 1000, 3),
        "max_line_bytes": max(len(line.encode("utf-8")) + 1 for line, _ in lines),
        "lines_per_path": counts,
        "coverage": coverage,
        "rejected_values": rej,
        "merged_within_frame_last_wins": merges,
        "unchanged_values_not_reemitted": suppressed,
        "verdict": "FAIL: rejection rate over 1 %" if fail else "OK",
        "fail_reasons": fail,
    }
    rp = a.report or (os.path.splitext(a.out)[0] + ".report.json")
    json.dump(rep, open(rp, "w", encoding="utf-8"), indent=1)
    print(f"convert {inv['file']} -> {a.out}: {len(lines)} lines ({prelude_lines} prelude), {rep['frames']} frames of {frame_ms} ms, "
          f"{rep['duration_s']} s, max line {rep['max_line_bytes']} B, synthetic={synthetic}")
    print(f"  rejected values: { {p: (d['rejected'], d['reasons']) for p, d in rej.items()} }")
    print(f"  merged within a frame (last wins): {merges}")
    print(f"  report -> {rp}; verdict {rep['verdict']}")
    if fail:
        sys.exit(4)
