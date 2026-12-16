"""
ops.py — structured edits of a Room Spec (standard library only).

An op is a dict. Enabled now (the ones the edit demo needs):

    {"op": "add", "type": "stool", "id": "stool_1" (optional), "pos": [x, y], "yaw": 0, "z": 0,
     "size": [...], "style": {...}, "params": {...}, "role": "...", "capabilities": [...],
     "on": "spot_..." (items: rest on that spot), "need": "side_table" (optional, see reuse),
     "reuse_rejected": {"<existing id>": "why it cannot serve"}, "reason": "..."}
    {"op": "remove", "id": "...", "items": "error" | "remove"}     # items resting on it: refuse (default) or remove too
    {"op": "move", "id": "...", "pos": [x, y], "z": ... (optional), "on": "spot_..." (items)}
    {"op": "rotate", "id": "...", "yaw": <absolute degrees>}
    {"op": "repurpose", "id": "...", "role": "...", "capabilities": [...] | "add_capabilities": [...]
                                                   | "remove_capabilities": [...]}

"resize" and "restyle" are recognised but not enabled yet (they return an "op_disabled" error).

Every op gives a diff, and undo(spec, diff) puts the spec back exactly:

    {"op", "id", "kind": "add" | "remove" | "reuse" | "edit", "text": one line for logs,
     "changes": [{"id", "index", "before": obj | None, "after": obj | None}, ...]}

Moving or rotating furniture carries the items resting on it (they keep their place in its frame).

Reuse rule: before adding a piece of furniture, existing furniture that could do the job by a move or a
repurpose must be used instead, or each such candidate must be turned down with a reason in
"reuse_rejected". The job ("need") is the new type's name unless the op says otherwise; an existing
object can do it if it is of that type or its type lists the need in can_also (registry.py), or, for an
explicit need, if the need is one of its capabilities. apply_plan() counts reuse / add in its summary.

Errors are schema.err() dicts, raised together as OpError(errors).
"""
import copy

from . import geometry as g
from . import registry, scene, schema

ENABLED = ("add", "remove", "move", "rotate", "repurpose")
DEFERRED = ("resize", "restyle")
ROUND = 4


class OpError(Exception):
    def __init__(self, errors):
        self.errors = errors
        Exception.__init__(self, "; ".join(e["msg"] for e in errors))


def _fail(rule, obj, msg, **data):
    raise OpError([schema.err(rule, obj, msg, **data)])


def _r(v):
    v = round(v, ROUND)
    return int(v) if v == int(v) else v


def _index(spec, oid):
    for k, o in enumerate(spec["objects"]):
        if o["id"] == oid:
            return k
    return None


def _get(spec, oid, op):
    k = _index(spec, oid) if isinstance(oid, str) else None
    if k is None:
        _fail("op_param", oid, f"{op}: no object with id '{oid}'",
              known=[o["id"] for o in spec["objects"]])
    return k, spec["objects"][k]


def _number(op, key, obj, default=None, required=False):
    v = op.get(key, default)
    if v is None and not required:
        return None
    if not schema._num(v):
        _fail("op_param", obj, f"{op.get('op')}: '{key}' must be a number", value=v)
    return v


def _pos(op, obj, required=True):
    v = op.get("pos")
    if v is None and not required:
        return None
    if not schema._vec(v, 2):
        _fail("op_param", obj, f"{op.get('op')}: 'pos' must be [x, y]", value=v)
    return [_r(v[0]), _r(v[1])]


def _not_kept(o, op):
    if o.get("keep"):
        _fail("keep", o["id"], f"{op}: '{o['id']}' is marked keep and cannot be changed")


def _check_obj(spec, o):
    ids = {x["id"] for x in spec["objects"] if x is not o}
    errs = schema.check_object(o, ids)
    if errs:
        raise OpError(errs)


def _new_id(spec, type_name):
    used = {o["id"] for o in spec["objects"]}
    n = 1
    while f"{type_name}_{n}" in used:
        n += 1
    return f"{type_name}_{n}"


def _spot(spec, label, obj):
    s = scene.spots(spec)
    if label not in s:
        _fail("op_param", obj, f"no spot '{label}'", known=sorted(s))
    return s[label]


def _spot_taken(spec, label, obj):
    for o in scene.items(spec):
        if o.get("on") == label and o["id"] != obj:
            _fail("spot_taken", obj, f"spot '{label}' already holds '{o['id']}'", by=o["id"], spot=label)


