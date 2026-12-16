"""
schema.py — the Room Spec file format: load, save, and structural checks (standard library only).

    {
      "meta":    {"schema": 1, "name": "...", "version": <edit count>, "source": "...", "history": [...]},
      "room":    {"x", "y", "wall_h", "doorway": {"y": [y0, y1], "height"}, "floor_spots": [[x, y], ...]},
      "objects": [<object>, ...]          # see registry.py
    }

Structural checks only (types, ids, numbers, sizes within the type's limits). Spatial rules
(collision, support, walkability...) live in the validators.
"""
import copy
import json
import numbers
import re

from . import registry

SCHEMA_VERSION = 1
OBJECT_KEYS = ("id", "type", "pos", "size")


def err(rule, obj, msg, **data):
    """The one shape every check reports: which rule, which object, what is wrong, and the numbers."""
    e = {"rule": rule, "object": obj, "msg": msg}
    e.update(data)
    return e


def clone(spec):
    return copy.deepcopy(spec)


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


_NUM_LIST = re.compile(r"\[\s*(-?[\d.e+-]+(?:,\s*-?[\d.e+-]+)*)\s*\]")


def dumps(spec):
    """Indented JSON, with short lists of numbers kept on one line (positions, sizes, colours)."""
    text = json.dumps(spec, indent=2, ensure_ascii=False)
    text = _NUM_LIST.sub(lambda m: "[" + ", ".join(v.strip() for v in m.group(1).split(",")) + "]", text)
    return text + "\n"


def save(spec, path):
    with open(path, "w", encoding="utf-8") as f:
        f.write(dumps(spec))


def _num(v):
    return isinstance(v, numbers.Real) and not isinstance(v, bool)


def _vec(v, n):
    return isinstance(v, (list, tuple)) and len(v) == n and all(_num(x) for x in v)


def check_object(o, ids=None):
    oid = o.get("id") if isinstance(o, dict) else None
    if not isinstance(o, dict):
        return [err("schema", None, "object is not a dict")]
    out = []
    for k in OBJECT_KEYS:
        if k not in o:
            out.append(err("schema", oid, f"missing '{k}'"))
    if out:
        return out
    if not isinstance(oid, str) or not oid or not oid.replace("_", "").isalnum():
        out.append(err("schema", oid, "id must be a non-empty name of letters, digits and _"))
    if ids is not None and oid in ids:
        out.append(err("schema", oid, "duplicate id"))
    if o["type"] not in registry.TYPES:
        out.append(err("schema", oid, f"unknown type '{o['type']}'", known=sorted(registry.TYPES)))
        return out
    t = registry.TYPES[o["type"]]
    if not _vec(o["pos"], 2):
        out.append(err("schema", oid, "pos must be [x, y]", value=o["pos"]))
    if not _num(o.get("z", 0)) or not _num(o.get("yaw", 0)):
        out.append(err("schema", oid, "z and yaw must be numbers"))
    if not _vec(o["size"], 3):
        out.append(err("schema", oid, "size must be [x, y, height]", value=o["size"]))
    else:
        for axis, v, lo, hi in zip("xyz", o["size"], t.size_min, t.size_max):
            if not lo <= v <= hi:
                out.append(err("size_range", oid, f"size {axis} = {v} is outside {lo}..{hi} for a {t.name}",
                               axis=axis, value=v, min=lo, max=hi))
    for slot, v in o.get("style", {}).items():
        if slot not in t.style:
            out.append(err("schema", oid, f"style slot '{slot}' not used by {t.name}", slots=sorted(t.style)))
        elif isinstance(v, str):
            if v not in registry.PALETTE:
                out.append(err("schema", oid, f"unknown material '{v}'", known=sorted(registry.PALETTE)))
        elif not (_vec(v, 3) and all(0 <= c <= 1 for c in v)):
            out.append(err("schema", oid, "style colour must be a palette name or [r, g, b] in 0..1", value=v))
    if not isinstance(o.get("capabilities", []), list):
        out.append(err("schema", oid, "capabilities must be a list"))
    if o["type"] == "item" and o.get("params", {}).get("shape", "cube") not in ("cube", "cylinder", "sphere", "cone"):
        out.append(err("schema", oid, "item shape must be cube / cylinder / sphere / cone"))
    return out


def check(spec):
    """Structural errors in a whole spec ([] = fine)."""
    out = []
    for k in ("meta", "room", "objects"):
        if k not in spec:
            out.append(err("schema", None, f"missing '{k}'"))
    if out:
        return out
    room = spec["room"]
    for k in ("x", "y", "wall_h"):
        if not _num(room.get(k)):
            out.append(err("schema", None, f"room.{k} must be a number"))
    d = room.get("doorway", {})
    if not (_vec(d.get("y"), 2) and _num(d.get("height"))):
        out.append(err("schema", None, "room.doorway needs y [y0, y1] and height"))
    ids = set()
    for o in spec["objects"]:
        out += check_object(o, ids)
        if isinstance(o, dict):
            ids.add(o.get("id"))
    return out
