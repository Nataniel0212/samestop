"""Reading ROS 2 MCAP recordings: field inventory, path access, transforms."""
import json
import math
import os

from mcap.reader import make_reader
from mcap_ros2.decoder import DecoderFactory
from mcap_ros2._dynamic import _for_each_msgdef  # private helper of mcap-ros2-support 0.7.0: parses ROS .msg text

from .util import sha256_file, sha256_text


def get_path(obj, dotted):
    for part in dotted.split("."):
        obj = getattr(obj, part)
    return obj


def quat_to_yaw(q):
    return math.atan2(2.0 * (q.w * q.z + q.x * q.y), 1.0 - 2.0 * (q.y * q.y + q.z * q.z))


def apply_entry(e, ros_msg):
    field = e["source"].split(".", 1)[1]
    raw = get_path(ros_msg, field)
    t = e.get("transform") or {}
    fn = t.get("fn", "none")
    if fn == "quat_to_yaw":
        raw = quat_to_yaw(raw)
    elif fn != "none":
        raise ValueError(f"unknown transform fn {fn}")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        raw = raw * float(t.get("scale", 1.0)) + float(t.get("offset", 0.0))
    return raw


def schema_leaves(schema_name, schema_text):
    specs = {}
    _for_each_msgdef(schema_name, schema_text, lambda full, short, md: specs.__setitem__(short, md))
    top = schema_name.split("/")[0] + "/" + schema_name.split("/")[-1]
    out = []

    def walk(spec, prefix):
        for f in spec.fields:
            t = f.type
            p = prefix + f.name
            if t.is_primitive_type():
                out.append((p, str(t), t.is_array))
            else:
                key = f"{t.pkg_name}/{t.type}"
                if t.is_array:
                    out.append((p, key + "[]", True))
                else:
                    walk(specs[key], p + ".")

    walk(specs[top], "")
    return out


def open_reader(path):
    f = open(path, "rb")
    return f, make_reader(f, decoder_factories=[DecoderFactory()])


def inventory(path):
    f, r = open_reader(path)
    meta = {m.name: dict(m.metadata) for m in r.iter_metadata()}
    f.close()
    f, r = open_reader(path)
    topics = {}
    for schema, ch, msg, ros in r.iter_decoded_messages(log_time_order=True):
        t = topics.get(ch.topic)
        if t is None:
            text = schema.data.decode("utf-8")
            t = topics[ch.topic] = {"schema": schema.name, "schema_sha256": sha256_text(schema.name + "\n" + text),
                                    "schema_text": text, "count": 0, "t_first": msg.log_time,
                                    "fields": {p: {"ros_type": ty, "array": arr, "stats": {}}
                                               for p, ty, arr in schema_leaves(schema.name, text)}}
        t["count"] += 1
        t["t_last"] = msg.log_time
        for p, fd in t["fields"].items():
            v = get_path(ros, p)
            s = fd["stats"]
            if fd["array"]:
                n = len(v)
                s["len_min"] = min(s.get("len_min", n), n)
                s["len_max"] = max(s.get("len_max", n), n)
            elif isinstance(v, str):
                d = s.setdefault("distinct", [])
                if v not in d and len(d) < 12:
                    d.append(v)
            elif isinstance(v, bool):
                s["true"] = s.get("true", 0) + int(v)
                s["false"] = s.get("false", 0) + int(not v)
            else:
                if isinstance(v, float) and not math.isfinite(v):
                    s["nonfinite"] = s.get("nonfinite", 0) + 1
                else:
                    s["min"] = v if "min" not in s else min(s["min"], v)
                    s["max"] = v if "max" not in s else max(s["max"], v)
                    s.setdefault("first", v)
    f.close()
    for t in topics.values():
        dur = (t["t_last"] - t["t_first"]) / 1e9
        t["rate_hz"] = round((t["count"] - 1) / dur, 2) if dur > 0 else None
        for fd in t["fields"].values():
            for k in ("min", "max", "first"):
                if isinstance(fd["stats"].get(k), float):
                    fd["stats"][k] = round(fd["stats"][k], 6)
    return {"file": os.path.basename(path), "sha256": sha256_file(path), "metadata": meta, "topics": topics}


def cmd_inspect(a):
    inv = inventory(a.mcap)
    json.dump(inv, open(a.out, "w", encoding="utf-8"), indent=1)
    print(f"{inv['file']}: {sum(t['count'] for t in inv['topics'].values())} msgs, metadata={inv['metadata']}")
    for tp, t in inv["topics"].items():
        print(f"  {tp:16s} {t['schema']:32s} {t['count']:6d} msgs {t['rate_hz']:>6} Hz  {len(t['fields'])} leaf fields"
              f"  schema sha {t['schema_sha256'][:12]}")
