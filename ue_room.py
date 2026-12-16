"""
ue_room.py — runs INSIDE Unreal Editor (Python Editor Script Plugin).

The World Agent side of the project:
  - build a simple study room automatically (walls, shelf, desk, objects, spots, camera)
  - read ground truth (labels, positions, bounds)
  - move / remove objects
  - render the character's first-person view to PNG
  - run batches of "before -> hidden change -> after" trials

Quick start (Output Log -> Python):
    import ue_room, importlib; importlib.reload(ue_room)
    ue_room.build_room()        # builds everything in the open level
    ue_room.capture_test()      # writes Saved/SpatialRuns/capture_test.png
    ue_room.run_trials(20)      # writes Saved/SpatialRuns/<date>_change_same/trial_XXX/

Manual alternative (your own objects instead of build_room):
    ue_room.tag_selected_as_objects()   # select objects first (label them clearly)
    ue_room.tag_selected_as_spots()     # select TargetPoints placed ON surfaces
    ue_room.camera_from_viewport()      # fly the viewport to the character's eye first
"""

import datetime
import hashlib
import json
import os
import random
import traceback

import unreal

OBJECT_TAG = "interactive"
SPOT_TAG = "spot"
GEN_TAG = "spatialgen"          # everything build_room() creates; cleared on rebuild
CAMERA_LABEL = "CharacterEye"
IMG_W, IMG_H = 1024, 768
FOV = 80.0
OCCUPIED_RADIUS_CM = 15.0       # a spot is taken if an object's bottom-centre is this close
REMOVE_Z = -10000.0             # "removing" = parking the object far below the floor
SETTLE_FRAMES = 30              # frames to wait after a change before capturing (lets lighting converge)

actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
editor_sub = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)

OUT_DIR = os.path.join(
    unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir()), "SpatialRuns")

ROOM_VERSION = "v3"     # bump when the room layout changes; every run records it

_RT_CACHE = {}      # render targets made from Python are transient; keep references
_RUNNER = None      # the trial runner currently ticking, if any


# =========================================================================== basics

def world():
    return editor_sub.get_editor_world()


def _add_tag(actor, tag):
    tags = list(actor.get_editor_property("tags"))
    if unreal.Name(tag) not in tags:
        tags.append(unreal.Name(tag))
        actor.set_editor_property("tags", tags)


def _all():
    return actor_sub.get_all_level_actors()


def objects():
    return [a for a in _all() if a.actor_has_tag(OBJECT_TAG)]


def spots():
    return [a for a in _all() if a.actor_has_tag(SPOT_TAG)]


def find(label):
    for a in _all():
        if a.get_actor_label() == label:
            return a
    raise ValueError(f"No actor labelled '{label}'")


def tag_selected_as_objects():
    sel = actor_sub.get_selected_level_actors()
    for a in sel:
        _add_tag(a, OBJECT_TAG)
    unreal.log(f"[ue_room] tagged {len(sel)} objects: {[a.get_actor_label() for a in sel]}")


def tag_selected_as_spots():
    """TargetPoints placed ON a surface (shelf board, desk top, floor). Objects are set down on them."""
    sel = actor_sub.get_selected_level_actors()
    for a in sel:
        _add_tag(a, SPOT_TAG)
    unreal.log(f"[ue_room] tagged {len(sel)} spots")


# =========================================================================== placing objects

def _bottom_centre(actor):
    origin, extent = actor.get_actor_bounds(False)
    return unreal.Vector(origin.x, origin.y, origin.z - extent.z)


def place_on(actor, point):
    """Set an object down so its bottom-centre sits on `point` (works whatever the mesh pivot is)."""
    loc = actor.get_actor_location()
    bc = _bottom_centre(actor)
    p = point if isinstance(point, unreal.Vector) else unreal.Vector(*point)
    actor.set_actor_location(unreal.Vector(p.x + (loc.x - bc.x), p.y + (loc.y - bc.y), p.z + (loc.z - bc.z)),
                             False, False)


def move(label, point):
    place_on(find(label), point)


def remove(label):
    a = find(label)
    loc = a.get_actor_location()
    a.set_actor_location(unreal.Vector(loc.x, loc.y, REMOVE_Z), False, False)


