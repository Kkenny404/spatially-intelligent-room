"""
walkmap.py — body-aware walkability for the room layout (reads the layout constants from ue_room.py).

Every footprint on the floor has a height range: `clear` (free space underneath) and `top`.
A body has a radius, a height, and how high it can step or hop over. A footprint blocks a body
unless the body can get OVER it (top <= step) or UNDER it (clear >= height). So an adult steps
over a low box but not under a table; a cat walks under the coffee table and hops over boxes.
"""
import math
from collections import deque

import numpy as np

_src = open(__file__.replace("walkmap.py", "ue_room.py"), encoding="utf-8").read()
ns = {}
exec(_src[_src.index("BASE = 10.0"):_src.index("# label, shape, scale")], ns)

# radius = half the width when walking normally; side = half the body depth when side-stepping
# through a narrow gap (a cat is already narrow, so it has no separate side-step size).
BODIES = {
    "adult": {"radius": 25, "side": 15, "height": 170, "step": 35},
    "child": {"radius": 18, "side": 11, "height": 110, "step": 20},
    "cat":   {"radius": 12, "side": 12, "height": 25,  "step": 45},
}

CELL = 5   # cm
X0, X1, Y0, Y1 = -60, ns["ROOM_X"], 0, ns["ROOM_Y"]
DOOR = (15, 70)


def _table_parts(xr, yr, top, thick=4, leg=5):
    parts = [("rect", xr[0], xr[1], yr[0], yr[1], top - thick, top)]          # top board: space underneath
    for x, y in [(xr[0], yr[0]), (xr[1] - leg, yr[0]), (xr[0], yr[1] - leg), (xr[1] - leg, yr[1] - leg)]:
        parts.append(("rect", x, x + leg, y, y + leg, 0, top))                  # legs: solid
    return parts


def footprints(floor_boxes=()):
    """(kind, ..., clear, top). floor_boxes: (x0, x1, y0, y1, top) for objects lying on the floor."""
    f = []
    f.append(("rect",) + ns["SHELF_X"] + ns["SHELF_YR"] + (0, ns["SHELF_BOARDS"][-1] + 40))
    f += _table_parts(ns["DESK"]["x"], ns["DESK"]["y"], ns["DESK"]["top"])
    f += _table_parts(ns["COFFEE"]["x"], ns["COFFEE"]["y"], ns["COFFEE"]["top"])
    f += _table_parts(ns["SIDE_TABLE"]["x"], ns["SIDE_TABLE"]["y"], ns["SIDE_TABLE"]["top"])
    s = ns["SOFA"]
    f.append(("rect", s["x"][0], s["x"][1], s["y"][0] + s["back_depth"], s["y"][1], 0, s["seat"]))
    f.append(("rect", s["x"][0], s["x"][1], s["y"][0], s["y"][0] + s["back_depth"], 0, s["back"]))
    lx, ly = ns["FLOOR_LAMP"]["centre"]
    f.append(("circle", lx, ly, 18, 0, ns["FLOOR_LAMP"]["height"]))
    c = ns["CHAIR"]
    f.append(("circle", c["centre"][0], c["centre"][1], c["size"] / 2 * math.sqrt(2), c["seat"] - 4, c["back"]))
    d = ns["DOORWAY"]
    f.append(("rect", -20, 0, -20, d["y"][0], 0, ns["WALL_H"]))            # front wall, left of the doorway
    f.append(("rect", -20, 0, d["y"][1], ns["ROOM_Y"] + 20, 0, ns["WALL_H"]))  # front wall, right of it
    for b in floor_boxes:
        f.append(("rect", b[0], b[1], b[2], b[3], 0, b[4]))
    return f


def blocks(fp, body):
    clear, top = fp[-2], fp[-1]
    return not (top <= body["step"] or clear >= body["height"])


def grid(body, floor_boxes=(), sidestep=False):
    """Free cells for this body. sidestep=True uses the body's depth instead of its width."""
    r = body["side"] if sidestep else body["radius"]
    nx, ny = (X1 - X0) // CELL, (Y1 - Y0) // CELL
    xs = X0 + (np.arange(nx) + 0.5) * CELL
    ys = Y0 + (np.arange(ny) + 0.5) * CELL
    XX, YY = np.meshgrid(xs, ys, indexing="ij")
    free = (YY > r) & (YY < Y1 - r) & (XX < X1 - r)
    for fp in footprints(floor_boxes):
        if not blocks(fp, body):
            continue
        if fp[0] == "circle":
            _, cx, cy, cr, _, _ = fp
            free &= np.hypot(XX - cx, YY - cy) > cr + r
        else:
            _, x0, x1, y0, y1, _, _ = fp
            dx = np.maximum(np.maximum(x0 - XX, XX - x1), 0)
            dy = np.maximum(np.maximum(y0 - YY, YY - y1), 0)
            free &= np.hypot(dx, dy) > r
    return free, xs, ys


def _cell(p):
    return int((p[0] - X0) // CELL), int((p[1] - Y0) // CELL)


def reachable(free, start=DOOR):
    seen = np.zeros_like(free)
    i, j = _cell(start)
    if not free[i, j]:
        return seen
    q = deque([(i, j)])
    seen[i, j] = True
    while q:
        a, b = q.popleft()
        for da, db in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
            c, d = a + da, b + db
            if 0 <= c < free.shape[0] and 0 <= d < free.shape[1] and free[c, d] and not seen[c, d]:
                seen[c, d] = True
                q.append((c, d))
    return seen


def can_reach(seen, p):
    i, j = _cell(p)
    return bool(seen[i, j])
