"""
registry.py — furniture types for the Room Spec (standard library only).

Every type turns one spec object into:
    parts(o)       boxes / basic shapes UE builds: {"label", "shape", "centre", "scale", "mat", "rgb", "yaw"}
                   (centre z is above the room floor; the UE layer adds BASE). Labels follow ue_room.py:
                   "{id}_{part}", or just "{id}" for one-piece things (rug, wall_shelf, items).
    footprints(o)  what stands on the floor, in walkmap.py's format:
                   ("rect", x0, x1, y0, y1, clear, top) or ("circle", cx, cy, r, clear, top)
                   (clear = free space underneath, top = highest point)
    surfaces(o)    where things can rest: {"name", "object", "z", "rect", "poly", "spots": [(label, x, y, z)]}
                   Spot labels keep the "spot_<surface>_<suffix>" form that snapshot(), body_check
                   and character.PERCH rely on.

A spec object:
    {"id": "desk", "type": "desk", "pos": [x, y], "z": 0, "yaw": 0, "size": [along local x, along local y, height],
     "style": {"main": "wood"}, "params": {...}, "role": "...", "capabilities": [...], "keep": false}
Local x is the object's forward direction, local y its right (same as _rot_part in ue_room.py).
Style slots are a palette name (PALETTE) or an [r, g, b] list.

Furniture that is rotated by something other than a multiple of 90 degrees gets a circle footprint
around each rectangle (conservative), the same simplification walkmap.py already uses for the chair.
"""
import math

from . import geometry as g

# name -> (UE material asset name, rgb). The first nine are the ones ue_room.build_room() makes.
PALETTE = {
    "wall": ("M_Wall", (0.75, 0.72, 0.66)),
    "floor": ("M_Floor", (0.35, 0.25, 0.18)),
    "wood": ("M_Wood", (0.22, 0.13, 0.07)),
    "light_wood": ("M_LightWood", (0.45, 0.30, 0.17)),
    "sofa": ("M_Sofa", (0.25, 0.30, 0.40)),
    "cushion": ("M_Cushion", (0.38, 0.43, 0.52)),
    "rug": ("M_Rug", (0.62, 0.52, 0.38)),
    "lamp_shade": ("M_LampShade", (0.90, 0.78, 0.40)),
    "metal": ("M_Metal", (0.15, 0.15, 0.15)),
    # added for the edit demo
    "warm_fabric": ("M_WarmFabric", (0.55, 0.25, 0.15)),
    "wool": ("M_Wool", (0.80, 0.76, 0.68)),
    "white": ("M_White", (0.85, 0.85, 0.82)),
    "sisal": ("M_Sisal", (0.70, 0.60, 0.42)),
    "leaf": ("M_Leaf", (0.15, 0.45, 0.15)),
    "terracotta": ("M_Terracotta", (0.65, 0.30, 0.18)),
}


def material(o, slot):
    """(asset name, rgb) for a style slot of an object."""
    v = o.get("style", {}).get(slot)
    if v is None:
        v = TYPES[o["type"]].style[slot]
    if isinstance(v, str):
        name, rgb = PALETTE[v]
        return name, list(rgb)
    name = f"M_{o['id']}" if o["type"] == "item" else f"M_{o['id']}_{slot}"
    return name, list(v)