def resting_on(spec, furn):
    """Items resting on a piece of furniture: those whose "on" spot is one of its spots, or whose bottom
    is on one of its surfaces (z within 1 cm, centre inside). Rugs carry nothing."""
    if furn["type"] in ("item", "rug"):
        return []
    surfs = registry.get(furn["type"]).surfaces(furn)
    labels = {s[0] for surf in surfs for s in surf["spots"]}
    out = []
    for o in scene.items(spec):
        if o.get("on"):
            if o["on"] in labels:
                out.append(o)
            continue
        z = o.get("z", 0)
        for surf in surfs:
            if abs(z - surf["z"]) <= 1 and g.point_in_rect(o["pos"], surf["rect"]):
                out.append(o)
                break
    return out


def _carry(spec, furn_before, furn_after):
    """Move the items resting on furn_before so they keep their place in its frame. Returns changes."""
    changes = []
    dyaw = furn_after.get("yaw", 0) - furn_before.get("yaw", 0)
    dz = furn_after.get("z", 0) - furn_before.get("z", 0)
    for it in resting_on(spec, furn_before):
        k = _index(spec, it["id"])
        before = copy.deepcopy(it)
        local = g.to_local(furn_before["pos"], furn_before.get("yaw", 0), it["pos"])
        x, y = g.to_world(furn_after["pos"], furn_after.get("yaw", 0), local)
        it["pos"] = [_r(x), _r(y)]
        it["z"] = _r(it.get("z", 0) + dz)
        it["yaw"] = _r((it.get("yaw", 0) + dyaw) % 360)
        changes.append({"id": it["id"], "index": k, "before": before, "after": copy.deepcopy(it)})
    return changes


def _is_reuse(o, added):
    return o["type"] != "item" and o["id"] not in added


# --------------------------------------------------------------------------- the ops

def _add(spec, op, added):
    tname = op.get("type")
    if tname not in registry.TYPES:
        _fail("op_param", op.get("id"), f"add: unknown type '{tname}'", known=sorted(registry.TYPES))
    t = registry.TYPES[tname]
    oid = op.get("id") or _new_id(spec, tname)
    if _index(spec, oid) is not None:
        _fail("op_param", oid, f"add: id '{oid}' already exists")
    extra = {}
    for key in ("style", "params", "role", "capabilities"):
        if key in op:
            extra[key] = copy.deepcopy(op[key])
    if "params" in extra and not isinstance(extra["params"], dict):
        _fail("op_param", oid, "add: 'params' must be a dict")
    size = op.get("size")
    if size is not None and not schema._vec(size, 3):
        _fail("op_param", oid, "add: 'size' must be [x, y, height]", value=size)
    yaw = _number(op, "yaw", oid, 0)
    if tname == "item" and op.get("on"):
        _spot_taken(spec, op["on"], oid)
        x, y, z = _spot(spec, op["on"], oid)
        o = t.new(oid, [_r(x), _r(y)], yaw=yaw, z=_r(z), size=size, **extra)
        o["on"] = op["on"]
    else:
        pos = _pos(op, oid)
        default_z = scene.floor_height(spec, *pos) if tname == "item" else 0
        o = t.new(oid, pos, yaw=yaw, z=_number(op, "z", oid, default_z), size=size, **extra)
    _check_obj(spec, o)
    spec["objects"].append(o)
    added.add(oid)
    return {"op": "add", "id": oid, "kind": "add",
            "text": f"add {tname} '{oid}' at {o['pos']}" + (f" on {o['on']}" if o.get("on") else ""),
            "changes": [{"id": oid, "index": len(spec["objects"]) - 1, "before": None, "after": copy.deepcopy(o)}]}


def _remove(spec, op, added):
    k, o = _get(spec, op.get("id"), "remove")
    _not_kept(o, "remove")
    mode = op.get("items", "error")
    if mode not in ("error", "remove"):
        _fail("op_param", o["id"], "remove: 'items' must be 'error' or 'remove'", value=mode)
    on = resting_on(spec, o) if o["type"] != "item" else []
    if on and mode == "error":
        _fail("has_items", o["id"], f"remove: items rest on '{o['id']}'; move them first or pass items: remove",
              items=[i["id"] for i in on])
    changes = []
    for victim in on + [o]:
        kk = _index(spec, victim["id"])
        changes.append({"id": victim["id"], "index": kk, "before": copy.deepcopy(victim), "after": None})
        del spec["objects"][kk]
    text = f"remove '{o['id']}'" + (f" with {[i['id'] for i in on]}" if on else "")
    return {"op": "remove", "id": o["id"], "kind": "remove", "text": text, "changes": changes}


