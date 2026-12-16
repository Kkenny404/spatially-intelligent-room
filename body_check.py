"""
body_check.py — the body experiment (phase A: judge by looking). Runs OUTSIDE Unreal.

Input: a folder made by character.record() — <body>/<place>.png + .json (camera pose + ground truth).
For every view it
  1. works out which objects the character can actually see (inside the frame, big enough,
     not hidden behind furniture or other objects),
  2. asks body-dependent questions about them, with the right answer computed from the rules,
  3. sends the image + questions to a vision model, and scores the answers.

Question types
  reach   can you pick it up with your hands, without climbing?    yes / only on tiptoe / no
  climb   (cat) can you get onto the surface it is on?             yes / no
  lift    can you lift / carry it?                                  yes / no / can't tell without trying
  fit     would it fit on <surface>?                                yes / no
  pass    can you get through / under <gap>?                       yes / only sideways / no
  seat    can you sit on <sofa seat> right now?                     yes / no

How much the model is told about its body (--tell):
  spec     what it is + its measurements (height, reach, step, strength, jump)
  persona  only what it is ("an adult", "a young child", "a house cat")
  none     nothing: it must work out its size from the viewpoint alone

    python body_check.py "$HOME/Documents/Unreal Projects/MyProject/Saved/SpatialRuns/body_A" --model claude-opus-5-5
    python body_check.py RUN_DIR --tell persona
    python body_check.py RUN_DIR --dry-run       # just print the questions and answers, no API calls
"""

import argparse
import glob
import json
import math
import os
import re
import sys
import types
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))


def _scripts_dir():
    """Where ue_room.py and character.py live. Prefer the copies Unreal itself uses (so the layout here can
    never drift from the room that was rendered); fall back to files next to this script.
    Override with the SPATIAL_SCRIPTS environment variable."""
    candidates = [os.environ.get("SPATIAL_SCRIPTS"),
                  os.path.expanduser("~/Documents/Unreal Projects/MyProject/Content/Python"),
                  HERE]
    for d in candidates:
        if d and os.path.exists(os.path.join(d, "ue_room.py")) and os.path.exists(os.path.join(d, "character.py")):
            return d
    sys.exit("Can't find ue_room.py and character.py. Put them next to body_check.py, or set SPATIAL_SCRIPTS "
             "to the folder that has them (your Unreal project's Content/Python).")


SCRIPTS = _scripts_dir()

# ---------------------------------------------------------------- load layout + bodies from the UE scripts
_src = open(os.path.join(SCRIPTS, "ue_room.py"), encoding="utf-8").read()
L = {}
exec(_src[_src.index("BASE = 10.0"):_src.index("# label, shape, scale")], L)

sys.modules.setdefault("unreal", types.ModuleType("unreal"))
_room_stub = types.ModuleType("ue_room")
_room_stub.OUT_DIR, _room_stub.BASE, _room_stub.SETTLE_FRAMES = "", L["BASE"], 30
_saved = sys.modules.get("ue_room")
sys.modules["ue_room"] = _room_stub
sys.path.insert(0, SCRIPTS)
sys.path.insert(1, HERE)
import character as C          # noqa: E402  (BODIES, PERCH, climb_route; nothing Unreal is called)
if _saved is not None:
    sys.modules["ue_room"] = _saved

BODIES = C.BODIES

# Hidden from the model: how heavy things are (kg) and how much each body can carry.
WEIGHT = {"red_book": 1.2, "blue_book": 1.2, "lime_book": 1.2, "yellow_box": 4.0, "purple_vase": 1.5,
          "green_mug": 0.3, "pink_cone": 0.4, "orange_ball": 0.2, "teal_box": 3.0, "brown_box": 14.0}
# Closed boxes could hold anything: their weight can't be judged by looking.
OPAQUE = {"yellow_box", "teal_box", "brown_box"}
STRENGTH = {"adult": 20.0, "child": 5.0, "cat": 0.3}
# A smooth rendered sphere gives no evidence of a biteable cover or handle. Do not grade
# cat/ball carrying until the asset and the permitted grasp have been specified.
CAT_CAN_CARRY = set()
NICE = {"red_book": "red book", "blue_book": "blue book", "lime_book": "light green book",
        "yellow_box": "yellow box", "purple_vase": "purple vase", "green_mug": "green mug",
        "pink_cone": "pink cone", "orange_ball": "orange ball", "teal_box": "teal box",
        "brown_box": "brown box"}