def support_of(actor, spot_list=None):
    """Which surface an object rests on, from the nearest spot under it: 'shelf3', 'desk', 'sofa', 'floor'...
    Returns None if it isn't resting on a known spot (or was removed)."""
    bc = _bottom_centre(actor)
    best, best_d = None, 25.0
    for s in spot_list if spot_list is not None else spots():
        p = s.get_actor_location()
        if abs(p.z - bc.z) > 5:
            continue
        d = ((p.x - bc.x) ** 2 + (p.y - bc.y) ** 2) ** 0.5
        if d < best_d:
            best, best_d = s.get_actor_label(), d
    if best is None:
        return None
    return best[len("spot_"):].rsplit("_", 1)[0]       # spot_shelf3_b -> shelf3, spot_desk_2 -> desk


def snapshot():
    """Ground truth for every interactive object. Never shown to the character."""
    out = []
    spot_list = spots()
    for a in objects():
        loc = a.get_actor_location()
        origin, extent = a.get_actor_bounds(False)
        present = loc.z > REMOVE_Z / 2
        out.append({
            "label": a.get_actor_label(),
            "location": [loc.x, loc.y, loc.z],
            "yaw": a.get_actor_rotation().yaw,
            "bounds_center": [origin.x, origin.y, origin.z],
            "bounds_extent": [extent.x, extent.y, extent.z],
            "present": present,
            "support": support_of(a, spot_list) if present else None,
        })
    return out


# =========================================================================== building the room

MESH = {
    "cube": "/Engine/BasicShapes/Cube.Cube",
    "cylinder": "/Engine/BasicShapes/Cylinder.Cylinder",
    "sphere": "/Engine/BasicShapes/Sphere.Sphere",
    "cone": "/Engine/BasicShapes/Cone.Cone",
}
MAT_DIR = "/Game/SpatialGen/Materials"
BASE_MAT = "/Engine/BasicShapes/BasicShapeMaterial"   # has a "Color" vector parameter

# ---------------------------------------------------------------- room layout (v3, the final skeleton)
# Units: cm. x = depth into the room (0 = open side), y = left -> right,
# z = height above the room floor (BASE is added when building). Room interior: x 0-480, y 0-420.
# Left half = rest area (sofa, rug, coffee table, side table, floor lamp); right = work corner (desk, chair,
# wall shelf); tall bookshelf centred on the back wall; a clear aisle runs down the middle at y ~ 225.
# Refined rooms keep these coordinates and only swap meshes/materials, so experiments stay comparable.
BASE = 10.0                     # room floor top (sits just above the level's own floor)
ROOM_X, ROOM_Y, WALL_H = 480, 420, 270

SHELF_X = (445, 480)            # tall bookshelf, centred on the back wall
SHELF_YR = (120, 300)
SHELF_BOARDS = [35, 80, 125, 170, 215]          # board top heights; the top one is out of reach for most bodies
SHELF_Y = [150, 210, 270]

WALL_SHELF = {"x": (457, 480), "y": (310, 415), "top": 190}   # floating shelf above the desk
WALL_SHELF_Y = [335, 390]         # two spots: far enough apart for two flat books

DESK = {"x": (340, 457), "y": (345, 415), "top": 75}          # against the right wall
DESK_SPOTS = [(365, 385), (405, 385), (440, 385)]
CHAIR = {"centre": (396, 318), "yaw": 115.0, "size": 40, "seat": 46, "back": 90}   # turned toward the room

SOFA = {"x": (150, 350), "y": (0, 90), "seat": 45, "back": 85, "back_depth": 20}  # against the left wall
SOFA_SPOTS = [(190, 60), (250, 60), (310, 60)]
COFFEE = {"x": (205, 295), "y": (140, 200), "top": 45}        # 50 cm from the sofa seat: side-step in, reach it seated
COFFEE_SPOTS = [(230, 170), (270, 170)]
SIDE_TABLE = {"x": (360, 405), "y": (10, 55), "top": 55}
SIDE_SPOTS = [(382, 32)]
FLOOR_LAMP = {"centre": (445, 30), "height": 165}
RUG = {"x": (145, 355), "y": (60, 270), "thick": 1}

FLOOR_SPOTS = [(405, 215), (320, 250), (250, 360), (170, 245)]   # 2nd and 4th lie on the rug; 3rd is right of the aisle, clear of the wall's shadow

