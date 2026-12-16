"""
walk.py — body-aware walkability for a Room Spec, as a validator (standard library only).

This is a pure-Python re-implementation of walkmap.py that works from the spec instead of the
ue_room.py constants: the same cell size, the same origin (x = -60, so the wall in front of the
doorway is inside the grid), the same 8-connected BFS from the door. tests/test_walk.py checks the
two grids cell for cell, and the six reachable-grid hashes recorded in DEVLOG.md.

On top of the grid:
    check_walkable(spec, targets, bodies)
        every target is a body + a place ("get from the door to the sofa"). If the body cannot get
        there, the error says which body, which target, and roughly where the tightest point is
        (pinch), which objects make it tight, and how wide the gap is.
    check_climb(spec, targets, bodies)
        raised surfaces a body can reach by jumping (cat, old cat): platforms are joined when the
        horizontal distance allows the jump and the rise is within the body's jump_up.

Grid layout: free[i][j] is the cell whose centre is at x = X0 + (i + 0.5) * CELL and
y = (j + 0.5) * CELL — the same (x, y) order walkmap's numpy arrays use.
"""
import math
from collections import deque

from . import scene

CELL = 5                     # cm
X0 = -60                     # grid starts outside the front wall, as in walkmap.py
DOOR = (15, 70)              # start point, on the doorway line

# Walking bodies. Must match BODIES in walkmap.py (a test checks the shared keys).
BODIES = {
    "adult": {"radius": 25, "side": 15, "height": 170, "step": 35},
    "child": {"radius": 18, "side": 11, "height": 110, "step": 20},
    "cat":   {"radius": 12, "side": 12, "height": 25, "step": 45, "jump_up": 150},
}

NEAR = 30                    # how close to a target counts as "got there" (cm)
DIRS = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1))


# ---------------------------------------------------------------- geometry, as in walkmap.py

def blocks(fp, body):
    clear, top = fp[-2], fp[-1]
    return not (top <= body["step"] or clear >= body["height"])


def fp_dist(fp, x, y):
    """Distance from (x, y) to a footprint's outline (cm, 0 inside). walkmap's `> r` test."""
    if fp[0] == "circle":
        _, cx, cy, cr, _, _ = fp
        return math.hypot(x - cx, y - cy) - cr
    _, x0, x1, y0, y1, _, _ = fp
    dx = max(max(x0 - x, x - x1), 0.0)
    dy = max(max(y0 - y, y - y1), 0.0)
    return math.hypot(dx, dy)


def _dims(room):
    return (room["x"] - X0) // CELL, room["y"] // CELL


def _axis(n, start):
    return [start + (k + 0.5) * CELL for k in range(n)]


def body_radius(body, sidestep=False):
    return body["side"] if sidestep else body["radius"]


def grid(spec, body, sidestep=False, include_items=True):
    """(free, xs, ys): free[i][j] is walkable for this body. Mirrors walkmap.grid cell for cell."""
    room = spec["room"]
    r = body_radius(body, sidestep)
    nx, ny = _dims(room)
    xs, ys = _axis(nx, X0), _axis(ny, 0)
    blocked = [fp for _, fp in scene.footprints_tagged(spec, include_items) if blocks(fp, body)]
    free = []
    for x in xs:
        row = []
        for y in ys:
            ok = (y > r) and (y < room["y"] - r) and (x < room["x"] - r)
            if ok:
                for fp in blocked:
                    if fp_dist(fp, x, y) <= r:
                        ok = False
                        break
            row.append(ok)
        free.append(row)
    return free, xs, ys