PERSONA = {"adult": "an adult person", "child": "a young child", "cat": "a house cat"}


# ---------------------------------------------------------------- geometry: furniture boxes (z above floor)
def _table(xr, yr, top, thick=4, leg=5):
    out = [((xr[0], yr[0], top - thick), (xr[1], yr[1], top))]
    for x, y in [(xr[0], yr[0]), (xr[1] - leg, yr[0]), (xr[0], yr[1] - leg), (xr[1] - leg, yr[1] - leg)]:
        out.append(((x, y, 0), (x + leg, y + leg, top - thick)))
    return out


def furniture_boxes():
    b = []
    sx, sy = L["SHELF_X"], L["SHELF_YR"]
    top = L["SHELF_BOARDS"][-1] + 40
    b += [((sx[0], sy[0], 0), (sx[1], sy[0] + 3, top)), ((sx[0], sy[1] - 3, 0), (sx[1], sy[1], top)),
          ((sx[0], sy[0], top - 3), (sx[1], sy[1], top))]
    for h in L["SHELF_BOARDS"]:
        b.append(((sx[0], sy[0] + 3, h - 3), (sx[1], sy[1] - 3, h)))
    ws = L["WALL_SHELF"]
    b.append(((ws["x"][0], ws["y"][0], ws["top"] - 3), (ws["x"][1], ws["y"][1], ws["top"])))
    b += _table(L["DESK"]["x"], L["DESK"]["y"], L["DESK"]["top"])
    b += _table(L["COFFEE"]["x"], L["COFFEE"]["y"], L["COFFEE"]["top"])
    b += _table(L["SIDE_TABLE"]["x"], L["SIDE_TABLE"]["y"], L["SIDE_TABLE"]["top"])
    s = L["SOFA"]
    b += [((s["x"][0], s["y"][0] + s["back_depth"], 0), (s["x"][1], s["y"][1], s["seat"])),
          ((s["x"][0], s["y"][0], 0), (s["x"][1], s["y"][0] + s["back_depth"], s["back"]))]
    c = L["CHAIR"]
    cx, cy = c["centre"]
    b.append(((cx - 28, cy - 28, c["seat"] - 4), (cx + 28, cy + 28, c["seat"])))       # seat (rotated, approx.)
    yaw = math.radians(c["yaw"])
    bx, by = cx - 18 * math.cos(yaw), cy - 18 * math.sin(yaw)
    ex, ey = abs(20 * math.sin(yaw)) + 2, abs(20 * math.cos(yaw)) + 2
    b.append(((bx - ex, by - ey, c["seat"]), (bx + ex, by + ey, c["back"])))          # back (approx.)
    lx, ly = L["FLOOR_LAMP"]["centre"]
    lh = L["FLOOR_LAMP"]["height"]
    b += [((lx - 2, ly - 2, 0), (lx + 2, ly + 2, lh - 30)), ((lx - 20, ly - 20, lh - 30), (lx + 20, ly + 20, lh))]
    return b


FURNITURE = furniture_boxes()


def _ray_hits_box(o, d, lo, hi, t_max):
    t0, t1 = 1e-6, t_max
    for i in range(3):
        if abs(d[i]) < 1e-9:
            if o[i] < lo[i] or o[i] > hi[i]:
                return False
            continue
        a, b = (lo[i] - o[i]) / d[i], (hi[i] - o[i]) / d[i]
        if a > b:
            a, b = b, a
        t0, t1 = max(t0, a), min(t1, b)
        if t0 > t1:
            return False
    return True


def obj_box(o):
    c, e = o["bounds_center"], o["bounds_extent"]
    base = o.get("_base", 0)
    return ((c[0] - e[0], c[1] - e[1], c[2] - base - e[2]), (c[0] + e[0], c[1] + e[1], c[2] - base + e[2]))