DOORWAY = {"y": (30, 110), "height": 210}   # opening in the front wall (x = 0), near the left corner

EYE_HOME = (15, 70, 158)        # character just inside the doorway, adult eye height
LOOK_HOME = (360, 210, 70)

# label, shape, scale (1.0 = 100 cm), colour, starting spot
# Books lie flat (22 x 30 cm, 6 cm thick): a lone upright book would fall over, a flat one is stable anywhere.
OBJECTS = [
    ("red_book",    "cube",     (0.22, 0.30, 0.06), (0.80, 0.05, 0.05), "spot_shelf2_a"),
    ("blue_book",   "cube",     (0.22, 0.30, 0.06), (0.05, 0.15, 0.80), "spot_shelf2_b"),
    ("yellow_box",  "cube",     (0.25, 0.25, 0.18), (0.90, 0.75, 0.05), "spot_shelf3_c"),
    ("lime_book",   "cube",     (0.22, 0.30, 0.06), (0.45, 0.85, 0.10), "spot_shelf5_b"),
    ("purple_vase", "cylinder", (0.14, 0.14, 0.30), (0.45, 0.10, 0.60), "spot_wall_b"),
    ("green_mug",   "cylinder", (0.12, 0.12, 0.14), (0.10, 0.60, 0.15), "spot_desk_1"),
    ("pink_cone",   "cone",     (0.20, 0.20, 0.25), (0.95, 0.40, 0.60), "spot_coffee_1"),
    ("orange_ball", "sphere",   (0.18, 0.18, 0.18), (0.95, 0.40, 0.02), "spot_sofa_2"),
    ("teal_box",    "cube",     (0.30, 0.30, 0.30), (0.05, 0.50, 0.50), "spot_floor_4"),
    ("brown_box",   "cube",     (0.40, 0.30, 0.25), (0.40, 0.22, 0.10), "spot_floor_3"),
]


def _material(name, rgb):
    path = f"{MAT_DIR}/{name}"
    if unreal.EditorAssetLibrary.does_asset_exist(path):
        return unreal.EditorAssetLibrary.load_asset(path)
    tools = unreal.AssetToolsHelpers.get_asset_tools()
    mi = tools.create_asset(name, MAT_DIR, unreal.MaterialInstanceConstant,
                            unreal.MaterialInstanceConstantFactoryNew())
    mel = unreal.MaterialEditingLibrary
    mel.set_material_instance_parent(mi, unreal.EditorAssetLibrary.load_asset(BASE_MAT))
    ok = mel.set_material_instance_vector_parameter_value(mi, "Color", unreal.LinearColor(rgb[0], rgb[1], rgb[2], 1.0))
    if not ok:
        unreal.log_warning(f"[ue_room] could not set Color on {name}; it will look white")
    mel.update_material_instance(mi)
    unreal.EditorAssetLibrary.save_loaded_asset(mi)
    return mi


def _spawn_mesh(shape, label, centre, scale, mat, tags=(), yaw=0.0):
    mesh = unreal.EditorAssetLibrary.load_asset(MESH[shape])
    a = actor_sub.spawn_actor_from_object(mesh, unreal.Vector(*centre), unreal.Rotator(roll=0.0, pitch=0.0, yaw=yaw))
    a.set_actor_label(label)
    a.set_actor_scale3d(unreal.Vector(*scale))
    comp = a.static_mesh_component
    comp.set_mobility(unreal.ComponentMobility.MOVABLE)
    comp.set_material(0, mat)
    a.set_folder_path("SpatialRoom")
    _add_tag(a, GEN_TAG)
    for t in tags:
        _add_tag(a, t)
    return a


def _box(label, lo, hi, mat):
    """Axis-aligned box from min corner `lo` to max corner `hi` (cm)."""
    centre = [(l + h) / 2 for l, h in zip(lo, hi)]
    scale = [(h - l) / 100.0 for l, h in zip(lo, hi)]
    return _spawn_mesh("cube", label, centre, scale, mat)


