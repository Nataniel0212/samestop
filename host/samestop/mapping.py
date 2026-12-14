"""AI-assisted mapping: request, draft, deterministic lint, human approval."""
import json
import math
import os
import sys

import yaml

from . import claude_cli
from .catalog import FLOAT_T, INT_RANGES, coerce, load_catalog
from .mcapio import apply_entry, inventory, open_reader
from .util import canonical, now, sha256_file, sha256_text

ROS_INT = {"byte", "char", "int8", "uint8", "int16", "uint16", "int32", "uint32", "int64", "uint64"}
ROS_FLOAT = {"float32", "float64"}
TRANSFORM_FNS = {"none", "quat_to_yaw"}
REJECT_FAIL_FRACTION = 0.01  # more than 1 % rejected samples for one signal = mapping is probably wrong
CACHED_DRAFT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache", "draft.example.json")

SYSTEM = """You map fields of a ROS 2 robot recording onto a fixed signal catalog for the QNX POSIX Publish \
Subscribe service (QPP). The mapping is a DRAFT: a safety engineer reviews every line, and the converter refuses \
anything that is not approved, so be explicit about doubt instead of guessing.

Rules:
- Map a recording field only to a catalog path from the list given. Never invent catalog paths. Only signals \
listed are writable by the replay.
- Every leaf field of every topic must appear exactly once: either as the source of a mapping entry or in \
`ignore` with a reason. A whole sub-message may be covered by one ignore line (e.g. "/odom.header").
- Transforms are limited to: value * scale + offset, optionally after fn="quat_to_yaw" (source is then the \
quaternion sub-message, e.g. "/odom.pose.pose.orientation"). Use fn="none" otherwise.
- Get units and sign conventions right. Read the ROS message comments (e.g. sensor_msgs/BatteryState: current \
is negative when discharging, percentage is 0..1) and the catalog description/unit/min/max, and use the observed \
min/max from the recording to check your transform lands inside the catalog range.
- confidence is your probability (0..1) that the entry is right as written. reason: one or two sentences citing \
the evidence (comment text, unit, observed range).
- List catalog signals you could not fill in `unmapped_targets` with a reason."""

OUTPUT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["entries", "ignore", "unmapped_targets"],
    "properties": {
        "entries": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["source", "target", "scale", "offset", "fn", "confidence", "reason"],
            "properties": {"source": {"type": "string"}, "target": {"type": "string"},
                           "scale": {"type": "number"}, "offset": {"type": "number"},
                           "fn": {"type": "string", "enum": sorted(TRANSFORM_FNS)},
                           "confidence": {"type": "number"}, "reason": {"type": "string"}}}},
        "ignore": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["source", "reason"],
            "properties": {"source": {"type": "string"}, "reason": {"type": "string"}}}},
        "unmapped_targets": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["target", "reason"],
            "properties": {"target": {"type": "string"}, "reason": {"type": "string"}}}},
    }}
MODEL = "claude-opus-5-5"