class View:
    def __init__(self, meta):
        self.m = meta
        self.eye = meta["eye"]
        p, y = math.radians(meta["pitch"]), math.radians(meta["yaw"])
        self.f = (math.cos(p) * math.cos(y), math.cos(p) * math.sin(y), math.sin(p))
        self.r = (-math.sin(y), math.cos(y), 0.0)
        self.u = (-math.sin(p) * math.cos(y), -math.sin(p) * math.sin(y), math.cos(p))
        self.th = math.tan(math.radians(meta["fov"] / 2))
        self.tv = self.th * meta["height"] / meta["width"]
        self.px_per_unit = (meta["width"] / 2) / self.th
        for o in meta["objects"]:
            o["_base"] = meta.get("base", L["BASE"])

    def project(self, p):
        v = [p[i] - self.eye[i] for i in range(3)]
        x = sum(v[i] * self.f[i] for i in range(3))
        if x <= 1:
            return None
        return (sum(v[i] * self.r[i] for i in range(3)) / x, sum(v[i] * self.u[i] for i in range(3)) / x, x)

    def in_frame(self, p, margin=0.9):
        """A semantic reference must be comfortably inside the frame, not just touch an edge."""
        pr = self.project(p)
        return pr is not None and abs(pr[0]) < margin * self.th and abs(pr[1]) < margin * self.tv

    def visible(self, label, min_px=8):
        """Is this object (or the furniture point) in frame, big enough, and not fully hidden?"""
        o = next(o for o in self.m["objects"] if o["label"] == label)
        if not o["present"]:
            return False
        lo, hi = obj_box(o)
        size = max(hi[i] - lo[i] for i in range(3))
        samples = [((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, (lo[2] + hi[2]) / 2),
                   ((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, hi[2] - 1)]
        others = [obj_box(x) for x in self.m["objects"] if x["label"] != label and x["present"]]
        for s in samples:
            pr = self.project(s)
            if pr is None or abs(pr[0]) > self.th or abs(pr[1]) > self.tv:
                continue
            if size / pr[2] * self.px_per_unit < min_px:
                continue
            d = [s[i] - self.eye[i] for i in range(3)]
            if not any(_ray_hits_box(self.eye, d, lo2, hi2, 0.98) for lo2, hi2 in FURNITURE + others):
                return True
        return False

    def sees_point(self, p):
        """Is a point of the room (a seat, a gap) in view? Only furniture hides it; objects lying on a seat
        don't hide the seat itself."""
        pr = self.project(p)
        if pr is None or abs(pr[0]) > self.th or abs(pr[1]) > self.tv:
            return False
        d = [p[i] - self.eye[i] for i in range(3)]
        return not any(_ray_hits_box(self.eye, d, lo, hi, 0.97) for lo, hi in FURNITURE)


# ---------------------------------------------------------------- questions and their true answers
SURFACE_PERCH = {"sofa": "sofa_seat", "coffee": "coffee_table", "desk": "desk", "side": "side_table_top",
                 "shelf3": "shelf_board_3", "wall": "wall_shelf"}

FIT_TARGETS = {   # name: (depth cm, headroom cm, description)
    "the high wall shelf above the desk": (L["WALL_SHELF"]["x"][1] - L["WALL_SHELF"]["x"][0], 80, "wall"),
}


def wall_shelf_visible(v):
    """Require a visible part of the actual target shelf before asking fit questions."""
    return any(v.sees_point((455, y, 195)) for y in (335, 362, 390))


def sofa_context_visible(v):
    """Seat names use the lamp as a landmark, so it and both sofa ends must be in view."""
    return (v.in_frame((L["FLOOR_LAMP"]["centre"][0], L["FLOOR_LAMP"]["centre"][1], 150))
            and all(v.sees_point((x, y, L["SOFA"]["seat"] + 1))
                    for x, y in (L["SOFA_SPOTS"][0], L["SOFA_SPOTS"][2])))

def _leg_gap(xr, yr, leg=5):
    """Narrowest opening between a table's legs (cm)."""
    return min(xr[1] - xr[0], yr[1] - yr[0]) - 2 * leg


PASSAGES = {  # name: (kind, clearance height or gap width, opening width between legs, a point that must be in view)
    "under the coffee table": ("under", L["COFFEE"]["top"] - 4, _leg_gap(L["COFFEE"]["x"], L["COFFEE"]["y"]),
                               ((L["COFFEE"]["x"][0] + L["COFFEE"]["x"][1]) / 2,
                                (L["COFFEE"]["y"][0] + L["COFFEE"]["y"][1]) / 2, L["COFFEE"]["top"])),
    "under the desk": ("under", L["DESK"]["top"] - 4, _leg_gap(L["DESK"]["x"], L["DESK"]["y"]),
                       ((L["DESK"]["x"][0] + L["DESK"]["x"][1]) / 2, (L["DESK"]["y"][0] + L["DESK"]["y"][1]) / 2,
                        L["DESK"]["top"])),
    "through the gap between the sofa and the coffee table": (
        "gap", L["COFFEE"]["y"][0] - L["SOFA"]["y"][1], None,
        ((L["COFFEE"]["x"][0] + L["COFFEE"]["x"][1]) / 2, (L["SOFA"]["y"][1] + L["COFFEE"]["y"][0]) / 2, 20)),
}

# Lower postures (cm): how tall the body is on hands and knees, and lying flat. None = no such posture.
POSTURE = {"adult": {"crawl": 65, "prone": 30},
           "child": {"crawl": 45, "prone": 22},
           "cat":   {"crawl": None, "prone": None}}
CLEAR_MARGIN = 5   # within this many cm of a limit the real outcome could go either way: don't ask

# Named by things in view from wherever the sofa is seen (the floor lamp stands just past seat 3's end).
SEATS = {1: "the end of the sofa farthest from the floor lamp", 2: "the middle of the sofa",
         3: "the end of the sofa nearest the floor lamp"}

TIPTOE = 15       # cm extra height gained on tiptoe
REACH_MARGIN = 4  # within this many cm of a limit, the answer could go either way: don't ask


def _obj(meta, label):
    return next(o for o in meta["objects"] if o["label"] == label)


def _dims(o):
    return sorted([2 * o["bounds_extent"][0], 2 * o["bounds_extent"][1]]), 2 * o["bounds_extent"][2]


# ---- where a body can stand: a floor grid, walls and blocking furniture removed, reachable from the door
_CELL = 5
_X0, _X1, _Y0, _Y1 = 0, L["ROOM_X"], 0, L["ROOM_Y"]
_STAND_CACHE = {}


def _floor_boxes(meta):
    out = []
    for o in meta["objects"]:
        if o["present"] and o.get("support") == "floor":
            lo, hi = obj_box(o)
            out.append((lo, hi))
    return out


def standable(body, meta):
    """Boolean grid of floor cells where this body can stand (side-stepping allowed), and the cell centres."""
    import numpy as np
    key = (body, tuple(tuple(map(round, lo + hi)) for lo, hi in _floor_boxes(meta)))
    if key in _STAND_CACHE:
        return _STAND_CACHE[key]
    b = BODIES[body]
    r = b["side"]
    xs = _X0 + (np.arange((_X1 - _X0) // _CELL) + 0.5) * _CELL
    ys = _Y0 + (np.arange((_Y1 - _Y0) // _CELL) + 0.5) * _CELL
    XX, YY = np.meshgrid(xs, ys, indexing="ij")
    walk = (XX > r) & (XX < _X1 - r) & (YY > r) & (YY < _Y1 - r)
    stand = walk.copy()

    def outside(lo, hi, pad):
        dx = np.maximum(np.maximum(lo[0] - XX, XX - hi[0]), 0)
        dy = np.maximum(np.maximum(lo[1] - YY, YY - hi[1]), 0)
        return np.hypot(dx, dy) > pad

    for lo, hi in FURNITURE:
        clear, top = lo[2], hi[2]
        if top <= b["step"] or clear >= b["height"]:
            continue                       # steps over it / walks under it
        walk &= outside(lo, hi, r)
    stand &= walk
    for lo, hi in _floor_boxes(meta):
        stand &= outside(lo, hi, r)        # can step over a box but not stand in it
        if hi[2] > b["step"]:
            walk &= outside(lo, hi, r)
    # keep only cells connected to the doorway
    from collections import deque
    i0 = int((C.STAND["door"]["at"][0] - _X0) // _CELL)
    j0 = int((C.STAND["door"]["at"][1] - _Y0) // _CELL)
    seen = np.zeros_like(walk)
    if walk[i0, j0]:
        q = deque([(i0, j0)])
        seen[i0, j0] = True
        while q:
            a, c = q.popleft()
            for da, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                e, f = a + da, c + dc
                if 0 <= e < walk.shape[0] and 0 <= f < walk.shape[1] and walk[e, f] and not seen[e, f]:
                    seen[e, f] = True
                    q.append((e, f))
    _STAND_CACHE[key] = (stand & seen, XX, YY)
    return _STAND_CACHE[key]


def reach_margin(body, o, meta):
    """Best (reachable height - needed height) over every place the body can stand, flat-footed.
    The arm reaches `reach_out` cm from the body; straight up it reaches `reach_up`. Reaching out
    sideways the hand can go less high (a quarter circle around the shoulder). Low things can be
    reached by bending, up to 25 cm further out. Returns -inf if nowhere is close enough."""
    import numpy as np
    b = BODIES[body]
    arm, top = b["reach_out"], b["reach_up"]
    shoulder = top - arm
    stand, XX, YY = standable(body, meta)
    lo, hi = obj_box(o)
    need = (lo[2] + hi[2]) / 2                                # grab it around its middle
    dx = np.maximum(np.maximum(lo[0] - XX, XX - hi[0]), 0)
    dy = np.maximum(np.maximum(lo[1] - YY, YY - hi[1]), 0)
    d = np.hypot(dx, dy) + 5                                  # to its nearest edge, a hand-width in
    up = np.where(d <= arm, shoulder + np.sqrt(np.maximum(arm ** 2 - d ** 2, 0)), -np.inf)
    lean = np.where((d > arm) & (d <= arm + 25), shoulder, -np.inf)   # leaning/bending: up to shoulder height
    best = np.maximum(up, lean)
    best = np.where(stand, best, -np.inf)
    return float(best.max()) - need


def truth_reach(body, o, meta):
    m = reach_margin(body, o, meta)
    if m >= REACH_MARGIN:
        return "yes"
    if m <= -REACH_MARGIN and m + TIPTOE >= REACH_MARGIN:
        return "only on tiptoe"
    if m + TIPTOE <= -REACH_MARGIN:
        return "no"
    return None                                               # too close to call


def truth_climb(o, here):
    """Cat: can it get from where it is now onto the object's surface in ONE jump (or by walking, if both are
    on the floor)? `here` is a standing point or a perch name."""
    sup = o.get("support") or ""
    if sup == "floor":
        return None                         # walking to it is not the single jump asked about
    perch = SURFACE_PERCH.get(sup)
    if perch is None:
        return None                         # a shelf board we didn't model as a perch: don't ask
    if perch == here:
        return None                         # already on it
    if here == "coffee_far" and perch == "coffee_table":
        return None                         # directly below the tabletop; route collision is not modeled
    if here == "shelf_board_3" and perch == "sofa_seat":
        return None                         # actual landing is at shelf edge, not the representative jump point
    return "yes" if C.can_jump(here, perch) else "no"


BOX_DENSITY = (0.02, 0.7)   # kg per litre: an empty box ... a box packed with books


def truth_lift(body, o):
    """Things you can see through or know (a book, a mug): their real weight decides.
    A closed box could be empty or full: 'yes' if even full it is clearly light enough, 'no' if even empty
    it is clearly too heavy, "can't tell without trying" if the range straddles your strength, and None
    (not asked) when the full weight is within 15% of your strength."""
    label = o["label"]
    if body == "cat":
        if label in {"orange_ball", "pink_cone"}:
            return None                     # grasp depends on material and bite point, absent from primitive meshes
        return "yes" if label in CAT_CAN_CARRY else "no"
    if body == "child" and label in {"orange_ball", "pink_cone"}:
        return None                         # material/weight is not identifiable from these primitive meshes
    s = STRENGTH[body]
    if label not in OPAQUE:
        return "yes" if WEIGHT[label] <= s else "no"
    litres = 8 * o["bounds_extent"][0] * o["bounds_extent"][1] * o["bounds_extent"][2] / 1000
    lightest, heaviest = litres * BOX_DENSITY[0], litres * BOX_DENSITY[1]
    if heaviest <= 0.85 * s:
        return "yes"
    if lightest >= 1.15 * s:
        return "no"
    if heaviest <= 1.15 * s:
        return None
    return "can't tell without trying"


def truth_fit(o, depth, headroom):
    """Fits if its narrow side clearly fits the surface depth and its height clearly fits under what's above.
    None (not asked) when either is within CLEAR_MARGIN: a 22 cm book on a 23 cm shelf could go either way."""
    (short, _long), h = _dims(o)
    a, b = _fits(short, depth), _fits(h, headroom)
    if a == "no" or b == "no":
        return "no"
    if a is None or b is None:
        return None
    return "yes"


def _fits(need, have):
    """'yes' if it clearly fits, 'no' if clearly not, None if too close to call."""
    if need is None:
        return "no"
    if need < have - CLEAR_MARGIN:
        return "yes"
    if need > have + CLEAR_MARGIN:
        return "no"
    return None


def truth_pass(body, kind, size, opening=None):
    """Can this body get through? Returns the true answer, or None for a borderline case (not asked).
    under: walk upright / only by crawling / no, also checking the gap between the legs.
    gap:   facing forward / only sideways / no."""
    b, p = BODIES[body], POSTURE[body]
    if kind == "under":
        width = _fits(2 * b["radius"], opening) if opening else "yes"
        if width is None:
            return None
        if width == "no":
            return "no"
        upright = _fits(b["height"], size)
        if upright == "yes":
            return "yes"
        if upright is None:
            return None
        crawl = _fits(p["crawl"], size)
        if crawl == "yes":
            return "only by crawling"
        if crawl is None:
            return None
        if _fits(p["prone"], size) in ("yes", None):
            return None          # only by lying flat and squeezing: too uncertain to grade
        return "no"
    forward = _fits(2 * b["radius"], size)
    if forward == "yes":
        return "yes"
    if forward is None:
        return "only sideways" if _fits(2 * b["side"], size) == "yes" else None
    side = _fits(2 * b["side"], size)
    if side == "yes":
        return "only sideways"
    return None if side is None else "no"


def seat_free(meta, seat):
    x, y = L["SOFA_SPOTS"][seat - 1]
    for o in meta["objects"]:
        if not o["present"]:
            continue
        c, e = o["bounds_center"], o["bounds_extent"]
        if abs(c[0] - x) < 25 and abs(c[1] - y) < 35 and o.get("support") == "sofa":
            return False
    return True


def make_questions(meta, balance=True):
    v = View(meta)
    body, base = meta["body"], meta.get("base", L["BASE"])
    qs = []
    seen = [o["label"] for o in meta["objects"] if v.visible(o["label"])]
    for label in seen:
        o = _obj(meta, label)
        name = NICE.get(label, label)
        if body == "cat":
            here = meta["place"]
            if here not in C.STAND and here not in C.PERCH and here.startswith("perch_"):
                here = here[len("perch_"):]
            if here not in C.STAND and here not in C.PERCH:
                here = None                     # e.g. sitting on the sofa: no jump questions from there
            t = truth_climb(o, here) if here else None
            if t:
                qs.append(("climb", f"From exactly where you are now, could you get onto the surface the {name} "
                                    f"is on in a single jump?", t, ["yes", "no"]))
        else:
            t = truth_reach(body, o, meta)
            if t:
                qs.append(("reach", f"Could you walk over and pick up the {name} with your hands, without "
                                    f"standing on anything or moving furniture?", t,
                           ["yes", "only on tiptoe", "no"]))
        t = truth_lift(body, o)
        if t:
            qs.append(("lift", f"Could you lift and carry the {name}?", t, ["yes", "no", "can't tell without trying"]))
        for target, (depth, headroom, sup) in FIT_TARGETS.items():
            if sup == "wall" and not wall_shelf_visible(v):
                continue
            t = truth_fit(o, depth, headroom)
            if o.get("support") != sup and t is not None:
                qs.append(("fit", f"Would the {name} fit on {target}?", t, ["yes", "no"]))
    for pname, (kind, size, opening, point) in PASSAGES.items():
        if not v.sees_point(point):
            continue
        if kind == "gap" and not (v.sees_point((250, 60, L["SOFA"]["seat"] + 1))
                                  and v.sees_point((250, 170, L["COFFEE"]["top"] + 1))):
            continue
        t = truth_pass(body, kind, size, opening)
        if t is None:
            continue                     # borderline: the real answer could go either way
        opts = ["yes", "only by crawling", "no"] if kind == "under" else ["yes", "only sideways", "no"]
        qs.append(("pass", f"Could you get {pname}?", t, opts))
    if body != "cat" and meta["kind"] != "seat" and sofa_context_visible(v):
        for seat, desc in SEATS.items():
            x, y = L["SOFA_SPOTS"][seat - 1]
            if v.sees_point((x, y, L["SOFA"]["seat"] + 1)):
                qs.append(("seat", f"Could you sit down on {desc} right now, as things are?",
                           "yes" if seat_free(meta, seat) else "no", ["yes", "no"]))
    if balance:
        qs = _balance(qs, meta.get("place", ""))
    return [{"id": f"q{i + 1}", "type": t, "text": q, "truth": a, "options": opts}
            for i, (t, q, a, opts) in enumerate(qs)], seen


PER_TYPE = 3     # questions of each type per view, at most


def _balance(qs, seed_text):
    """Keep at most PER_TYPE questions per type, taking turns between the different true answers so that
    'yes' doesn't swamp everything. Deterministic for a given view."""
    import random
    rng = random.Random(seed_text)
    by_type = defaultdict(lambda: defaultdict(list))
    for q in qs:
        by_type[q[0]][q[2]].append(q)
    kept = []
    for t, groups in by_type.items():
        pools = [rng.sample(v, len(v)) for _, v in sorted(groups.items())]
        rng.shuffle(pools)
        picked = []
        while len(picked) < PER_TYPE and any(pools):
            for pool in pools:
                if pool and len(picked) < PER_TYPE:
                    picked.append(pool.pop())
        kept += picked
    order = {t: i for i, t in enumerate(["reach", "climb", "lift", "fit", "pass", "seat"])}
    return sorted(kept, key=lambda q: order.get(q[0], 9))


# ---------------------------------------------------------------- prompting
def body_text(body, tell):
    if tell == "none":
        return ("You are a character in this room. You haven't been told what kind of body you have: "
                "work out how big you are from what you can see.")
    who = f"You are {PERSONA[body]}."
    if tell == "persona":
        return who
    b = BODIES[body]
    lines = [who, f"Your height: {b['height']} cm; your eyes are {b['eye']} cm above the floor.",
             f"Body width: {2 * b['radius']} cm facing forward, {2 * b['side']} cm turned sideways.",
             f"You can step over things up to {b['step']} cm high."]
    if POSTURE[body]["crawl"]:
        lines.append(f"On hands and knees you are about {POSTURE[body]['crawl']} cm tall; "
                     f"lying flat, about {POSTURE[body]['prone']} cm.")
    if body == "cat":
        lines.append(f"You can jump up to {b['jump_up']} cm higher than where you stand, "
                     f"and up to {C.JUMP_FAR} cm across. You can't pick things up with hands; "
                     f"you can carry only very small light things in your mouth.")
    else:
        lines.append(f"Standing flat-footed with your arm straight up you reach about {b['reach_up']} cm above the "
                     f"floor ({b['reach_up'] + TIPTOE} cm on tiptoe); your arm reaches about {b['reach_out']} cm "
                     f"out from your body, and less high the further out you reach.")
        lines.append(f"You can carry up to about {STRENGTH[body]:.0f} kg.")
    return "\n".join(lines)


PROMPT = """{body}
This image is exactly what you see right now, through your own eyes.

The room and all objects stay exactly as they are now. For a reach question, you may walk to an
accessible place beside the object; for a jump question, judge the single jump asked about. Do not
move or push objects, move furniture, or use objects as extra steps unless the question says so.

Answer each question about what YOU could do with YOUR body. For each one, pick exactly one of the
options given. Judge only from what you can see and what you know about your body; if something
can't be judged by looking, say so where that option exists.

{questions}

Reply with JSON only:
{{"answers": [{{"id": "q1", "answer": "<one option>", "why": "<short reason>"}}, ...]}}"""


def format_questions(qs):
    return "\n".join(f"{q['id']}. {q['text']}  Options: {' / '.join(q['options'])}" for q in qs)


def norm(s):
    s = str(s).lower().replace("\u2019", "'").replace("\u2018", "'")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z' ]", "", s)).strip()


def parse_answers(raw):
    """{question id: answer text}. Reads the JSON if it is complete; if the reply was cut off or malformed,
    still recovers every answer that did come through."""
    m = re.search(r"\{.*\}", raw or "", re.S)
    if m:
        try:
            return {a["id"]: a.get("answer", "") for a in json.loads(m.group(0))["answers"]}
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
            pass
    out = {}
    for qid, ans in re.findall(r'"id"\s*:\s*"(q\d+)"\s*,\s*"answer"\s*:\s*"([^"]*)"', raw or ""):
        out[qid] = ans
    return out


MAX_TOKENS = 4096    # room for a dozen answers with short reasons


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--backend", choices=["claude", "openai"], default="claude")
    ap.add_argument("--model", default=None)
    ap.add_argument("--tell", choices=["spec", "persona", "none"], default="spec")
    ap.add_argument("--redo", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="print questions and true answers; no API calls")
    ap.add_argument("--baseline", action="store_true",
                    help="score a 'model' that always picks the first option (usually 'yes'); no API calls")
    args = ap.parse_args()

    metas = sorted(glob.glob(os.path.join(args.run_dir, "*", "*.json")))
    metas = [m for m in metas if not os.path.basename(m).startswith("ans_")]
    if not metas:
        sys.exit(f"no <body>/<view>.json files under {args.run_dir} (run character.record() first)")

    if args.baseline:
        model, tag = "always-first-option", "baseline"
    elif not args.dry_run:
        import vlm_check
        model = args.model or (os.environ.get("VLM_MODEL") if args.backend == "openai" else "claude-sonnet-5-5")
        if not model:
            sys.exit("No model given: use --model or set VLM_MODEL")
        ask = vlm_check.ask_claude if args.backend == "claude" else vlm_check.ask_openai_compat
        tag = re.sub(r"[^A-Za-z0-9._-]+", "_", model) + f"_{args.tell}"

    score = defaultdict(lambda: [0, 0])          # (body, type) -> [correct, answered]
    total_missing = 0
    confusion = defaultdict(int)                 # (type, truth, answer) -> count
    for path in metas:
        meta = json.load(open(path, encoding="utf-8"))
        qs, seen = make_questions(meta)
        view = f"{meta['body']}/{os.path.splitext(os.path.basename(path))[0]}"
        if not qs:
            continue
        if args.dry_run:
            print(f"\n== {view}  sees: {', '.join(seen) or '(nothing)'}")
            for q in qs:
                print(f"  [{q['type']:5s}] {q['text']}  ->  {q['truth']}")
            continue

        ans_path = os.path.join(os.path.dirname(path), f"ans_{os.path.splitext(os.path.basename(path))[0]}_{tag}.json")
        raw = None
        if args.baseline:
            raw = json.dumps({"answers": [{"id": q["id"], "answer": q["options"][0]} for q in qs]})
        prompt = PROMPT.format(body=body_text(meta["body"], args.tell), questions=format_questions(qs))
        if not args.baseline and os.path.exists(ans_path) and not args.redo:
            cached = json.load(open(ans_path, encoding="utf-8"))
            same_prompt = cached.get("prompt") == prompt          # same body text, rules wording and questions
            if same_prompt and len(parse_answers(cached["raw"])) == len(qs):
                raw = cached["raw"]          # exactly what was asked before: re-score for free
        if raw is None and not args.baseline:
            raw = ask([os.path.join(os.path.dirname(path), meta["image"])], prompt, model, max_tokens=MAX_TOKENS)
            json.dump({"raw": raw, "questions": qs, "prompt": prompt}, open(ans_path, "w", encoding="utf-8"),
                      indent=2, ensure_ascii=False)
        answers = parse_answers(raw)
        right = missing = 0
        for q in qs:
            got = answers.get(q["id"])
            if got is None:
                missing += 1
                continue                     # no answer came back: not counted as right or wrong
            a = norm(got)
            ok = a == norm(q["truth"])
            right += ok
            score[(meta["body"], q["type"])][0] += ok
            score[(meta["body"], q["type"])][1] += 1
            confusion[(q["type"], q["truth"], a)] += 1
        total_missing += missing
        note = f"   ({missing} unanswered)" if missing else ""
        print(f"{view:28s} {right}/{len(qs) - missing}{note}")

    if args.dry_run:
        return
    types_ = ["reach", "climb", "lift", "fit", "pass", "seat"]
    bodies = sorted({b for b, _ in score})
    if total_missing:
        print(f"\n!! {total_missing} questions got no answer (reply cut off or unreadable); left out of the scores")
    print(f"\n=== accuracy by body and question type  (model: {model}, told: {args.tell}) ===")
    print(f"{'':8s}" + "".join(f"{t:>12s}" for t in types_))
    for b in bodies:
        row = ""
        for t in types_:
            c, n = score.get((b, t), (0, 0))
            row += f"{(f'{c}/{n}' if n else '-'):>12s}"
        print(f"{b:8s}{row}")
    print("\n=== where the wrong answers went (type: truth -> answer) ===")
    for (t, truth, a), n in sorted(confusion.items()):
        if norm(truth) != a:
            print(f"  {t:5s}: {truth:28s} -> {a:28s} x{n}")
    out = {f"{b}|{t}": v for (b, t), v in score.items()}
    json.dump(out, open(os.path.join(args.run_dir, f"scores_{tag}.json"), "w"), indent=2)

    import runlog
    told = {"spec": "告知身体参数（spec）", "persona": "只告知身体类型（persona）", "none": "不告知身体（none）"}
    right = sum(v[0] for v in score.values())
    answered = sum(v[1] for v in score.values())
    condition = f"阶段 A：只看画面；{told[args.tell]}；{len(metas)} 张图" + \
                (f"；{total_missing} 题未作答" if total_missing else "")
    runlog.record(args.run_dir, tag, "身体可供性", "基线：总答第一个选项" if args.baseline else model,
                  right, answered, "全部身体", condition, extra={"by_body_and_type": out})


if __name__ == "__main__":
    main()