def _rot_part(label, centre_xy, yaw, local_xy, z0, z1, size_xy, mat):
    """A box in a rotated piece of furniture. local x = the piece's forward direction (yaw), local y = its right."""
    import math
    f = (math.cos(math.radians(yaw)), math.sin(math.radians(yaw)))
    r = (-f[1], f[0])
    cx = centre_xy[0] + local_xy[0] * f[0] + local_xy[1] * r[0]
    cy = centre_xy[1] + local_xy[0] * f[1] + local_xy[1] * r[1]
    return _spawn_mesh("cube", label, (cx, cy, (z0 + z1) / 2),
                       (size_xy[0] / 100.0, size_xy[1] / 100.0, (z1 - z0) / 100.0), mat, yaw=yaw)


def _spot(label, x, y, z):
    a = actor_sub.spawn_actor_from_class(unreal.TargetPoint, unreal.Vector(x, y, z))
    a.set_actor_label(label)
    a.set_folder_path("SpatialRoom/Spots")
    _add_tag(a, GEN_TAG)
    _add_tag(a, SPOT_TAG)
    return a


SUN_ROTATION = unreal.Rotator(roll=0.0, pitch=-70.0, yaw=-8.0)   # steep, so it shines over the front wall into the room (no ceiling)


def aim_sun(rotation=SUN_ROTATION):
    """Point the level's directional light(s) so the room interior is lit from the open side."""
    suns = [a for a in _all() if isinstance(a, unreal.DirectionalLight)]
    for s in suns:
        s.set_actor_rotation(rotation, False)
    if not suns:
        unreal.log_warning("[ue_room] no DirectionalLight in this level; the room may be dark")
    return len(suns)


SKY_INTENSITY = 2.0     # >1 lifts the shadows (sky fill light); 1.0 is the engine default


def brighten_sky(intensity=SKY_INTENSITY):
    """Raise the level's sky light so shadowed corners stay readable in the character's view."""
    skies = [a for a in _all() if isinstance(a, unreal.SkyLight)]
    for s in skies:
        try:
            s.light_component.set_intensity(intensity)
        except Exception:
            unreal.log_warning("[ue_room] could not set sky light intensity")
    if not skies:
        unreal.log_warning("[ue_room] no SkyLight in this level; shadows may be very dark")
    return len(skies)


def clear_room():
    gone = [a for a in _all() if a.actor_has_tag(GEN_TAG)]
    for a in gone:
        actor_sub.destroy_actor(a)
    unreal.log(f"[ue_room] removed {len(gone)} generated actors")


def _table(name, xr, yr, top, mat, thick=4, leg=5):
    """A table-like piece: a top board plus four legs."""
    B = BASE
    _box(f"{name}_top", (xr[0], yr[0], B + top - thick), (xr[1], yr[1], B + top), mat)
    for i, (x, y) in enumerate([(xr[0], yr[0]), (xr[1] - leg, yr[0]),
                                (xr[0], yr[1] - leg), (xr[1] - leg, yr[1] - leg)], start=1):
        _box(f"{name}_leg_{i}", (x, y, B), (x + leg, y + leg, B + top - thick), mat)


