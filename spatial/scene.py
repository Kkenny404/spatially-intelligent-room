"""
scene.py — derived geometry of a whole Room Spec: every part UE builds, every footprint, surface and spot.

The room itself (floor, four walls, doorway in the front wall at x = 0) is built here with the same
labels and boxes as ue_room.build_room(); furniture and items come from registry.py.
"""
from . import geometry as g
from . import registry

WALL_T = 20          # wall thickness, outside the room (as in build_room)
FLOOR_T = 10


def room_parts(room):
    X, Y, H = room["x"], room["y"], room["wall_h"]
    d0, d1 = room["doorway"]["y"]
    dh = room["doorway"]["height"]
    t = WALL_T
    wall = registry.PALETTE[room.get("wall_style", "wall")]
    floor = registry.PALETTE[room.get("floor_style", "floor")]

    def box(label, lo, hi, mat):
        return {"label": label, "shape": "cube", "centre": [(a + b) / 2 for a, b in zip(lo, hi)],
                "scale": [(b - a) / 100.0 for a, b in zip(lo, hi)], "mat": mat[0], "rgb": list(mat[1]), "yaw": 0}

    return [box("room_floor", (-t, -t, -FLOOR_T), (X + t, Y + t, 0), floor),
            box("wall_back", (X, -t, 0), (X + t, Y + t, H), wall),
            box("wall_left", (-t, -t, 0), (X, 0, H), wall),
            box("wall_right", (-t, Y, 0), (X, Y + t, H), wall),
            box("wall_front_l", (-t, -t, 0), (0, d0, H), wall),
            box("wall_front_r", (-t, d1, 0), (0, Y + t, H), wall),
            box("wall_front_top", (-t, d0, dh), (0, d1, H), wall)]


def room_footprints(room):
    """Only the front wall: the other walls are the edges of the walk grid (as in walkmap.py)."""
    d0, d1 = room["doorway"]["y"]
    H = room["wall_h"]
    return [("rect", -WALL_T, 0, -WALL_T, d0, 0, H),
            ("rect", -WALL_T, 0, d1, room["y"] + WALL_T, 0, H)]


def find(spec, oid):
    for o in spec["objects"]:
        if o["id"] == oid:
            return o
    raise KeyError(f"no object '{oid}'")


def furniture(spec):
    return [o for o in spec["objects"] if o["type"] != "item"]


def items(spec):
    return [o for o in spec["objects"] if o["type"] == "item"]


def parts(spec):
    out = room_parts(spec["room"])
    for o in spec["objects"]:
        out += registry.get(o["type"]).parts(o)
    return out


def footprints(spec, include_items=True):
    out = []
    for o in furniture(spec):
        out += registry.get(o["type"]).footprints(o)
    out += room_footprints(spec["room"])
    if include_items:
        for o in items(spec):
            out += registry.get("item").footprints(o)
    return out


def footprints_tagged(spec, include_items=True):
    """[(owner id or None for the room, footprint)] in the same order as footprints()."""
    out = [(None, f) for f in room_footprints(spec["room"])]
    for o in furniture(spec):
        out += [(o["id"], f) for f in registry.get(o["type"]).footprints(o)]
    if include_items:
        for o in items(spec):
            out += [(o["id"], f) for f in registry.get("item").footprints(o)]
    return out


def floor_height(spec, x, y):
    """Height of the walkable floor at (x, y): rug top if a rug lies there (edges included, as in build_room)."""
    h = 0
    for o in spec["objects"]:
        if o["type"] == "rug":
            r = g.rect_world(o["pos"], o.get("yaw", 0), -o["size"][0] / 2, o["size"][0] / 2,
                             -o["size"][1] / 2, o["size"][1] / 2)
            if r[0] <= x <= r[1] and r[2] <= y <= r[3]:
                h = max(h, o.get("z", 0) + o["size"][2])
    return h


def surfaces(spec):
    """All surfaces of all furniture, plus the floor (with the room's floor spots)."""
    room = spec["room"]
    floor_spots = [(f"spot_floor_{k}", x, y, floor_height(spec, x, y))
                   for k, (x, y) in enumerate(room.get("floor_spots", []), start=1)]
    out = [{"name": "floor", "object": None, "z": 0, "rect": [0, room["x"], 0, room["y"]],
            "poly": g.corners((0, 0), 0, 0, room["x"], 0, room["y"]), "spots": floor_spots}]
    for o in furniture(spec):
        out += registry.get(o["type"]).surfaces(o)
    return out


def spots(spec):
    """label -> (x, y, z above the floor), in build order."""
    out = {}
    for s in surfaces(spec):
        for label, x, y, z in s["spots"]:
            out[label] = (x, y, z)
    return out


def outline(spec, o):
    return registry.get(o["type"]).outline(o)