def build_request(inv, leaves):
    cat = [{"path": p, "datatype": leaf["datatype"], **{k: leaf[k] for k in ("unit", "min", "max", "allowed") if k in leaf},
            "description": leaf["description"]}
           for p, leaf in leaves.items() if leaf["owner"] == "replay" and not p.split(".")[1] == "Replay"]
    topics = []
    for tp, t in inv["topics"].items():
        topics.append({"topic": tp, "type": t["schema"], "rate_hz": t["rate_hz"], "schema_text": t["schema_text"],
                       "leaf_fields": [{"source": f"{tp}.{p}", "ros_type": fd["ros_type"], "observed": fd["stats"]}
                                       for p, fd in t["fields"].items()]})
    user = ("Draft the mapping for this recording.\n\n<catalog_signals>\n" + json.dumps(cat, indent=1) +
            "\n</catalog_signals>\n\n<recording_topics>\n" + json.dumps(topics, indent=1) + "\n</recording_topics>")
    return {"model": MODEL, "max_tokens": 16000, "system": SYSTEM,
            "messages": [{"role": "user", "content": user}],
            "output_config": {"effort": "high", "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
            "betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}


def cmd_prompt(a):
    req = build_request(inventory(a.mcap), load_catalog(a.catalog))
    json.dump(req, open(a.out, "w", encoding="utf-8"), indent=1)
    n = len(req["system"]) + len(req["messages"][0]["content"])
    print(f"request written to {a.out}: model {req['model']}, {n} chars of prompt (~{n // 4} tokens est.), "
          f"structured output schema with {len(OUTPUT_SCHEMA['properties'])} top-level keys. No network used.")


# the keys every item of a draft list must have, with their types (OUTPUT_SCHEMA); a draft read from the CLI's result
# text is not held to the schema, so a missing or mistyped key is refused here instead of failing later
DRAFT_ITEM_KEYS = {"entries": {"source": str, "target": str, "scale": (int, float), "offset": (int, float),
                               "fn": str, "confidence": (int, float), "reason": str},
                   "ignore": {"source": str, "reason": str},
                   "unmapped_targets": {"target": str, "reason": str}}


def validate_draft(d):
    if not isinstance(d, dict):
        return ["the draft is not an object"]
    errs = []
    for k, keys in DRAFT_ITEM_KEYS.items():
        items = d.get(k)
        if not isinstance(items, list):
            errs.append(f"missing list {k}")
            continue
        for i, e in enumerate(items, 1):
            if not isinstance(e, dict):
                errs.append(f"{k}[{i}] is not an object")
                continue
            bad = [x for x, t in keys.items() if not isinstance(e.get(x), t) or isinstance(e.get(x), bool)]
            if bad:
                errs.append(f"{k}[{i}] ({e.get('source', e.get('target'))}): missing or mistyped {', '.join(bad)}")
    for e in d.get("entries") if isinstance(d.get("entries"), list) else []:
        if not isinstance(e, dict):
            continue
        if e.get("fn") not in TRANSFORM_FNS:
            errs.append(f"bad fn in {e.get('source')}")
        c = e.get("confidence")
        if not isinstance(c, (int, float)) or not 0 <= c <= 1:
            errs.append(f"bad confidence in {e.get('source')}")
    return errs


def call_llm(req, base_url):
    import anthropic  # only imported when a call is requested
    kw = {"max_retries": 0} if base_url else {}
    if base_url:
        kw.update(base_url=base_url, api_key="stub-not-a-real-key")
    client = anthropic.Anthropic(**kw)
    try:
        resp = client.beta.messages.create(**req)
    except anthropic.AuthenticationError:
        raise SystemExit("LLM: no valid credentials (ant auth login, or set ANTHROPIC_API_KEY); use --provider cached")
    except anthropic.APIConnectionError as ex:
        raise SystemExit(f"LLM: cannot reach API ({ex}); use --provider cached")
    if resp.stop_reason == "refusal":
        raise SystemExit("LLM refused; use --provider cached")
    if resp.stop_reason == "max_tokens":
        raise SystemExit("LLM output truncated (max_tokens)")
    text = next(b.text for b in resp.content if b.type == "text")
    return json.loads(text), {"kind": "llm", "model": resp.model, "response_id": resp.id, "at": now(),
                              "endpoint": "stub " + base_url if base_url else "anthropic"}


def draft_to_mapping(d, prov, inv, catalog_path, frame_ms=20):
    entries = []
    for i, e in enumerate(d["entries"], 1):
        entries.append({"id": f"e{i:02d}", "source": e["source"], "target": e["target"],
                        "transform": {"fn": e["fn"], "scale": e["scale"], "offset": e["offset"]},
                        "round": 4, "confidence": e["confidence"], "reason": e["reason"], "approved": False})
    ign = [{"source": g["source"], "reason": g["reason"], "approved": False} for g in d["ignore"]]
    return {"samestop_mapping": 1, "drafted_by": prov, "frame_ms": frame_ms,
            "drafted_from": {"recording": inv["file"], "recording_sha256": inv["sha256"],
                             "catalog_sha256": sha256_file(catalog_path)},
            "schemas": {tp: {"type": t["schema"], "sha256": t["schema_sha256"]} for tp, t in inv["topics"].items()},
            "entries": entries, "ignore": ign, "unmapped_targets": d.get("unmapped_targets", []), "approval": None}


def cmd_draft(a):
    if getattr(a, "envelope", None) and a.provider != "claude-code-cli":
        raise SystemExit("--envelope only applies to --provider claude-code-cli")
    inv = inventory(a.mcap)
    req = build_request(inv, load_catalog(a.catalog))
    if a.provider == "claude-code-cli":
        d, prov = claude_cli.draft(req, a.out, a.yes_call_api, a.envelope, a.cli_version)
    elif a.provider == "cached":
        d = json.load(open(a.cached, encoding="utf-8"))
        prov = d.pop("_provenance", {"kind": "cached"})
        if isinstance(prov, str):
            prov = {"kind": prov}
    else:
        if not a.yes_call_api:
            json.dump(req, open(a.out + ".request.json", "w"), indent=1)
            raise SystemExit(f"not calling the API without --yes-call-api (request saved to {a.out}.request.json)")
        d, prov = call_llm(req, a.base_url)
    errs = validate_draft(d)
    if errs:
        raise SystemExit("draft rejected: " + "; ".join(errs))
    m = draft_to_mapping(d, prov, inv, a.catalog)
    yaml.safe_dump(m, open(a.out, "w", encoding="utf-8"), sort_keys=False, width=140, allow_unicode=True)
    print(f"draft: {len(m['entries'])} entries, {len(m['ignore'])} ignore rules, drafted_by={prov.get('kind')} "
          f"{prov.get('model', '')} -> {a.out} (all approved: false)")


# ------------------------------------------------------------------ checks shared by lint / approve / convert
def covered(source, m):
    for e in m["entries"]:
        s = e["source"]
        if source == s or source.startswith(s + "."):
            return "entry", e
    for g in m["ignore"]:
        s = g["source"]
        if source == s or source.startswith(s + "."):
            return "ignore", g
    return None, None


def compat(ros_type, fn, dt):
    base = ros_type.split("[")[0]
    if "[" in ros_type:
        return False
    if fn == "quat_to_yaw":
        return dt in FLOAT_T
    if dt in FLOAT_T:
        return base in ROS_FLOAT or base in ROS_INT
    if dt in INT_RANGES:
        return base in ROS_INT
    if dt == "boolean":
        return base == "bool"
    if dt == "string":
        return base == "string"
    return False


def structural_checks(m, inv, leaves):
    """-> list of (level, where, message)"""
    out = []
    seen_t = {}
    for e in m["entries"]:
        tp, _, field = e["source"].partition(".")
        t = inv["topics"].get(tp)
        leaf = leaves.get(e["target"])
        fn = (e.get("transform") or {}).get("fn", "none")
        if fn not in TRANSFORM_FNS:
            out.append(("ERROR", e["id"], f"transform fn '{fn}' not allowed"))
        if leaf is None:
            out.append(("ERROR", e["id"], f"target {e['target']} not in catalog"))
            continue
        if leaf["owner"] != "replay":
            out.append(("ERROR", e["id"], f"target {e['target']} is owned by '{leaf['owner']}', replay may not write it"))
        if e["target"] in seen_t:
            out.append(("ERROR", e["id"], f"target {e['target']} also written by {seen_t[e['target']]}"))
        seen_t[e["target"]] = e["id"]
        if t is None:
            out.append(("ERROR", e["id"], f"topic {tp} not in recording"))
            continue
        if fn == "quat_to_yaw":
            kids = {p for p in t["fields"] if p.startswith(field + ".")}
            if {field + "." + c for c in "xyzw"} - kids:
                out.append(("ERROR", e["id"], f"{e['source']} is not a quaternion sub-message"))
            continue
        fd = t["fields"].get(field)
        if fd is None:
            out.append(("ERROR", e["id"], f"source field {e['source']} not in schema {t['schema']}"))
        elif not compat(fd["ros_type"], fn, leaf["datatype"]):
            out.append(("ERROR", e["id"], f"type {fd['ros_type']} -> {leaf['datatype']} not compatible"))
        if e.get("confidence", 1) < 0.7:
            out.append(("WARN", e["id"], f"low confidence {e['confidence']}: review carefully"))
    for tp, t in inv["topics"].items():
        for p in t["fields"]:
            kind, _ = covered(f"{tp}.{p}", m)
            if kind is None:
                out.append(("ERROR", f"{tp}.{p}", f"UNMAPPED field ({t['fields'][p]['ros_type']}): map it or ignore it with a reason"))
    return out


def scan_values(m, mcap_path, leaves):
    """apply every entry to every message: per-entry reject counts and transformed ranges"""
    by_topic = {}
    for e in m["entries"]:
        by_topic.setdefault(e["source"].split(".", 1)[0], []).append(e)
    res = {e["id"]: {"n": 0, "rej": 0, "reasons": {}, "min": None, "max": None} for e in m["entries"]}
    f, r = open_reader(mcap_path)
    for schema, ch, msg, ros in r.iter_decoded_messages(log_time_order=True):
        for e in by_topic.get(ch.topic, []):
            leaf = leaves.get(e["target"])
            if leaf is None:
                continue
            s = res[e["id"]]
            s["n"] += 1
            try:
                v = apply_entry(e, ros)
            except Exception as ex:  # noqa: BLE001
                s["rej"] += 1
                s["reasons"][f"error {type(ex).__name__}"] = s["reasons"].get(f"error {type(ex).__name__}", 0) + 1
                continue
            ok, v2, why = coerce(leaf, v)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
                s["min"] = v if s["min"] is None else min(s["min"], v)
                s["max"] = v if s["max"] is None else max(s["max"], v)
            if not ok:
                s["rej"] += 1
                s["reasons"][why] = s["reasons"].get(why, 0) + 1
    f.close()
    return res


def fmt(v):
    return "-" if v is None else f"{v:.4g}"


def value_checks(m, scan, leaves):
    out = []
    for e in m["entries"]:
        s = scan.get(e["id"])
        leaf = leaves.get(e["target"])
        if not s or not leaf or s["n"] == 0:
            continue
        if s["rej"]:
            frac = s["rej"] / s["n"]
            lvl = "ERROR" if frac > REJECT_FAIL_FRACTION else "WARN"
            out.append((lvl, e["id"], f"{s['rej']}/{s['n']} samples ({100 * frac:.2f} %) would be rejected: {s['reasons']}; "
                        f"transformed range [{fmt(s['min'])}, {fmt(s['max'])}] vs catalog [{leaf.get('min')}, {leaf.get('max')}]"))
        if leaf.get("unit") == "percent" and s["max"] is not None and abs(s["max"]) <= 1.0 and abs(s["min"]) <= 1.0:
            out.append(("WARN", e["id"], "all values within [-1, 1] for a percent signal: 0..1 fraction not scaled by 100?"))
    return out


def digest(m):
    core = {k: m[k] for k in ("frame_ms", "schemas", "entries", "ignore")}
    core["catalog_sha256"] = m["approval"]["catalog_sha256"]
    return sha256_text(canonical(core))


def print_findings(fs):
    for lvl, where, msg in sorted(fs, key=lambda x: (x[0] != "ERROR", x[1])):
        print(f"  {lvl:5s} {where:28s} {msg}")
    ne = sum(1 for f in fs if f[0] == "ERROR")
    nw = sum(1 for f in fs if f[0] == "WARN")
    print(f"  -> {ne} errors, {nw} warnings")
    return ne


def cmd_lint(a):
    m = yaml.safe_load(open(a.mapping, encoding="utf-8"))
    inv, leaves = inventory(a.mcap), load_catalog(a.catalog)
    print(f"lint {a.mapping}  (drafted_by: {m.get('drafted_by', {}).get('kind')})")
    for e in m["entries"]:
        t = e["transform"]
        tr = (f"{t['fn']} " if t["fn"] != "none" else "") + f"*{t['scale']:g}" + (f"+{t['offset']:g}" if t["offset"] else "")
        print(f"  {e['id']} {e['source']:42s} -> {e['target']:32s} {tr:18s} conf {e['confidence']:.2f}"
              f"  {'APPROVED' if e.get('approved') else 'unapproved'}")
    fs = structural_checks(m, inv, leaves) + value_checks(m, scan_values(m, a.mcap, leaves), leaves)
    ne = print_findings(fs)
    if ne:
        sys.exit(1)


def cmd_approve(a):
    m = yaml.safe_load(open(a.mapping, encoding="utf-8"))
    inv, leaves = inventory(a.mcap), load_catalog(a.catalog)
    fs = structural_checks(m, inv, leaves) + value_checks(m, scan_values(m, a.mcap, leaves), leaves)
    if any(f[0] == "ERROR" for f in fs):
        print_findings(fs)
        raise SystemExit("REFUSED: fix the errors above before approving")
    only = set(a.only.split(",")) if a.only else None
    t = now()
    for e in m["entries"]:
        if only is None or e["id"] in only:
            e.update(approved=True, approved_by=a.by, approved_at=t)
    for g in m["ignore"]:
        if only is None:
            g.update(approved=True, approved_by=a.by, approved_at=t)
    m["schemas"] = {tp: {"type": tt["schema"], "sha256": tt["schema_sha256"]} for tp, tt in inv["topics"].items()}
    m["approval"] = {"by": a.by, "at": t, "catalog_sha256": sha256_file(a.catalog), "warnings_acknowledged":
                     [f"{w[1]}: {w[2]}" for w in fs if w[0] == "WARN"]}
    m["approval"]["digest"] = digest(m)
    yaml.safe_dump(m, open(a.out, "w", encoding="utf-8"), sort_keys=False, width=140, allow_unicode=True)
    n = sum(1 for e in m["entries"] if e.get("approved"))
    print(f"approved {n}/{len(m['entries'])} entries + {len(m['ignore'])} ignore rules by {a.by}; digest {m['approval']['digest'][:16]} -> {a.out}")