def build_room():
    """Build the study (layout v3): walls, rug, tall bookshelf, wall shelf, desk + turned chair, sofa,
    coffee table, side table, floor lamp, 10 coloured objects, 31 spots, and the character's eye."""
    clear_room()
    aim_sun()
    brighten_sky()
    wall = _material("M_Wall", (0.75, 0.72, 0.66))
    floor = _material("M_Floor", (0.35, 0.25, 0.18))
    wood = _material("M_Wood", (0.22, 0.13, 0.07))
    light_wood = _material("M_LightWood", (0.45, 0.30, 0.17))
    sofa_mat = _material("M_Sofa", (0.25, 0.30, 0.40))
    cushion = _material("M_Cushion", (0.38, 0.43, 0.52))
    rug_mat = _material("M_Rug", (0.62, 0.52, 0.38))
    lamp_mat = _material("M_LampShade", (0.90, 0.78, 0.40))
    metal = _material("M_Metal", (0.15, 0.15, 0.15))
    B = BASE
    X, Y, H = ROOM_X, ROOM_Y, WALL_H

    # floor and four walls; the front wall (x = 0) has a doorway near the left corner
    _box("room_floor", (-20, -20, B - 10), (X + 20, Y + 20, B), floor)
    _box("wall_back", (X, -20, B), (X + 20, Y + 20, B + H), wall)
    _box("wall_left", (-20, -20, B), (X, 0, B + H), wall)
    _box("wall_right", (-20, Y, B), (X, Y + 20, B + H), wall)
    d0, d1, dh = DOORWAY["y"][0], DOORWAY["y"][1], DOORWAY["height"]
    _box("wall_front_l", (-20, -20, B), (0, d0, B + H), wall)
    _box("wall_front_r", (-20, d1, B), (0, Y + 20, B + H), wall)
    _box("wall_front_top", (-20, d0, B + dh), (0, d1, B + H), wall)

    # tall bookshelf, five boards
    sx, sy = SHELF_X, SHELF_YR
    top = SHELF_BOARDS[-1] + 40          # room above the top board for a standing book
    _box("shelf_side_l", (sx[0], sy[0], B), (sx[1], sy[0] + 3, B + top), wood)
    _box("shelf_side_r", (sx[0], sy[1] - 3, B), (sx[1], sy[1], B + top), wood)
    _box("shelf_cap", (sx[0], sy[0], B + top - 3), (sx[1], sy[1], B + top), wood)
    sx_mid = (sx[0] + sx[1]) / 2
    for i, h in enumerate(SHELF_BOARDS, start=1):
        _box(f"shelf_board_{i}", (sx[0], sy[0] + 3, B + h - 3), (sx[1], sy[1] - 3, B + h), wood)
        for y, suffix in zip(SHELF_Y, "abc"):
            _spot(f"spot_shelf{i}_{suffix}", sx_mid, y, B + h)

    # floating wall shelf, high up
    ws = WALL_SHELF
    _box("wall_shelf", (ws["x"][0], ws["y"][0], B + ws["top"] - 3), (ws["x"][1], ws["y"][1], B + ws["top"]), wood)
    for y, suffix in zip(WALL_SHELF_Y, "abc"):
        _spot(f"spot_wall_{suffix}", (ws["x"][0] + ws["x"][1]) / 2, y, B + ws["top"])

    # desk and a chair turned toward the room
    _table("desk", DESK["x"], DESK["y"], DESK["top"], wood)
    for i, (x, y) in enumerate(DESK_SPOTS, start=1):
        _spot(f"spot_desk_{i}", x, y, B + DESK["top"])
    c = CHAIR
    half = c["size"] / 2
    _rot_part("chair_seat", c["centre"], c["yaw"], (0, 0), B + c["seat"] - 4, B + c["seat"],
              (c["size"], c["size"]), light_wood)
    for i, (lx, ly) in enumerate([(-half + 3, -half + 3), (-half + 3, half - 3),
                                  (half - 3, -half + 3), (half - 3, half - 3)], start=1):
        _rot_part(f"chair_leg_{i}", c["centre"], c["yaw"], (lx, ly), B, B + c["seat"] - 4, (4, 4), light_wood)
    _rot_part("chair_back", c["centre"], c["yaw"], (-half + 2, 0), B + c["seat"], B + c["back"],
              (4, c["size"]), light_wood)

    # rug (thin), sofa, coffee table, side table, floor lamp
    rug_top = RUG["thick"]
    _box("rug", (RUG["x"][0], RUG["y"][0], B), (RUG["x"][1], RUG["y"][1], B + rug_top), rug_mat)

    s = SOFA
    bd = s["back_depth"]
    _box("sofa_base", (s["x"][0], s["y"][0] + bd, B), (s["x"][1], s["y"][1], B + s["seat"] - 10), sofa_mat)
    _box("sofa_seat", (s["x"][0], s["y"][0] + bd, B + s["seat"] - 10), (s["x"][1], s["y"][1], B + s["seat"]), cushion)
    _box("sofa_back", (s["x"][0], s["y"][0], B), (s["x"][1], s["y"][0] + bd, B + s["back"]), sofa_mat)
    for i, (x, y) in enumerate(SOFA_SPOTS, start=1):
        _spot(f"spot_sofa_{i}", x, y, B + s["seat"])

    _table("coffee", COFFEE["x"], COFFEE["y"], COFFEE["top"], light_wood)
    for i, (x, y) in enumerate(COFFEE_SPOTS, start=1):
        _spot(f"spot_coffee_{i}", x, y, B + COFFEE["top"])

    _table("side_table", SIDE_TABLE["x"], SIDE_TABLE["y"], SIDE_TABLE["top"], wood)
    for i, (x, y) in enumerate(SIDE_SPOTS, start=1):
        _spot(f"spot_side_{i}", x, y, B + SIDE_TABLE["top"])

    lx, ly = FLOOR_LAMP["centre"]
    lh = FLOOR_LAMP["height"]
    _spawn_mesh("cylinder", "lamp_base", (lx, ly, B + 1.5), (0.30, 0.30, 0.03), metal)
    _spawn_mesh("cylinder", "lamp_pole", (lx, ly, B + (lh - 30) / 2), (0.03, 0.03, (lh - 30) / 100.0), metal)
    _spawn_mesh("cylinder", "lamp_shade", (lx, ly, B + lh - 15), (0.40, 0.40, 0.30), lamp_mat)

    def on_rug(x, y):
        return RUG["x"][0] <= x <= RUG["x"][1] and RUG["y"][0] <= y <= RUG["y"][1]

    for i, (x, y) in enumerate(FLOOR_SPOTS, start=1):
        _spot(f"spot_floor_{i}", x, y, B + (rug_top if on_rug(x, y) else 0))

    # objects
    for label, shape, scale, rgb, start in OBJECTS:
        a = _spawn_mesh(shape, label, (0, 0, 500), scale, _material(f"M_{label}", rgb), tags=[OBJECT_TAG])
        place_on(a, find(start).get_actor_location())

    # the character's eye: standing at the open side, looking into the room
    eye = unreal.Vector(EYE_HOME[0], EYE_HOME[1], B + EYE_HOME[2])
    look = unreal.Vector(LOOK_HOME[0], LOOK_HOME[1], B + LOOK_HOME[2])
    rot = unreal.MathLibrary.find_look_at_rotation(eye, look)
    try:
        cam = find(CAMERA_LABEL)
        cam.set_actor_location_and_rotation(eye, rot, False, False)
    except ValueError:
        cam = actor_sub.spawn_actor_from_class(unreal.SceneCapture2D, eye, rot)
        cam.set_actor_label(CAMERA_LABEL)
    cam.set_folder_path("SpatialRoom")
    _add_tag(cam, GEN_TAG)
    _setup_capture(cam)

    unreal.log(f"[ue_room] room built: {len(objects())} objects, {len(spots())} spots, camera '{CAMERA_LABEL}'")