def _move(spec, op, added):
    k, o = _get(spec, op.get("id"), "move")
    _not_kept(o, "move")
    before = copy.deepcopy(o)
    if o["type"] == "item" and op.get("on"):
        _spot_taken(spec, op["on"], o["id"])
        x, y, z = _spot(spec, op["on"], o["id"])
        o["pos"], o["z"], o["on"] = [_r(x), _r(y)], _r(z), op["on"]
        where = op["on"]
    else:
        if op.get("on"):
            _fail("op_param", o["id"], "move: 'on' is only for items")
        o["pos"] = _pos(op, o["id"])
        if "z" in op:
            o["z"] = _r(_number(op, "z", o["id"], required=True))
        elif o["type"] == "item":
            o["z"] = scene.floor_height(spec, *o["pos"])
        o.pop("on", None)
        where = o["pos"]
    _check_obj(spec, o)
    changes = [{"id": o["id"], "index": k, "before": before, "after": copy.deepcopy(o)}]
    carried = _carry(spec, before, o) if o["type"] != "item" else []
    changes += carried
    text = f"move '{o['id']}' {before['pos']} -> {where}"
    if carried:
        text += f", carrying {[c['id'] for c in carried]}"
    return {"op": "move", "id": o["id"], "kind": "reuse" if _is_reuse(o, added) else "edit",
            "text": text, "changes": changes}


def _rotate(spec, op, added):
    k, o = _get(spec, op.get("id"), "rotate")
    _not_kept(o, "rotate")
    before = copy.deepcopy(o)
    o["yaw"] = _r(_number(op, "yaw", o["id"], required=True) % 360)
    _check_obj(spec, o)
    changes = [{"id": o["id"], "index": k, "before": before, "after": copy.deepcopy(o)}]
    carried = _carry(spec, before, o) if o["type"] != "item" else []
    changes += carried
    text = f"rotate '{o['id']}' {before.get('yaw', 0)} -> {o['yaw']} deg"
    if carried:
        text += f", carrying {[c['id'] for c in carried]}"
    return {"op": "rotate", "id": o["id"], "kind": "reuse" if _is_reuse(o, added) else "edit",
            "text": text, "changes": changes}


def _repurpose(spec, op, added):
    k, o = _get(spec, op.get("id"), "repurpose")
    _not_kept(o, "repurpose")
    t = registry.get(o["type"])
    keys = [x for x in ("role", "capabilities", "add_capabilities", "remove_capabilities") if x in op]
    if not keys:
        _fail("op_param", o["id"], "repurpose: give role and/or capabilities / add_capabilities / remove_capabilities")
    for key in [x for x in keys if x != "role"]:
        if not (isinstance(op[key], list) and all(isinstance(c, str) for c in op[key])):
            _fail("op_param", o["id"], f"repurpose: '{key}' must be a list of names")
    if "role" in op and not (isinstance(op["role"], str) and op["role"]):
        _fail("op_param", o["id"], "repurpose: 'role' must be a non-empty string")
    before = copy.deepcopy(o)
    caps = list(o.get("capabilities", t.capabilities))
    if "capabilities" in op:
        caps = list(op["capabilities"])
    caps += [c for c in op.get("add_capabilities", []) if c not in caps]
    caps = [c for c in caps if c not in op.get("remove_capabilities", [])]
    allowed = list(t.capabilities) + list(t.can_also)
    bad = [c for c in caps if c not in allowed]
    if bad:
        _fail("repurpose", o["id"], f"repurpose: a {t.name} cannot serve as {bad}", allowed=allowed)
    o["capabilities"] = caps
    if "role" in op:
        o["role"] = op["role"]
    text = f"repurpose '{o['id']}'"
    if o.get("role") != before.get("role"):
        text += f" role '{before.get('role')}' -> '{o['role']}'"
    gained = [c for c in caps if c not in before.get("capabilities", [])]
    lost = [c for c in before.get("capabilities", []) if c not in caps]
    if gained:
        text += f" +{gained}"
    if lost:
        text += f" -{lost}"
    return {"op": "repurpose", "id": o["id"], "kind": "reuse" if _is_reuse(o, added) else "edit",
            "text": text, "changes": [{"id": o["id"], "index": k, "before": before, "after": copy.deepcopy(o)}]}


_OPS = {"add": _add, "remove": _remove, "move": _move, "rotate": _rotate, "repurpose": _repurpose}


def _apply(spec, op, added):
    """Apply one op to spec in place; return its diff."""
    if not isinstance(op, dict) or "op" not in op:
        _fail("op_param", None, "an op must be a dict with an 'op' key", value=op)
    name = op["op"]
    if name in DEFERRED:
        _fail("op_disabled", op.get("id"), f"'{name}' is not enabled yet; use {list(ENABLED)}")
    if name not in _OPS:
        _fail("op_param", op.get("id"), f"unknown op '{name}'", known=list(ENABLED))
    return _OPS[name](spec, op, added)


