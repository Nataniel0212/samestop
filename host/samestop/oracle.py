"""Oracle: the expected stop sample for stop rule v1 (first low sample) and v2 (low for 2 s of recorded time).

Rules decide only on Replay.Seq and recorded time Seq * FramePeriodMs. Seq 0 (prelude) is never evaluated.
A rule evaluates the latest Robot.Battery.Voltage seen so far at every Replay.Seq line, as the target does.
"""
import json
import os

SEQ, VOLT, PERIOD = "Robot.Replay.Seq", "Robot.Battery.Voltage", "Robot.Replay.FramePeriodMs"
MARGIN_FRAMES = 1  # sensitive range = every low frame +- this many frames


def _merge(frames, margin):
    out = []
    for s in sorted(frames):
        a, b = s - margin, s + margin
        if out and a <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def expected(jsonl_path, threshold=42.0, period_ms=20, hold_ms=2000):
    """-> {"v1": int|None, "v2": int|None, "sensitive_ranges": [[a, b], ...], "decision_frames": {"v1": .., "v2": ..}}"""
    vals = {}
    v1 = v2 = None
    below_since = None
    low_frames = []
    for line in open(jsonl_path, encoding="utf-8"):
        ev = json.loads(line)
        p, v = ev["path"], ev["value"]
        vals[p] = v
        if p == PERIOD:
            period_ms = v
        if p != SEQ or v == 0:
            continue
        seq = v
        volt = vals.get(VOLT)
        if volt is None:
            continue
        if volt < threshold:
            low_frames.append(seq)
            if v1 is None:
                v1 = seq  # v1: latch on the first low sample
            if below_since is None:
                below_since = seq
            if v2 is None and (seq - below_since) * period_ms >= hold_ms:
                v2 = seq  # v2: low for hold_ms of recorded time
        else:
            below_since = None  # only an evaluated sample >= threshold resets the window
    return {"v1": v1, "v2": v2, "sensitive_ranges": _merge(low_frames, MARGIN_FRAMES),
            "decision_frames": {"v1": v1, "v2": v2}}


def cmd_oracle(a):
    r = expected(a.jsonl, a.threshold, 20, a.hold_ms)
    t = lambda s: "-" if s is None else f"{s} (t={s * 20 / 1000:.2f} s)"  # noqa: E731
    print(f"oracle {os.path.basename(a.jsonl)}: threshold {a.threshold} V, hold {a.hold_ms} ms")
    print(f"  v1 (first low sample) stops at : {t(r['v1'])}")
    print(f"  v2 (held {a.hold_ms} ms) stops at   : {t(r['v2'])}")
    print(f"  sensitive ranges               : {r['sensitive_ranges']}")
    if a.out:
        json.dump(r, open(a.out, "w", encoding="utf-8", newline="\n"), indent=1)
        print(f"  written -> {a.out}")