# =========================================================================== character eye

def _setup_capture(cam):
    comp = cam.capture_component2d
    key = cam.get_actor_label()
    rt = _RT_CACHE.get(key)
    if rt is None:
        rt = unreal.RenderingLibrary.create_render_target2d(
            world(), IMG_W, IMG_H, unreal.TextureRenderTargetFormat.RTF_RGBA8)
        _RT_CACHE[key] = rt
    comp.set_editor_property("texture_target", rt)
    comp.set_editor_property("capture_source", unreal.SceneCaptureSource.SCS_FINAL_COLOR_LDR)
    # Keep rendering history (Lumen bounce light, TSR/TAA, auto-exposure need it, otherwise shadows
    # come out black). We drive the renders ourselves: after any change, warm up for SETTLE_FRAMES
    # captures so the history fully reflects the new state before exporting (no ghosting).
    comp.set_editor_property("capture_every_frame", False)
    comp.set_editor_property("capture_on_movement", False)
    try:
        comp.set_editor_property("always_persist_rendering_state", True)
    except Exception:
        unreal.log_warning("[ue_room] always_persist_rendering_state not available in this UE version")
    comp.set_editor_property("fov_angle", FOV)
    return cam


def camera_from_viewport():
    """Fly the editor viewport to where the character's eyes are, then call this."""
    info = editor_sub.get_level_viewport_camera_info()
    if info is None:
        raise RuntimeError("Could not read the viewport camera")
    loc, rot = info[-2], info[-1]
    try:
        cam = find(CAMERA_LABEL)
        cam.set_actor_location_and_rotation(loc, rot, False, False)
    except ValueError:
        cam = actor_sub.spawn_actor_from_class(unreal.SceneCapture2D, loc, rot)
        cam.set_actor_label(CAMERA_LABEL)
    _setup_capture(cam)
    unreal.log(f"[ue_room] {CAMERA_LABEL} at {loc}, {rot}")
    return cam


def get_camera():
    return _setup_capture(find(CAMERA_LABEL))