def apply_op(spec, op):
    """(new spec, diff). The input spec is not changed."""
    out = schema.clone(spec)
    return out, _apply(out, op, set())


def undo(spec, diff):
    """The spec as it was before diff (new copy)."""
    out = schema.clone(spec)
    for c in reversed(diff["changes"]):
        k = _index(out, c["id"])
        if c["before"] is None:
            del out["objects"][k]
        elif c["after"] is None:
            out["objects"].insert(c["index"], copy.deepcopy(c["before"]))
        else:
            out["objects"][k] = copy.deepcopy(c["before"])
    return out


# --------------------------------------------------------------------------- reuse

def reuse_candidates(spec, need, explicit=False, exclude=()):
    """Existing furniture (not keep, not in exclude) that could serve `need` by a move or a repurpose."""
    out = []
    for o in scene.furniture(spec):
        if o.get("keep") or o["id"] in exclude:
            continue
        t = registry.get(o["type"])
        if o["type"] == need or need in t.can_also or (explicit and need in o.get("capabilities", [])):
            out.append(o["id"])
    return out


def check_reuse(spec, ops):
    """Errors for add ops whose need could be met by existing furniture that the plan neither reuses nor
    explains away in reuse_rejected. Furniture the plan already moves / rotates / repurposes is in use."""
    used = {op.get("id") for op in ops if isinstance(op, dict) and op.get("op") in ("move", "rotate", "repurpose")}
    out = []
    for n, op in enumerate(ops):
        if not isinstance(op, dict) or op.get("op") != "add" or op.get("type") in (None, "item"):
            continue
        need = op.get("need") or op.get("type")
        cands = reuse_candidates(spec, need, explicit="need" in op, exclude=used)
        rejected = op.get("reuse_rejected") or {}
        missing = [c for c in cands if not (isinstance(rejected.get(c), str) and rejected[c].strip())]
        if missing:
            out.append(schema.err("reuse", op.get("id") or op.get("type"),
                                  f"add {op.get('type')}: existing {missing} could serve '{need}' by move/repurpose; "
                                  f"reuse one, or say why not in reuse_rejected",
                                  op_index=n, need=need, candidates=missing))
    return out


# --------------------------------------------------------------------------- plans

def apply_plan(spec, ops, request="", reuse_rule=True):
    """Apply a list of ops atomically. Returns (new spec, diffs, summary); raises OpError with every error
    found (each tagged with op_index). A failing op is skipped and the rest still tried, so one round
    reports as much as possible. The input spec is never changed."""
    if not isinstance(ops, list):
        raise OpError([schema.err("op_param", None, "ops must be a list")])
    errors = check_reuse(spec, ops) if reuse_rule else []
    out = schema.clone(spec)
    diffs, added = [], set()
    for n, op in enumerate(ops):
        try:
            d = _apply(out, op, added)
        except OpError as e:
            for x in e.errors:
                x.setdefault("op_index", n)
            errors += e.errors
            continue
        d["op_index"] = n
        diffs.append(d)
    if errors:
        raise OpError(errors)
    s = summarize(diffs)
    meta = out.setdefault("meta", {})
    meta["version"] = meta.get("version", 0) + 1
    meta.setdefault("history", []).append({"version": meta["version"], "request": request,
                                           "reuse": s["reuse"], "add": s["add"], "remove": s["remove"],
                                           "ops": [d["text"] for d in diffs]})
    return out, diffs, s


def summarize(diffs):
    reuse_ids, add_ids, remove_ids, edit_ids = [], [], [], []
    for d in diffs:
        bucket = {"reuse": reuse_ids, "add": add_ids, "remove": remove_ids, "edit": edit_ids}[d["kind"]]
        if d["id"] not in bucket:
            bucket.append(d["id"])
    reuse_ids = [i for i in reuse_ids if i not in remove_ids]
    return {"reuse": len(reuse_ids), "add": len(add_ids), "remove": len(remove_ids), "edit": len(edit_ids),
            "reuse_ids": reuse_ids, "add_ids": add_ids, "remove_ids": remove_ids, "edit_ids": edit_ids}


def undo_plan(spec, diffs):
    """The spec before apply_plan (meta version and history included)."""
    out = spec
    for d in reversed(diffs):
        out = undo(out, d)
    out = schema.clone(out) if out is spec else out
    meta = out.get("meta", {})
    if meta.get("history"):
        meta["history"].pop()
        meta["version"] = meta.get("version", 1) - 1
    return out


def changed_ids(diffs):
    """Every object id a list of diffs touched (for highlighting in plans)."""
    out = []
    for d in diffs:
        for c in d["changes"]:
            if c["id"] not in out:
                out.append(c["id"])
    return out
