"""Signal catalog: generate the VSS 3.0 JSON for QPP from the spec, load it, and coerce values against it."""
import json
import math

import yaml

from .util import refuse, sha256_file

INT_RANGES = {"int8": (-2**7, 2**7 - 1), "int16": (-2**15, 2**15 - 1), "int32": (-2**31, 2**31 - 1),
              "int64": (-2**63, 2**63 - 1), "uint8": (0, 2**8 - 1), "uint16": (0, 2**16 - 1),
              "uint32": (0, 2**32 - 1), "uint64": (0, 2**64 - 1)}
FLOAT_T = {"float", "double"}
QPP_TYPES = set(INT_RANGES) | FLOAT_T | {"boolean", "string"}


def cmd_catalog(spec_path, out_path):
    spec = yaml.safe_load(open(spec_path, encoding="utf-8"))
    root = spec["root"]
    tree = {"type": "branch", "description": spec["description"], "children": {}}
    for path, s in spec["signals"].items():
        parts = path.split(".")
        if not all(p and "?" not in p for p in parts):
            refuse([f"{path}: empty segment or '?' in signal path"])
        if s["datatype"] not in QPP_TYPES:
            refuse([f"{path}: unsupported datatype {s['datatype']}"])
        if s["type"] not in ("sensor", "actuator", "attribute"):
            refuse([f"{path}: unknown signal type {s['type']}"])
        if "owner" not in s:
            refuse([f"{path}: missing owner"])
        node = tree
        for p in parts[:-1]:
            node = node["children"].setdefault(p, {"type": "branch", "description": p, "children": {}})
        leaf = {"type": s["type"], "datatype": s["datatype"], "description": s["description"]}
        for k in ("unit", "min", "max", "allowed", "default"):
            if k in s:
                leaf[k] = s[k]
        leaf["owner"] = s["owner"]  # extra key: QPP copies it into .Name.metadata
        if "default" in s:
            ok, v, why = coerce(leaf, s["default"])
            if not ok or v != s["default"]:
                refuse([f"{path}: default {s['default']!r} invalid ({why or 'changed by coercion'})"])
        node["children"][parts[-1]] = leaf
    cat = {root: tree}
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(cat, f, indent=2)
        f.write("\n")
    leaves = load_catalog(out_path)
    own = {}
    for p, leaf in leaves.items():
        own[leaf["owner"]] = own.get(leaf["owner"], 0) + 1
    print(f"catalog {out_path}: {len(leaves)} leaves, owners {own}, sha256 {sha256_file(out_path)[:16]}")


def load_catalog(path):
    cat = json.load(open(path, encoding="utf-8"))
    leaves = {}

    def walk(node, prefix):
        if node.get("type") == "branch":
            for k, ch in node["children"].items():
                walk(ch, prefix + "." + k)
        else:
            leaves[prefix] = node

    (root, tree), = cat.items()
    walk(tree, root)
    return leaves


def coerce(leaf, v):
    """-> (ok, value, reason). Enforces what QPP itself does not: types, min/max, allowed, finiteness."""
    dt = leaf["datatype"]
    if dt in FLOAT_T:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return False, v, "not a number"
        v = float(v)
        if not math.isfinite(v):
            return False, v, "non-finite (NaN/Inf)"
    elif dt in INT_RANGES:
        if isinstance(v, bool):
            v = int(v)
        if isinstance(v, float):
            if not math.isfinite(v) or abs(v - round(v)) > 1e-9:
                return False, v, "not an integer"
            v = int(round(v))
        if not isinstance(v, int):
            return False, v, "not an integer"
        lo, hi = INT_RANGES[dt]
        if not lo <= v <= hi:
            return False, v, f"outside {dt}"
    elif dt == "boolean":
        if isinstance(v, bool):
            pass
        elif isinstance(v, int) and v in (0, 1):
            v = bool(v)
        else:
            return False, v, "not a boolean"
    elif dt == "string":
        if not isinstance(v, str):
            return False, v, "not a string"
        if "\x00" in v:
            return False, v, "NUL in string"
    else:
        return False, v, f"unsupported datatype {dt}"
    if "min" in leaf and v < leaf["min"]:
        return False, v, f"below min {leaf['min']}"
    if "max" in leaf and v > leaf["max"]:
        return False, v, f"above max {leaf['max']}"
    if "allowed" in leaf and v not in leaf["allowed"]:
        return False, v, "not in allowed list"
    return True, v, ""