def capture(cam, folder, filename):
    os.makedirs(folder, exist_ok=True)
    comp = cam.capture_component2d
    comp.capture_scene()
    rt = comp.get_editor_property("texture_target")
    unreal.RenderingLibrary.export_render_target(world(), rt, folder, filename)
    return os.path.join(folder, filename)


def _warm_up(cam, frames):
    """Render the capture once per editor frame so temporal history converges on the current scene."""
    comp = cam.capture_component2d
    for _ in range(frames):
        comp.capture_scene()
        yield 0     # 0 = continue on the next editor frame


def _capture_test_steps(frames):
    cam = get_camera()
    yield from _warm_up(cam, frames)
    path = capture(cam, OUT_DIR, "capture_test.png")
    unreal.log(f"[ue_room] wrote {path}")


def capture_test(frames=SETTLE_FRAMES):
    """Warm up for a moment, then write Saved/SpatialRuns/capture_test.png (watch the log)."""
    _start(_capture_test_steps(frames))


# =========================================================================== trials

def _free_spots(objs, spot_list):
    free = []
    for s in spot_list:
        sl = s.get_actor_location()
        taken = False
        for a in objs:
            bc = _bottom_centre(a)
            if ((bc.x - sl.x) ** 2 + (bc.y - sl.y) ** 2) ** 0.5 < OCCUPIED_RADIUS_CM and abs(bc.z - sl.z) < 10:
                taken = True
                break
        if not taken:
            free.append(s)
    return free


def _apply_random_change(rng, objs, spot_list, p_none=0.2, p_remove=0.3):
    r = rng.random()
    if r < p_none:
        return {"type": "none", "object": None}
    target = rng.choice(objs)
    label = target.get_actor_label()
    free = _free_spots(objs, spot_list)
    if r < p_none + p_remove or not free:
        remove(label)
        return {"type": "remove", "object": label}
    dest = rng.choice(free)
    place_on(target, dest.get_actor_location())
    d = dest.get_actor_location()
    return {"type": "move", "object": label, "to_spot": dest.get_actor_label(), "to": [d.x, d.y, d.z]}


def _write_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


class _FrameRunner:
    """Steps a generator once per editor frame. The generator yields how many frames to wait,
    so the renderer has picked up moved objects before we capture."""

    def __init__(self, gen):
        self.gen = gen
        self.wait = 0
        self.handle = unreal.register_slate_post_tick_callback(self._tick)

    def _tick(self, _dt):
        if self.wait > 0:
            self.wait -= 1
            return
        try:
            self.wait = next(self.gen) or 0
        except StopIteration:
            self.stop()
        except Exception:
            unreal.log_error("[ue_room] trial run failed:\n" + traceback.format_exc())
            self.stop()

    def stop(self):
        global _RUNNER
        unreal.unregister_slate_post_tick_callback(self.handle)
        _RUNNER = None


def _trial_steps(n, seed, out_dir, settle, view_shift=False):
    rng = random.Random(seed)
    cam = get_camera()
    objs = objects()
    spot_list = spots()
    if not objs:
        raise RuntimeError("No objects. Run build_room() or tag_selected_as_objects() first.")
    original = {a.get_actor_label(): (a.get_actor_location(), a.get_actor_rotation()) for a in objs}

    def restore():
        for a in objs:
            loc, rot = original[a.get_actor_label()]
            a.set_actor_location_and_rotation(loc, rot, False, False)

    home_loc, home_rot = cam.get_actor_location(), cam.get_actor_rotation()
    cam_rng = random.Random(seed + 1000)   # separate stream: same seed => same changes with or without view_shift

    def pose():
        l, r = cam.get_actor_location(), cam.get_actor_rotation()
        return {"location": [l.x, l.y, l.z], "pitch": r.pitch, "yaw": r.yaw}

    unreal.log(f"[ue_room] {len(objs)} objects, {len(spot_list)} spots, {n} trials, "
               f"view_shift={view_shift} -> {out_dir}")
    for i in range(n):
        tdir = os.path.join(out_dir, f"trial_{i:03d}")
        restore()
        cam.set_actor_location_and_rotation(home_loc, home_rot, False, False)
        yield from _warm_up(cam, settle)
        capture(cam, tdir, "before.png")
        _write_json(os.path.join(tdir, "gt_before.json"), snapshot())
        view = {"before": pose()}

        change = _apply_random_change(rng, objs, spot_list)
        _write_json(os.path.join(tdir, "change.json"), change)
        if view_shift:
            _shift_camera(cam, cam_rng)
        yield from _warm_up(cam, settle)
        capture(cam, tdir, "after.png")
        _write_json(os.path.join(tdir, "gt_after.json"), snapshot())
        view["after"] = pose()
        _write_json(os.path.join(tdir, "view.json"), view)
        unreal.log(f"[ue_room] trial {i:03d}: {change['type']} {change.get('object') or ''}")

    restore()
    cam.set_actor_location_and_rotation(home_loc, home_rot, False, False)
    unreal.log(f"[ue_room] done -> {out_dir}")


