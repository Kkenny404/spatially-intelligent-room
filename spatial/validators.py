"""
validators.py — spatial rules on a Room Spec (standard library only).

Order, as the agent loop runs them: collision -> support -> bounds/doorway -> walkability.
`validate()` stops at the first stage that reports errors, so the planner is not asked to fix a
walkability problem caused by a piece of furniture standing inside another one.

Every error is shaped like schema.err: {"rule", "object", "msg", ...numbers}. The stage is added
as "stage".

Collision is checked between real parts (registry.parts), not between footprints: footprints
deliberately over-approximate rotated furniture (a 30 degree sofa becomes a circle), which would
report collisions that are not there. Rugs are left out — everything stands on them.
"""
import math

from . import geometry as g
from . import registry
from . import scene
from . import schema
from . import walk

Z_EPS = 1e-3        # cm; parts that touch exactly (an item on a shelf board) do not collide
XY_EPS = 1e-6
Z_TOL = 1.0         # cm; "resting on" / "on the floor" tolerance

DOOR_CLEAR = 40     # cm of clear floor in front of the doorway


# ---------------------------------------------------------------- bodies of parts

def _part_box(p):
    """A part (scene.parts / registry.parts) as a plan polygon and a z range."""
    c, s, yaw = p["centre"], p["scale"], p["yaw"]
    hx, hy = s[0] * 50.0, s[1] * 50.0
    if p["shape"] in ("cylinder", "sphere", "cone"):
        r = min(hx, hy)
        poly = g.corners((c[0], c[1]), 0, -r, r, -r, r)
    else:
        poly = g.corners((c[0], c[1]), yaw, -hx, hx, -hy, hy)
    return {"poly": poly, "z": (c[2] - s[2] * 50.0, c[2] + s[2] * 50.0),
            "centre": (c[0], c[1]), "label": p["label"]}


def _boxes(spec):
    out = []
    for o in spec["objects"]:
        if o["type"] == "rug":          # floor covering: everything stands on it
            continue
        for p in registry.get(o["type"]).parts(o):
            b = _part_box(p)
            b["owner"] = o["id"]
            out.append(b)
    return out


def _aabb(poly):
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return min(xs), max(xs), min(ys), max(ys)


# ---------------------------------------------------------------- collision

def collision(spec):
    """Two different objects may not occupy the same space. Touching is fine (items on surfaces)."""
    boxes = _boxes(spec)
    hits = {}
    for a in range(len(boxes)):
        A = boxes[a]
        for b in range(a + 1, len(boxes)):
            B = boxes[b]
            if A["owner"] == B["owner"]:
                continue
            if min(A["z"][1], B["z"][1]) - max(A["z"][0], B["z"][0]) <= Z_EPS:
                continue
            if not g.polys_overlap(A["poly"], B["poly"], XY_EPS):
                continue
            key = tuple(sorted((A["owner"], B["owner"])))
            ab, bb = _aabb(A["poly"]), _aabb(B["poly"])
            w = min(ab[1], bb[1]) - max(ab[0], bb[0])
            h = min(ab[3], bb[3]) - max(ab[2], bb[2])
            area = max(w, 0.0) * max(h, 0.0)
            overlap_z = min(A["z"][1], B["z"][1]) - max(A["z"][0], B["z"][0])
            if key not in hits or area > hits[key]["area"]:
                hits[key] = {"area": area, "z": overlap_z, "a": A, "b": B}
    out = []
    for key, h in hits.items():
        A, B = h["a"], h["b"]
        ab, bb = _aabb(A["poly"]), _aabb(B["poly"])
        where = [(max(ab[0], bb[0]) + min(ab[1], bb[1])) / 2,
                 (max(ab[2], bb[2]) + min(ab[3], bb[3])) / 2]
        out.append(schema.err(
            "collision", A["owner"],
            f"'{A['owner']}' and '{B['owner']}' overlap by about {h['area']:.0f} cm2 "
            f"(z overlap {h['z']:.0f} cm)",
            with_=[B["owner"]], parts=[A["label"], B["label"]],
            where=[round(v, 1) for v in where],
            area_cm2=round(h["area"], 1), z_overlap=round(h["z"], 1)))
    return out


# ---------------------------------------------------------------- support

def _item_in_surface(o, s):
    poly = g.corners(o["pos"], o.get("yaw", 0), -o["size"][0] / 2, o["size"][0] / 2,
                     -o["size"][1] / 2, o["size"][1] / 2)
    return all(g.poly_contains_point(s["poly"], p, 0.5) for p in poly)


def _touches_wall(spec, o):
    room = spec["room"]
    for x, y in scene.outline(spec, o):
        if (abs(x) <= 2 or abs(x - room["x"]) <= 2 or abs(y) <= 2 or abs(y - room["y"]) <= 2):
            return True
    return False