def cell(p):
    return int((p[0] - X0) // CELL), int(p[1] // CELL)


def reachable(free, start=DOOR):
    """8-connected flood fill from the door — the same walk as walkmap.reachable()."""
    nx = len(free)
    ny = len(free[0]) if nx else 0
    seen = [[False] * ny for _ in range(nx)]
    i, j = cell(start)
    if not (0 <= i < nx and 0 <= j < ny) or not free[i][j]:
        return seen
    seen[i][j] = True
    q = deque([(i, j)])
    while q:
        a, b = q.popleft()
        for da, db in DIRS:
            c, d = a + da, b + db
            if 0 <= c < nx and 0 <= d < ny and free[c][d] and not seen[c][d]:
                seen[c][d] = True
                q.append((c, d))
    return seen


def tobytes(seen):
    """The grid as bytes in numpy's [i][j] C order, so the DEVLOG hashes can be recomputed."""
    return bytes(1 if v else 0 for row in seen for v in row)


def can_reach(seen, p):
    i, j = cell(p)
    return 0 <= i < len(seen) and 0 <= j < len(seen[0]) and seen[i][j]


def walkable_cells(spec, body, sidestep=False, include_items=True):
    """{(i, j)} the body can stand on, for drawing."""
    free, _, _ = grid(spec, body, sidestep, include_items)
    seen = reachable(free)
    return set((i, j) for i, row in enumerate(seen) for j, v in enumerate(row) if v)


# ---------------------------------------------------------------- targets

def _target_region(spec, t, near, nx, ny, xs, ys):
    """Cells that count as being at the target, plus the target point (None for an object)."""
    if t.get("object"):
        fps = [fp for oid, fp in scene.footprints_tagged(spec) if oid == t["object"]]
        if not fps:
            return [], None
        out = []
        for i in range(nx):
            for j in range(ny):
                if any(fp_dist(fp, xs[i], ys[j]) <= near for fp in fps):
                    out.append((i, j))
        return out, None
    if t.get("spot"):
        spots = scene.spots(spec)
        if t["spot"] not in spots:
            return [], None
        p = spots[t["spot"]][:2]
    elif t.get("at"):
        p = tuple(t["at"][:2])
    else:
        return [], None
    out = []
    for i in range(nx):
        for j in range(ny):
            if math.hypot(xs[i] - p[0], ys[j] - p[1]) <= near:
                out.append((i, j))
    return out, p


def _dist_field(free, seen):
    """Distance in cells from the door-reachable area, walking through walls and furniture.

    Every cell gets a value: 0 on the reachable area, k for k steps away from it. A target that only
    has cells far from 0 is cut off; the shortest way there crosses the tightest spot (the pinch).
    """
    nx, ny = len(free), len(free[0])
    dist = [[-1] * ny for _ in range(nx)]
    q = deque()
    for i in range(nx):
        for j in range(ny):
            if seen[i][j]:
                dist[i][j] = 0
                q.append((i, j))
    while q:
        a, b = q.popleft()
        for da, db in DIRS:
            c, d = a + da, b + db
            if 0 <= c < nx and 0 <= d < ny and dist[c][d] < 0:
                dist[c][d] = dist[a][b] + 1
                q.append((c, d))
    return dist


def _pinch(path, blocked, r, xs, ys):
    """The tightest cell on the path, with the objects that squeeze it and the gap width there."""
    best, best_clear = None, None
    for i, j in path:
        clear = min([fp_dist(fp, xs[i], ys[j]) for _, fp in blocked] or [1e9])
        if best_clear is None or clear < best_clear:
            best, best_clear = (i, j), clear
    if best is None:
        return None, [], None
    i, j = best
    owners = set()
    for owner, fp in blocked:
        if fp_dist(fp, xs[i], ys[j]) <= r + CELL:
            owners.add(owner)
    return (xs[i], ys[j]), sorted(o for o in owners if o), 2 * best_clear


def _path_to_door(dist, start):
    """Walk downhill from a cell to the reachable area; the cells crossed are the pinch candidates."""
    path = [start]
    i, j = start
    nx, ny = len(dist), len(dist[0])
    for _ in range(nx * ny):
        if dist[i][j] == 0:
            break
        nxt = None
        for da, db in DIRS:
            c, d = i + da, j + db
            if 0 <= c < nx and 0 <= d < ny and dist[c][d] >= 0 and dist[c][d] < dist[i][j]:
                nxt = (c, d)
                break
        if nxt is None:
            break
        path.append(nxt)
        i, j = nxt
    return path


def _body_of(bodies, t, errors):
    name = t.get("body")
    if name not in bodies:
        errors.append({"rule": "walk_body", "object": t.get("object"), "body": name,
                       "msg": f"unknown body '{name}'", "known": sorted(bodies)})
        return None
    return bodies[name]


def _target_name(t):
    return t.get("name") or t.get("spot") or t.get("object") or t.get("surface") or str(t.get("at"))


# ---------------------------------------------------------------- check_walkable

def check_walkable(spec, targets=(), bodies=None, include_items=True):
    """Can each body walk from the door to each target? Errors say where the tightest point is.

    targets: [{"body": "adult", "name": "sofa", "object": "sofa"}]
             one of object / spot / at (an [x, y] point); optional "near" (cm, default NEAR).
    bodies:  name -> body dict; None uses BODIES. Pass e.g. dict(BODIES, old_cat=...).
    """
    bodies = BODIES if bodies is None else bodies
    errors = []
    cache = {}
    for t in targets:
        body = _body_of(bodies, t, errors)
        if body is None:
            continue
        near = t.get("near", NEAR)
        nx, ny = _dims(spec["room"])
        xs, ys = _axis(nx, X0), _axis(ny, 0)
        region, point = _target_region(spec, t, near, nx, ny, xs, ys)
        if not region:
            errors.append({"rule": "walk_target", "object": t.get("object"), "body": t.get("body"),
                           "target": _target_name(t), "msg": "target has no cells in the room"})
            continue
        done = False
        for sidestep in (False, True):
            key = (t["body"], sidestep)
            if key not in cache:
                free, gxs, gys = grid(spec, body, sidestep, include_items)
                cache[key] = (free, reachable(free), gxs, gys)
            free, seen, gxs, gys = cache[key]
            if any(seen[i][j] for i, j in region):
                done = True
                break
        if done:
            continue
        # Unreachable, even side-stepping: report the pinch on the shortest way in.
        free, seen, gxs, gys = cache[(t["body"], False)]
        r = body["radius"]
        blocked = [(oid, fp) for oid, fp in scene.footprints_tagged(spec, include_items) if blocks(fp, body)]
        dist = _dist_field(free, seen)
        target_cell = min(region, key=lambda c: (dist[c[0]][c[1]], c))
        path = _path_to_door(dist, target_cell)
        pinch, owners, gap = _pinch(path, blocked, r, gxs, gys)
        if point is None and t.get("object"):
            p = (gxs[target_cell[0]], gys[target_cell[1]])
        else:
            p = point
        msg = f"{t['body']} cannot reach {_target_name(t)} from the door"
        if pinch:
            msg += f": the tightest point is about ({pinch[0]:.0f}, {pinch[1]:.0f})"
            if gap is not None:
                msg += f", a {gap:.0f} cm gap for a body {2 * r} cm wide"
            if owners:
                msg += f", between {', '.join(owners)}"
        errors.append({"rule": "walk", "object": t.get("object"), "body": t["body"],
                       "target": _target_name(t), "at": list(p) if p else None,
                       "pinch": [round(v, 1) for v in pinch] if pinch else None,
                       "blocked_by": owners, "gap_cm": round(gap, 1) if gap is not None else None,
                       "need_cm": 2 * r, "msg": msg})
    return errors


# ---------------------------------------------------------------- check_climb

def platforms(spec):
    """Every raised surface (z > 10) with its name, object, centre and spots."""
    out = []
    for s in scene.surfaces(spec):
        if s["z"] <= 10:
            continue
        if s["spots"]:
            cx = sum(p[1] for p in s["spots"]) / len(s["spots"])
            cy = sum(p[2] for p in s["spots"]) / len(s["spots"])
        else:
            cx = (s["rect"][0] + s["rect"][1]) / 2
            cy = (s["rect"][2] + s["rect"][3]) / 2
        out.append({"name": s["name"], "object": s["object"], "z": s["z"], "centre": (cx, cy),
                    "rect": s["rect"], "spots": [p[0] for p in s["spots"]]})
    return out


def _covered(plats, k, gap):
    """A platform with another platform right above its centre cannot be landed on: no room to spring up.

    This is what keeps a cat from jumping board by board up a bookshelf (boards 45 cm apart, less
    headroom than a jump needs) — the same restriction as can_jump() in character.py. A cat tree
    whose platforms are staggered avoids it.
    """
    p = plats[k]
    for r, q in enumerate(plats):
        if r == k or q["z"] <= p["z"] or q["z"] - p["z"] >= gap:
            continue
        rt = q["rect"]
        if rt[0] <= p["centre"][0] <= rt[1] and rt[2] <= p["centre"][1] <= rt[3]:
            return q["name"]
    return None


def check_climb(spec, targets=(), bodies=None, jump_far=150, include_items=True):
    """Which raised surfaces each body can reach, by jumping platform to platform from the floor.

    targets: [{"body": "cat", "spot": "spot_cat_perch1_1"}] or {"body", "object"} or {"body", "surface"}.
    A jump may rise by at most the body's jump_up and cover at most jump_far horizontally; going down
    is free.
    """
    bodies = BODIES if bodies is None else bodies
    errors = []
    plats = platforms(spec)
    starts = {}
    for t in targets:
        body = _body_of(bodies, t, errors)
        if body is None:
            continue
        name = t["body"]
        if name not in starts:
            jump_up = body.get("jump_up", 0)
            gap = body.get("height", 25) + 30
            avail = [k for k in range(len(plats)) if not _covered(plats, k, gap)]
            floor = walkable_cells(spec, body, include_items=include_items)
            reach = set()
            for k in avail:
                p = plats[k]
                if p["z"] > jump_up:
                    continue
                if any(math.hypot(p["centre"][0] - X0 - (i + 0.5) * CELL,
                                  p["centre"][1] - (j + 0.5) * CELL) <= jump_far for i, j in floor):
                    reach.add(k)
            grown = True
            while grown:
                grown = False
                for a in list(reach):
                    pa = plats[a]
                    for b in avail:
                        if b in reach:
                            continue
                        pb = plats[b]
                        if math.hypot(pa["centre"][0] - pb["centre"][0],
                                      pa["centre"][1] - pb["centre"][1]) > jump_far:
                            continue
                        if pb["z"] > pa["z"] and pb["z"] - pa["z"] > jump_up:
                            continue
                        reach.add(b)
                        grown = True
            starts[name] = (reach, jump_up)
        reach, jump_up = starts[name]
        goal = [k for k, p in enumerate(plats)
                if (t.get("surface") and p["name"] == t["surface"])
                or (t.get("object") and p["object"] == t["object"])
                or (t.get("spot") and t["spot"] in p["spots"])]
        if not goal:
            errors.append({"rule": "climb_target", "body": name, "object": t.get("object"),
                           "target": _target_name(t),
                           "msg": f"no raised surface for {_target_name(t)}"})
            continue
        if any(k in reach for k in goal):
            continue
        top = max([plats[k]["z"] for k in reach] or [0])
        target = _target_name(t)
        need = plats[goal[0]]["z"]
        gap = body.get("height", 25) + 30
        over = _covered(plats, goal[0], gap)
        if over:
            head = [p["z"] for p in plats if p["name"] == over][0] - need
            errors.append({
                "rule": "climb", "object": t.get("object"), "body": name, "target": target,
                "need_cm": need, "jump_up": jump_up, "reach_z": top, "jump_far": jump_far,
                "covered_by": over, "headroom_cm": round(head, 1), "need_headroom_cm": gap,
                "msg": f"{name} cannot stand on {target} ({need:.0f} cm): only {head:.0f} cm of "
                       f"headroom under '{over}', it needs {gap:.0f} cm to jump from there"})
            continue
        # Closest pair (reachable platform, goal platform): says where a step is missing.
        best = None
        for k in goal:
            for a in reach:
                d = math.hypot(plats[a]["centre"][0] - plats[k]["centre"][0],
                               plats[a]["centre"][1] - plats[k]["centre"][1])
                if best is None or d < best[0]:
                    best = (d, a, k)
        err = {"rule": "climb", "object": t.get("object"), "body": name, "target": target,
               "need_cm": need, "jump_up": jump_up, "reach_z": top, "jump_far": jump_far}
        if best is None:
            err["msg"] = (f"{name} cannot get off the floor onto {target} ({need:.0f} cm): "
                          f"jump_up is {jump_up} cm")
        else:
            d, a, k = best
            rise = plats[k]["z"] - plats[a]["z"]
            err["from"] = plats[a]["name"]
            err["gap_cm"] = round(d, 1)
            err["rise_cm"] = round(rise, 1)
            if rise > jump_up or top < need:
                err["msg"] = (f"{name} cannot climb to {target} ({need:.0f} cm): jump_up is "
                              f"{jump_up} cm, the highest surface it reaches is {top:.0f} cm")
            else:
                err["msg"] = (f"{name} cannot climb to {target} ({need:.0f} cm): its closest "
                              f"platform, '{plats[a]['name']}', is {d:.0f} cm away and it can "
                              f"jump {jump_far} cm")
        errors.append(err)
    return errors