# Where the character may stand when it comes back (all spots stay in view; checked offline).
RETURN_X = (10, 40)
RETURN_Y = (50, 100)
RETURN_Z = (145, 165)
RETURN_LOOK = LOOK_HOME
RETURN_LOOK_JITTER = (10, 10, 8)


def _shift_camera(cam, rng):
    eye = unreal.Vector(rng.uniform(*RETURN_X), rng.uniform(*RETURN_Y), BASE + rng.uniform(*RETURN_Z))
    look = unreal.Vector(*[c + rng.uniform(-j, j) for c, j in zip(RETURN_LOOK, RETURN_LOOK_JITTER)])
    look.z += BASE
    cam.set_actor_location_and_rotation(eye, unreal.MathLibrary.find_look_at_rotation(eye, look), False, False)


def run_trials(n=20, seed=0, view_shift=False, name=None, settle_frames=SETTLE_FRAMES):
    """Each trial: restore room -> capture before -> one hidden change -> capture after.
    view_shift=True: the character comes back and looks from a different spot.
    name: a label for the run folder; it becomes Saved/SpatialRuns/<date>_<name>/ and never overwrites.
    Runs over the next editor frames; watch the Output Log for 'done'."""
    out_dir = run_dir(name or ("change_shift" if view_shift else "change_same"))
    write_run_info(out_dir, kind="change", n=n, seed=seed, view_shift=view_shift)
    _start(_trial_steps(n, seed, out_dir, settle_frames, view_shift))


# =========================================================================== run bookkeeping

def run_dir(label):
    """A new folder for a run: Saved/SpatialRuns/<date>_<label>, never reusing an existing one
    (adds _2, _3 ...). A label that already starts with a date is used as it is."""
    today = datetime.date.today().isoformat()
    name = label if label[:4].isdigit() and label[4:5] == "-" else f"{today}_{label}"
    path, k = os.path.join(OUT_DIR, name), 2
    while os.path.exists(path):
        path, k = os.path.join(OUT_DIR, f"{name}_{k}"), k + 1
    os.makedirs(path)
    unreal.log(f"[ue_room] run folder: {path}")
    return path


def code_versions():
    """Short fingerprints of the scripts that made a run, so a result can be traced to the code that made it."""
    here = os.path.dirname(os.path.abspath(__file__))
    out = {}
    for f in ("ue_room.py", "character.py"):
        p = os.path.join(here, f)
        if os.path.exists(p):
            out[f] = hashlib.sha1(open(p, "rb").read()).hexdigest()[:10]
    out.update(git_state(here))
    return out


def git_state(folder):
    """The git commit of the code folder, and whether there were uncommitted edits (best effort)."""
    import subprocess
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=folder, capture_output=True,
                                text=True, timeout=5).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=folder, capture_output=True,
                               text=True, timeout=5).stdout.strip()
        return {"git_commit": commit, "git_uncommitted_changes": bool(dirty)} if commit else {}
    except Exception:
        return {}


def write_run_info(path, **info):
    """run_info.json: what this run is, when it was made, the room version and the code fingerprints."""
    data = {"created": datetime.datetime.now().isoformat(timespec="seconds"), "room_version": ROOM_VERSION,
            "code": code_versions(), **info}
    with open(os.path.join(path, "run_info.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def _start(gen):
    global _RUNNER
    if _RUNNER is not None:
        unreal.log_warning("[ue_room] something is already running (stop_trials() to cancel)")
        return
    _RUNNER = _FrameRunner(gen)


def stop_trials():
    if _RUNNER is not None:
        _RUNNER.stop()
        unreal.log("[ue_room] stopped")