def support(spec):
    """Nothing floats: items sit on a spot or on a surface (or on the floor), furniture stands on the floor."""
    out = []
    surfs = scene.surfaces(spec)
    spots = scene.spots(spec)
    used = {}
    for o in spec["objects"]:
        t = registry.get(o["type"])
        if o["type"] == "item":
            if o.get("on"):
                label = o["on"]
                if label not in spots:
                    out.append(schema.err("support", o["id"], f"spot '{label}' does not exist",
                                          spot=label))
                    continue
                x, y, z = spots[label]
                if abs(o["pos"][0] - x) > Z_TOL or abs(o["pos"][1] - y) > Z_TOL or abs(o["z"] - z) > Z_TOL:
                    out.append(schema.err(
                        "support", o["id"], f"'{o['id']}' is on '{label}' but not at it",
                        spot=label, want=[round(x, 1), round(y, 1), round(z, 1)],
                        got=[round(o["pos"][0], 1), round(o["pos"][1], 1), round(o["z"], 1)]))
                if label in used:
                    out.append(schema.err("support", o["id"],
                                          f"spot '{label}' already holds '{used[label]}'",
                                          spot=label, with_=used[label]))
                used[label] = o["id"]
                continue
            floor_z = scene.floor_height(spec, o["pos"][0], o["pos"][1])
            if abs(o["z"] - floor_z) <= Z_TOL:
                continue
            resting = [s for s in surfs
                       if abs(s["z"] - o["z"]) <= Z_TOL and _item_in_surface(o, s)]
            if not resting:
                out.append(schema.err(
                    "support", o["id"],
                    f"'{o['id']}' floats at z {o['z']:.0f} cm: no surface at that height under it",
                    z=round(o["z"], 1), floor_z=round(floor_z, 1)))
            continue
        z = o.get("z", 0)
        if t.mount == "floor" and abs(z) > Z_TOL:
            out.append(schema.err("support", o["id"],
                                  f"'{o['id']}' is floor mounted but sits at z {z:.0f} cm", z=z))
        elif t.mount == "wall":
            if z <= Z_TOL:
                out.append(schema.err("support", o["id"],
                                      f"wall mounted '{o['id']}' needs a height above the floor", z=z))
            elif not _touches_wall(spec, o):
                out.append(schema.err("support", o["id"],
                                      f"wall mounted '{o['id']}' does not touch a wall", z=z))
    return out


# ---------------------------------------------------------------- bounds / doorway

def bounds(spec):
    """Every object inside the room, below the walls; nothing in the doorway or right in front of it."""
    room = spec["room"]
    out = []
    X, Y, H = room["x"], room["y"], room["wall_h"]
    d0, d1 = room["doorway"]["y"]
    dhv = room["doorway"]["height"]
    for o in spec["objects"]:
        poly = scene.outline(spec, o)
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        if min(xs) < -XY_EPS or max(xs) > X + XY_EPS or min(ys) < -XY_EPS or max(ys) > Y + XY_EPS:
            out.append(schema.err(
                "bounds", o["id"],
                f"'{o['id']}' sticks out of the room (x {min(xs):.0f}..{max(xs):.0f}, "
                f"y {min(ys):.0f}..{max(ys):.0f}; room is {X:.0f} x {Y:.0f})",
                rect=[round(min(xs), 1), round(max(xs), 1), round(min(ys), 1), round(max(ys), 1)]))
        top = o.get("z", 0) + o["size"][2]
        if top > H + XY_EPS:
            out.append(schema.err("bounds", o["id"],
                                  f"'{o['id']}' is {top:.0f} cm tall, the walls are {H:.0f} cm",
                                  top=round(top, 1), wall_h=H))
        elif o.get("z", 0) < dhv:
            strip = [0, DOOR_CLEAR, d0, d1]
            if g.polys_overlap(poly, g.corners((0, 0), 0, strip[0], strip[1], strip[2], strip[3])):
                out.append(schema.err(
                    "doorway", o["id"],
                    f"'{o['id']}' blocks the approach to the door "
                    f"(nothing within {DOOR_CLEAR} cm in front of it)",
                    rect=strip, object_rect=[round(v, 1) for v in _aabb(poly)]))
    return out


# ---------------------------------------------------------------- in order

def validate(spec, targets=(), bodies=None, first_only=True):
    """collision -> support -> bounds/doorway -> walkability. Stops at the first failing stage.

    targets: as walk.check_walkable (walked from the door). first_only=False runs every stage.
    """
    stages = [("collision", lambda: collision(spec)),
              ("support", lambda: support(spec)),
              ("bounds", lambda: bounds(spec)),
              ("walk", lambda: walk.check_walkable(spec, targets, bodies))]
    out = []
    for name, fn in stages:
        errs = fn()
        for e in errs:
            e["stage"] = name
        out += errs
        if errs and first_only:
            break
    return out