class Furniture:
    """Base type. Subclasses describe their parts in the object's local frame."""
    name = ""
    mount = "floor"          # floor / wall / surface (resting on another object's surface)
    size = (50, 50, 50)      # default size
    size_min = (10, 10, 2)
    size_max = (300, 300, 260)
    style = {"main": "wood"}
    params = {}
    role = ""
    capabilities = []
    summary = ""             # one line for the planner prompt
    can_also = []            # extra uses a "repurpose" op may give it (reuse before adding)

    # ---------------------------------------------------------------- helpers
    def _frame(self, o):
        return o["pos"], o.get("yaw", 0), o.get("z", 0), o["size"]

    def _box(self, o, label, lo, hi, slot="main", yaw_extra=0):
        """A cube part from local corner lo to hi (x, y, z above the object's z)."""
        pos, yaw, z0, _ = self._frame(o)
        cl = ((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2)
        cx, cy = g.to_world(pos, yaw, cl)
        name, rgb = material(o, slot)
        return {"label": label, "shape": "cube", "centre": [cx, cy, z0 + (lo[2] + hi[2]) / 2],
                "scale": [(hi[0] - lo[0]) / 100.0, (hi[1] - lo[1]) / 100.0, (hi[2] - lo[2]) / 100.0],
                "mat": name, "rgb": rgb, "yaw": yaw + yaw_extra}

    def _mesh(self, o, label, shape, local_xy, zc, scale, slot="main"):
        pos, yaw, z0, _ = self._frame(o)
        cx, cy = g.to_world(pos, yaw, local_xy)
        name, rgb = material(o, slot)
        return {"label": label, "shape": shape, "centre": [cx, cy, z0 + zc], "scale": list(scale),
                "mat": name, "rgb": rgb, "yaw": yaw}

    def _fp(self, o, lx0, lx1, ly0, ly1, clear, top):
        """Footprint of a local rectangle (heights relative to the object's z)."""
        pos, yaw, z0, _ = self._frame(o)
        clear, top = z0 + clear, z0 + top
        if g.axis_aligned(yaw):
            x0, x1, y0, y1 = g.rect_world(pos, yaw, lx0, lx1, ly0, ly1)
            return ("rect", x0, x1, y0, y1, clear, top)
        cx, cy = g.to_world(pos, yaw, ((lx0 + lx1) / 2, (ly0 + ly1) / 2))
        return ("circle", cx, cy, math.hypot(lx1 - lx0, ly1 - ly0) / 2, clear, top)

    def _surface(self, o, name, z, lx0, lx1, ly0, ly1, spots=()):
        """spots: (label, local x, local y)."""
        pos, yaw, z0, _ = self._frame(o)
        out = []
        for label, lx, ly in spots:
            x, y = g.to_world(pos, yaw, (lx, ly))
            out.append((label, x, y, z0 + z))
        return {"name": name, "object": o["id"], "z": z0 + z,
                "rect": list(g.rect_world(pos, yaw, lx0, lx1, ly0, ly1)),
                "poly": g.corners(pos, yaw, lx0, lx1, ly0, ly1), "spots": out}

    def _half(self, o):
        return o["size"][0] / 2, o["size"][1] / 2

    def param(self, o, key):
        return o.get("params", {}).get(key, self.params.get(key))

    def spot_name(self, o):
        return self.param(o, "spot_name") or o["id"]

    # ---------------------------------------------------------------- interface
    def parts(self, o):
        hx, hy = self._half(o)
        return [self._box(o, o["id"], (-hx, -hy, 0), (hx, hy, o["size"][2]))]

    def footprints(self, o):
        hx, hy = self._half(o)
        return [self._fp(o, -hx, hx, -hy, hy, 0, o["size"][2])]

    def surfaces(self, o):
        return []

    def outline(self, o):
        """The object's outline on the floor plan (room corners)."""
        pos, yaw, _, _ = self._frame(o)
        hx, hy = self._half(o)
        return g.corners(pos, yaw, -hx, hx, -hy, hy)

    def new(self, oid, pos, yaw=0, z=0, size=None, **extra):
        """A fresh spec object of this type with default size, style, role and capabilities."""
        o = {"id": oid, "type": self.name, "pos": list(pos), "z": z, "yaw": yaw,
             "size": list(size or self.size), "style": dict(self.style), "params": {},
             "role": self.role, "capabilities": list(self.capabilities), "keep": False}
        o.update(extra)
        return o


# =========================================================================== existing v3 types

class TallShelf(Furniture):
    name = "tall_shelf"
    size = (35, 180, 255)
    params = {"boards": [35, 80, 125, 170, 215], "spot_y": [-60, 0, 60], "thick": 3}
    role = "bookshelf"
    capabilities = ["storage", "place_items", "cat_perch"]
    summary = "tall bookshelf against a wall; boards at params.boards heights, 3 item spots per board"

    def parts(self, o):
        hx, hy = self._half(o)
        h, t, i = o["size"][2], self.param(o, "thick"), o["id"]
        out = [self._box(o, f"{i}_side_l", (-hx, -hy, 0), (hx, -hy + t, h)),
               self._box(o, f"{i}_side_r", (-hx, hy - t, 0), (hx, hy, h)),
               self._box(o, f"{i}_cap", (-hx, -hy, h - t), (hx, hy, h))]
        for k, b in enumerate(self.param(o, "boards"), start=1):
            out.append(self._box(o, f"{i}_board_{k}", (-hx, -hy + t, b - t), (hx, hy - t, b)))
        return out

    def surfaces(self, o):
        hx, hy = self._half(o)
        t, n = self.param(o, "thick"), self.spot_name(o)
        out = []
        for k, b in enumerate(self.param(o, "boards"), start=1):
            spots = [(f"spot_{n}{k}_{s}", 0, y) for y, s in zip(self.param(o, "spot_y"), "abc")]
            out.append(self._surface(o, f"{n}{k}", b, -hx, hx, -hy + t, hy - t, spots))
        out.append(self._surface(o, f"{n}_top", o["size"][2], -hx, hx, -hy, hy))
        return out


class LowShelf(TallShelf):
    name = "low_shelf"
    size = (35, 120, 90)
    params = {"boards": [30, 60], "spot_y": [-35, 35], "thick": 3}
    style = {"main": "light_wood"}
    role = "low shelf"
    capabilities = ["storage", "place_items", "divider", "cat_perch"]
    can_also = ["cat_step", "side_table"]
    summary = "waist-high open shelf; can stand free in the room as a divider; items on boards and on top"

    def surfaces(self, o):
        out = TallShelf.surfaces(self, o)
        hx, hy = self._half(o)
        n = self.spot_name(o)
        top = [(f"spot_{n}top_{s}", 0, y) for y, s in zip(self.param(o, "spot_y"), "abc")]
        out[-1] = self._surface(o, f"{n}top", o["size"][2], -hx, hx, -hy, hy, top)
        return out


class WallShelf(Furniture):
    name = "wall_shelf"
    mount = "wall"
    size = (23, 105, 3)
    params = {"spot_y": [-27.5, 27.5]}
    role = "floating shelf"
    capabilities = ["place_items", "display", "cat_perch"]
    summary = "floating board fixed to a wall; z = height of its underside"

    def surfaces(self, o):
        hx, hy = self._half(o)
        n = self.spot_name(o)
        spots = [(f"spot_{n}_{s}", 0, y) for y, s in zip(self.param(o, "spot_y"), "abc")]
        return [self._surface(o, n, o["size"][2], -hx, hx, -hy, hy, spots)]


class Table(Furniture):
    """Top board plus four legs (desk, coffee table, side table, stool)."""
    name = "desk"
    size = (117, 70, 75)
    params = {"thick": 4, "leg": 5, "spots": [[-33.5, 5], [6.5, 5], [41.5, 5]]}
    role = "desk"
    capabilities = ["work_surface", "place_items", "cat_perch"]
    summary = "desk (top + 4 legs), item spots on top"

    def _legs(self, o):
        hx, hy = self._half(o)
        leg = self.param(o, "leg")
        return [(-hx, -hy), (hx - leg, -hy), (-hx, hy - leg), (hx - leg, hy - leg)]

    def parts(self, o):
        hx, hy = self._half(o)
        h, t, leg, i = o["size"][2], self.param(o, "thick"), self.param(o, "leg"), o["id"]
        out = [self._box(o, f"{i}_top", (-hx, -hy, h - t), (hx, hy, h))]
        for k, (x, y) in enumerate(self._legs(o), start=1):
            out.append(self._box(o, f"{i}_leg_{k}", (x, y, 0), (x + leg, y + leg, h - t)))
        return out

    def footprints(self, o):
        hx, hy = self._half(o)
        h, t, leg = o["size"][2], self.param(o, "thick"), self.param(o, "leg")
        out = [self._fp(o, -hx, hx, -hy, hy, h - t, h)]
        for x, y in self._legs(o):
            out.append(self._fp(o, x, x + leg, y, y + leg, 0, h))
        return out

    def surfaces(self, o):
        hx, hy = self._half(o)
        n = self.spot_name(o)
        spots = [(f"spot_{n}_{k}", x, y) for k, (x, y) in enumerate(self.param(o, "spots") or [], start=1)]
        return [self._surface(o, n, o["size"][2], -hx, hx, -hy, hy, spots)]


class CoffeeTable(Table):
    name = "coffee_table"
    size = (90, 60, 45)
    params = {"thick": 4, "leg": 5, "spots": [[-20, 0], [20, 0]]}
    style = {"main": "light_wood"}
    role = "coffee table"
    capabilities = ["place_items", "cat_perch"]
    can_also = ["cat_step"]
    summary = "low table (top + 4 legs); a cat walks underneath"


class SideTable(Table):
    name = "side_table"
    size = (45, 45, 55)
    params = {"thick": 4, "leg": 5, "spots": [[-0.5, -0.5]]}
    role = "side table"
    capabilities = ["place_items", "cat_perch"]
    can_also = ["plant_stand", "cat_step"]
    summary = "small table (top + 4 legs), one item spot"


class Stool(Table):
    name = "stool"
    size = (35, 35, 45)
    params = {"thick": 4, "leg": 4, "spots": [[0, 0]]}
    style = {"main": "light_wood"}
    role = "stool"
    capabilities = ["sit", "step_up", "place_items"]
    can_also = ["side_table", "plant_stand", "cat_step"]
    summary = "small stool (top + 4 legs); a child can step up on it, a cat can use it as a step"


class Chair(Furniture):
    name = "chair"
    size = (40, 40, 90)
    params = {"seat": 46}
    style = {"main": "light_wood"}
    role = "desk chair"
    capabilities = ["sit"]
    summary = "chair; size[2] = top of the back; params.seat = seat height; yaw = the way it faces"

    def parts(self, o):
        s, h, seat, i = o["size"][0], o["size"][2], self.param(o, "seat"), o["id"]
        half = s / 2
        out = [self._rbox(o, f"{i}_seat", (0, 0), seat - 4, seat, (s, s))]
        for k, (lx, ly) in enumerate([(-half + 3, -half + 3), (-half + 3, half - 3),
                                      (half - 3, -half + 3), (half - 3, half - 3)], start=1):
            out.append(self._rbox(o, f"{i}_leg_{k}", (lx, ly), 0, seat - 4, (4, 4)))
        out.append(self._rbox(o, f"{i}_back", (-half + 2, 0), seat, h, (4, s)))
        return out

    def _rbox(self, o, label, local_xy, z0, z1, size_xy):
        """Same arithmetic as _rot_part() in ue_room.py."""
        pos, yaw, oz, _ = self._frame(o)
        cx, cy = g.to_world(pos, yaw, local_xy)
        name, rgb = material(o, "main")
        return {"label": label, "shape": "cube", "centre": [cx, cy, oz + (z0 + z1) / 2],
                "scale": [size_xy[0] / 100.0, size_xy[1] / 100.0, (z1 - z0) / 100.0],
                "mat": name, "rgb": rgb, "yaw": yaw}

    def footprints(self, o):
        z0 = o.get("z", 0)
        return [("circle", o["pos"][0], o["pos"][1], o["size"][0] / 2 * math.sqrt(2),
                 z0 + self.param(o, "seat") - 4, z0 + o["size"][2])]

    def surfaces(self, o):
        hx, hy = self._half(o)
        return [self._surface(o, f"{o['id']}_seat", self.param(o, "seat"), -hx, hx, -hy, hy)]


class Sofa(Furniture):
    """yaw 0: the back is along local -y (against the left wall in v3), the seat faces +y."""
    name = "sofa"
    size = (200, 90, 85)
    params = {"seat": 45, "back_depth": 20, "spots": [[-60, 15], [0, 15], [60, 15]]}
    style = {"main": "sofa", "accent": "cushion"}
    role = "sofa"
    capabilities = ["sit", "lie_down", "place_items", "cat_perch"]
    summary = "sofa; back along local -y; seat faces +y; item spots on the seat"

    def parts(self, o):
        hx, hy = self._half(o)
        seat, bd, back, i = self.param(o, "seat"), self.param(o, "back_depth"), o["size"][2], o["id"]
        return [self._box(o, f"{i}_base", (-hx, -hy + bd, 0), (hx, hy, seat - 10)),
                self._box(o, f"{i}_seat", (-hx, -hy + bd, seat - 10), (hx, hy, seat), "accent"),
                self._box(o, f"{i}_back", (-hx, -hy, 0), (hx, -hy + bd, back))]

    def footprints(self, o):
        hx, hy = self._half(o)
        seat, bd = self.param(o, "seat"), self.param(o, "back_depth")
        return [self._fp(o, -hx, hx, -hy + bd, hy, 0, seat),
                self._fp(o, -hx, hx, -hy, -hy + bd, 0, o["size"][2])]

    def surfaces(self, o):
        hx, hy = self._half(o)
        n = self.spot_name(o)
        spots = [(f"spot_{n}_{k}", x, y) for k, (x, y) in enumerate(self.param(o, "spots") or [], start=1)]
        return [self._surface(o, n, self.param(o, "seat"), -hx, hx, -hy + self.param(o, "back_depth"), hy, spots)]


class Armchair(Sofa):
    """A one-seat sofa with arms. yaw 0: back along local -y, faces +y."""
    name = "armchair"
    size = (80, 80, 85)
    params = {"seat": 42, "back_depth": 18, "arm": 12, "arm_h": 60, "spots": [[0, 10]]}
    style = {"main": "warm_fabric", "accent": "wool"}
    role = "armchair"
    capabilities = ["sit", "cat_perch"]
    summary = "armchair with arms; back along local -y, faces +y"

    def parts(self, o):
        hx, hy = self._half(o)
        seat, bd, back, i = self.param(o, "seat"), self.param(o, "back_depth"), o["size"][2], o["id"]
        a, ah = self.param(o, "arm"), self.param(o, "arm_h")
        return [self._box(o, f"{i}_base", (-hx + a, -hy + bd, 0), (hx - a, hy, seat - 10)),
                self._box(o, f"{i}_seat", (-hx + a, -hy + bd, seat - 10), (hx - a, hy, seat), "accent"),
                self._box(o, f"{i}_back", (-hx, -hy, 0), (hx, -hy + bd, back)),
                self._box(o, f"{i}_arm_l", (-hx, -hy + bd, 0), (-hx + a, hy, ah)),
                self._box(o, f"{i}_arm_r", (hx - a, -hy + bd, 0), (hx, hy, ah))]

    def footprints(self, o):
        hx, hy = self._half(o)
        seat, bd, a, ah = (self.param(o, k) for k in ("seat", "back_depth", "arm", "arm_h"))
        return [self._fp(o, -hx + a, hx - a, -hy + bd, hy, 0, seat),
                self._fp(o, -hx, -hx + a, -hy + bd, hy, 0, ah),
                self._fp(o, hx - a, hx, -hy + bd, hy, 0, ah),
                self._fp(o, -hx, hx, -hy, -hy + bd, 0, o["size"][2])]

    def surfaces(self, o):
        hx, hy = self._half(o)
        n, a = self.spot_name(o), self.param(o, "arm")
        spots = [(f"spot_{n}_{k}", x, y) for k, (x, y) in enumerate(self.param(o, "spots") or [], start=1)]
        return [self._surface(o, n, self.param(o, "seat"), -hx + a, hx - a,
                              -hy + self.param(o, "back_depth"), hy, spots)]


class FloorLamp(Furniture):
    name = "floor_lamp"
    size = (36, 36, 165)
    style = {"main": "metal", "accent": "lamp_shade"}
    role = "reading light"
    capabilities = ["light"]
    summary = "floor lamp (round base, pole, shade); size[2] = height"

    def parts(self, o):
        h, i = o["size"][2], o["id"]
        return [self._mesh(o, f"{i}_base", "cylinder", (0, 0), 1.5, (0.30, 0.30, 0.03)),
                self._mesh(o, f"{i}_pole", "cylinder", (0, 0), (h - 30) / 2, (0.03, 0.03, (h - 30) / 100.0)),
                self._mesh(o, f"{i}_shade", "cylinder", (0, 0), h - 15, (0.40, 0.40, 0.30), "accent")]

    def footprints(self, o):
        z0 = o.get("z", 0)
        return [("circle", o["pos"][0], o["pos"][1], o["size"][0] / 2, z0, z0 + o["size"][2])]


class Rug(Furniture):
    name = "rug"
    size = (210, 210, 1)
    size_min = (10, 10, 0.5)
    style = {"main": "rug"}
    role = "rug"
    capabilities = ["floor_cover"]
    summary = "flat rug; things on the floor over it sit 1 cm higher; never blocks walking"

    def footprints(self, o):
        return []

    def surfaces(self, o):
        hx, hy = self._half(o)
        return [self._surface(o, o["id"], o["size"][2], -hx, hx, -hy, hy)]


class CatPerch(Furniture):
    """A cat tree: base, a post, and platforms at params.levels heights, alternating left / right half
    (so each one has open space above it to jump up from), then a full platform on top."""
    name = "cat_perch"
    size = (50, 50, 140)
    params = {"levels": [55, 100]}
    style = {"main": "sisal", "accent": "wool"}
    role = "cat tree"
    capabilities = ["cat_perch", "cat_climb"]
    can_also = ["cat_step"]
    summary = ("cat tree; platforms at params.levels (alternating sides) and on top; "
               "first platform 55 cm up, too high for an old cat without a step")

    def _platforms(self, o):
        """(z, lx0, lx1, ly0, ly1) for each platform, the top one last."""
        hx, hy = self._half(o)
        out = []
        for k, z in enumerate(self.param(o, "levels")):
            lx0, lx1 = (-hx, 0) if k % 2 == 0 else (0, hx)
            out.append((z, lx0, lx1, -hy + 5, hy - 5))
        out.append((o["size"][2], -hx + 5, hx - 5, -hy + 5, hy - 5))
        return out

    def parts(self, o):
        hx, hy = self._half(o)
        h, i = o["size"][2], o["id"]
        out = [self._box(o, f"{i}_base", (-hx, -hy, 0), (hx, hy, 5)),
               self._mesh(o, f"{i}_post", "cylinder", (0, 0), h / 2, (0.14, 0.14, h / 100.0))]
        for k, (z, lx0, lx1, ly0, ly1) in enumerate(self._platforms(o), start=1):
            out.append(self._box(o, f"{i}_platform_{k}", (lx0, ly0, z - 3), (lx1, ly1, z), "accent"))
        return out

    def surfaces(self, o):
        n = self.spot_name(o)
        out = []
        for k, (z, lx0, lx1, ly0, ly1) in enumerate(self._platforms(o), start=1):
            spot = [(f"spot_{n}{k}_a", (lx0 + lx1) / 2, (ly0 + ly1) / 2)]
            out.append(self._surface(o, f"{n}{k}", z, lx0, lx1, ly0, ly1, spot))
        return out


class Plant(Furniture):
    name = "plant"
    size = (40, 40, 110)
    style = {"main": "terracotta", "accent": "leaf"}
    role = "plant"
    capabilities = ["decor"]
    summary = "potted plant (pot + round foliage)"

    def parts(self, o):
        d, h, i = o["size"][0], o["size"][2], o["id"]
        return [self._mesh(o, f"{i}_pot", "cylinder", (0, 0), 17.5, (d * 0.75 / 100.0, d * 0.75 / 100.0, 0.35)),
                self._mesh(o, f"{i}_leaves", "sphere", (0, 0), h - d / 2, (d / 100.0, d / 100.0, d / 100.0), "accent")]

    def footprints(self, o):
        z0 = o.get("z", 0)
        return [("circle", o["pos"][0], o["pos"][1], o["size"][0] / 2, z0, z0 + o["size"][2])]


class Item(Furniture):
    """A small object resting on a surface. z = height of its bottom; params.shape = cube / cylinder / sphere / cone;
    size = scale * 100 (the mesh is scaled to that box). "on" = the spot it rests on, if any."""
    name = "item"
    mount = "surface"
    size = (20, 20, 20)
    size_min = (3, 3, 3)
    size_max = (80, 80, 80)
    params = {"shape": "cube"}
    style = {"main": [0.8, 0.8, 0.8]}
    role = "object"
    capabilities = ["movable"]
    summary = "small object (book, mug, box...) on a surface; z = bottom height; on = spot label"

    def parts(self, o):
        sx, sy, sz = o["size"]
        return [self._mesh(o, o["id"], self.param(o, "shape"), (0, 0), sz / 2,
                           (sx / 100.0, sy / 100.0, sz / 100.0))]

    def footprints(self, o):
        """Lying on the floor it is a low obstacle (walkmap's floor_boxes); elsewhere nothing."""
        if o.get("z", 0) > 1.5:
            return []
        return Furniture.footprints(self, o)


TYPES = {}
for _cls in (TallShelf, WallShelf, Table, Chair, Sofa, CoffeeTable, SideTable, FloorLamp, Rug, Item,
             Armchair, LowShelf, CatPerch, Stool, Plant):
    TYPES[_cls.name] = _cls()


def get(type_name):
    if type_name not in TYPES:
        raise KeyError(f"unknown type '{type_name}', known: {sorted(TYPES)}")
    return TYPES[type_name]


def describe():
    """One line per type, for the planner prompt."""
    lines = []
    for t in TYPES.values():
        lines.append(f"- {t.name}: {t.summary}. default size {list(t.size)}, "
                     f"capabilities {t.capabilities}, mount {t.mount}"
                     + (f", can be repurposed as {t.can_also}" if t.can_also else ""))
    return "\n".join(lines)
