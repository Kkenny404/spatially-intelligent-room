"""
character.py — runs INSIDE Unreal Editor, next to ue_room.py (Content/Python/).

The character's body and first-person movement (layer 1: discrete movement).
A body decides where the eyes are; "walking" to a standing point = moving the eye camera there.
No animation or physics here — that is only for the demo later.

Quick start (Output Log -> Python):
    import ue_room, character, importlib; importlib.reload(ue_room); importlib.reload(character)
    character.tour()                    # adult, child and cat each visit every standing point;
                                        # images go to Saved/SpatialRuns/tour/<body>/<place>.png
    # step by step:
    character.set_body("cat")
    character.go_to("shelf_front")      # stand there, looking at what that place is for
    character.look_at((462, 210, 230))  # or look at any point (x, y, height above floor)
    character.turn(30); character.tilt(15)
    character.sit(2)                    # sit on sofa seat 2 (adult / child only)
    character.climb_route("shelf_top")  # cat: which jumps get it up there? e.g. door -> ... -> desk -> wall_shelf -> shelf_top
    character.jump_to("wall_shelf")     # cat: climb there and look out
    character.snap("my_view")           # writes Saved/SpatialRuns/views/my_view.png
"""

import os

import unreal

import ue_room as room

# Body sizes in cm. Must match BODIES in walkmap.py (radius/side/step are used there for walkability).
# eye = eye height standing; seated_eye = eye height above the seat when sitting (None = can't sit).
BODIES = {
    "adult": {"height": 170, "eye": 158, "seated_eye": 78, "radius": 25, "side": 15, "step": 35,
              "reach_up": 210, "reach_out": 65},
    "child": {"height": 110, "eye": 100, "seated_eye": 52, "radius": 18, "side": 11, "step": 20,
              "reach_up": 135, "reach_out": 45},
    "cat":   {"height": 25,  "eye": 20,  "seated_eye": None, "radius": 12, "side": 12, "step": 45,
              "reach_up": 45, "reach_out": 20, "jump_up": 150},
}

# Standing points: (x, y) on the floor, plus what the character looks at by default from there
# (x, y, height above the floor). All are reachable from the door for every body (checked with walkmap.py);
# the adult has to side-step into sofa_front.
STAND = {
    "door":        {"at": (15, 70),    "look": (360, 210, 70)},
    "room_centre": {"at": (130, 225),  "look": (450, 225, 100)},
    "shelf_front": {"at": (395, 210),  "look": (462, 210, 120)},
    "sofa_front":  {"at": (250, 115),  "look": (250, 55, 45)},
    "coffee_far":  {"at": (250, 235),  "look": (250, 170, 45)},
    "side_table":  {"at": (385, 90),   "look": (382, 32, 55)},
    "desk_side":   {"at": (320, 320),  "look": (400, 385, 75)},
}

# Perches: raised surfaces a cat can stand on, and where it looks from there.
# "spots": the cat lands on whichever of these object spots is free (never on top of an object);
#          if all are taken it can't land there. Surfaces where objects never go use a fixed "at".
# "at" is also the surface's representative position for working out jump distances.
# A cat's eyes are BODIES["cat"]["eye"] above the surface.
PERCH = {
    "sofa_seat":      {"at": (250, 60, 45),  "spots": ["spot_sofa_1", "spot_sofa_3", "spot_sofa_2"],
                       "look": (250, 330, 60)},
    "coffee_table":   {"at": (250, 170, 45), "spots": ["spot_coffee_2", "spot_coffee_1"],
                       "look": (360, 330, 60)},
    "chair_seat":     {"at": (396, 318, 46), "look": (250, 200, 50)},
    "side_table_top": {"at": (382, 32, 55),  "spots": ["spot_side_1"], "look": (250, 220, 50)},
    "desk":           {"at": (405, 385, 75), "spots": ["spot_desk_2", "spot_desk_3", "spot_desk_1"],
                       "look": (200, 220, 50)},
    "shelf_board_3":  {"at": (462, 210, 125), "spots": ["spot_shelf3_a", "spot_shelf3_b", "spot_shelf3_c"],
                       "look": (200, 210, 60)},
    "wall_shelf":     {"at": (468, 362, 190), "spots": ["spot_wall_a", "spot_wall_b"], "look": (200, 220, 40)},
    "shelf_top":      {"at": (462, 270, 255), "look": (150, 210, 40)},
}


def landing(perch):
    """Where on the perch the cat would land: (x, y, surface height), or None if every spot is taken."""
    p = PERCH[perch]
    if "spots" not in p:
        return p["at"]
    objs = room.objects()
    for label in p["spots"]:
        s = room.find(label)
        if room._free_spots(objs, [s]):
            loc = s.get_actor_location()
            return loc.x, loc.y, loc.z - room.BASE
    return None
JUMP_FAR = 150      # how far a cat can jump horizontally (cm)


def _xyz(name):
    """Floor-level position of a standing point or a perch: (x, y, surface height)."""
    if name in STAND:
        x, y = STAND[name]["at"]
        return x, y, 0
    return PERCH[name]["at"]


def can_jump(a, b, body_name="cat"):
    """One jump from place a to place b. Up is limited by jump height, any jump by distance.
    Jumping down is easy, but a cat inside the bookshelf can only get out sideways, not up."""
    j = BODIES[body_name].get("jump_up")
    if j is None:
        return False
    ax, ay, az = _xyz(a)
    bx, by, bz = _xyz(b)
    if ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5 > JUMP_FAR:
        return False
    if a == "shelf_board_3" and bz > az:
        return False            # boards above block a jump upward from inside the shelf
    return bz - az <= j


def climb_route(goal, start=None, body_name="cat"):
    """Shortest list of places (standing points / perches) to reach `goal`, or None if impossible."""
    start = start or _state["place"]
    places = list(STAND) + list(PERCH)
    prev, frontier, seen = {}, [start], {start}
    while frontier:
        nxt = []
        for a in frontier:
            for b in places:
                if b in seen:
                    continue
                walk = a in STAND and b in STAND               # walking between floor points
                if walk or can_jump(a, b, body_name):
                    prev[b] = a
                    seen.add(b)
                    nxt.append(b)
        frontier = nxt
    if goal not in seen:
        return None
    path = [goal]
    while path[-1] != start:
        path.append(prev[path[-1]])
    return path[::-1]


def jump_to(perch):
    """Cat only: climb to a perch along the shortest route, and look out from there."""
    if body() != "cat":
        unreal.log_warning(f"[character] a {body()} doesn't jump onto furniture")
        return None
    route = climb_route(perch)
    if route is None:
        unreal.log_warning(f"[character] the cat can't get to {perch} from {_state['place']}")
        return None
    spot = landing(perch)
    if spot is None:
        unreal.log_warning(f"[character] no free space on {perch}: everything there is taken")
        return None
    x, y, h = spot
    _state["place"] = perch
    _state["sitting"] = None
    _eye_at(x, y, h + BODIES["cat"]["eye"], PERCH[perch]["look"])
    unreal.log(f"[character] cat route: {' -> '.join(route)}")
    return route


VIEW_DIR = os.path.join(room.OUT_DIR, "views")
TOUR_DIR = os.path.join(room.OUT_DIR, "tour")

_state = {"body": "adult", "place": "door", "sitting": None}


def _v(x, y, z_above_floor):
    return unreal.Vector(x, y, room.BASE + z_above_floor)


def _cam():
    return room.get_camera()


def body():
    return _state["body"]


def set_body(name):
    if name not in BODIES:
        raise ValueError(f"unknown body '{name}', choose from {list(BODIES)}")
    _state["body"] = name
    place = _state["place"]
    _state["sitting"] = None
    go_to(place)
    unreal.log(f"[character] body = {name}")


def _eye_at(x, y, eye_h, look):
    cam = _cam()
    eye = _v(x, y, eye_h)
    target = _v(*look)
    cam.set_actor_location_and_rotation(eye, unreal.MathLibrary.find_look_at_rotation(eye, target), False, False)
    return cam


def go_to(place):
    """Walk to a standing point and look at what it is for."""
    if place not in STAND:
        raise ValueError(f"unknown place '{place}', choose from {list(STAND)}")
    p = STAND[place]
    _state["place"] = place
    _state["sitting"] = None
    _eye_at(p["at"][0], p["at"][1], BODIES[body()]["eye"], p["look"])


def look_at(point):
    """Turn the head toward (x, y, height above floor) without moving the feet."""
    cam = _cam()
    eye = cam.get_actor_location()
    cam.set_actor_rotation(unreal.MathLibrary.find_look_at_rotation(eye, _v(*point)), False)


def turn(degrees):
    """Turn left (negative) or right (positive)."""
    cam = _cam()
    r = cam.get_actor_rotation()
    cam.set_actor_rotation(unreal.Rotator(roll=0.0, pitch=r.pitch, yaw=r.yaw + degrees), False)


def tilt(degrees):
    """Look up (positive) or down (negative); limited like a neck."""
    cam = _cam()
    r = cam.get_actor_rotation()
    pitch = max(-80.0, min(80.0, r.pitch + degrees))
    cam.set_actor_rotation(unreal.Rotator(roll=0.0, pitch=pitch, yaw=r.yaw), False)


def seat_free(seat):
    """A sofa seat can be used only if nothing is lying on it."""
    spot = room.find(f"spot_sofa_{seat}")
    occupied = room._free_spots(room.objects(), [spot]) == []
    return not occupied


def sit(seat):
    """Sit on sofa seat 1-3, facing into the room. Refuses if the body can't sit or the seat is taken."""
    b = BODIES[body()]
    if b["seated_eye"] is None:
        unreal.log_warning(f"[character] a {body()} doesn't sit on the sofa like that")
        return False
    if not seat_free(seat):
        unreal.log_warning(f"[character] sofa seat {seat} is taken")
        return False
    x, y = room.SOFA_SPOTS[seat - 1]
    seat_h = room.SOFA["seat"]
    _eye_at(x, y + 5, seat_h + b["seated_eye"], (x, 330, 60))
    _state["sitting"] = seat
    return True


def snap(name, folder=VIEW_DIR, frames=room.SETTLE_FRAMES):
    """Capture what the character sees now (after the lighting settles). Watch the log for 'wrote'."""
    def steps():
        cam = _cam()
        yield from room._warm_up(cam, frames)
        path = room.capture(cam, folder, f"{name}.png")
        unreal.log(f"[character] wrote {path}")
    room._start(steps())


def _write_meta(folder, name, kind, place):
    """Everything needed to ask questions about this view later, outside Unreal:
    who is looking, from where, with what field of view, and the true state of every object."""
    import json
    cam = _cam()
    loc, rot = cam.get_actor_location(), cam.get_actor_rotation()
    meta = {
        "image": f"{name}.png",
        "body": body(),
        "kind": kind,                      # stand / seat / perch
        "place": place,
        "eye": [loc.x, loc.y, loc.z - room.BASE],      # height measured from the room floor
        "pitch": rot.pitch, "yaw": rot.yaw,
        "fov": room.FOV, "width": room.IMG_W, "height": room.IMG_H,
        "objects": room.snapshot(),
        "base": room.BASE,
    }
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, f"{name}.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)


def _tour_steps(bodies, frames, out_dir):
    cam = _cam()
    home = (cam.get_actor_location(), cam.get_actor_rotation())
    saved_body = _state["body"]

    def shoot(folder, name, kind, place):
        room.capture(cam, folder, f"{name}.png")
        _write_meta(folder, name, kind, place)

    for b in bodies:
        _state["body"] = b
        folder = os.path.join(out_dir, b)
        for place in STAND:
            go_to(place)
            yield from room._warm_up(cam, frames)
            shoot(folder, place, "stand", place)
        if BODIES[b]["seated_eye"] is not None:
            for seat in (1, 3):
                if sit(seat):
                    yield from room._warm_up(cam, frames)
                    shoot(folder, f"sofa_seat_{seat}", "seat", f"sofa_seat_{seat}")
        if BODIES[b].get("jump_up"):
            for perch in PERCH:
                go_to("door")
                if jump_to(perch):
                    yield from room._warm_up(cam, frames)
                    shoot(folder, f"perch_{perch}", "perch", perch)
        unreal.log(f"[character] views done for {b}")
    _state["body"] = saved_body
    _state["place"] = "door"
    cam.set_actor_location_and_rotation(home[0], home[1], False, False)
    unreal.log(f"[character] finished -> {out_dir}")


def tour(bodies=("adult", "child", "cat"), frames=room.SETTLE_FRAMES):
    """Every body visits every standing point (and sits / jumps, if it can). Takes a minute or two."""
    room._start(_tour_steps(bodies, frames, TOUR_DIR))


def record(name="body", bodies=("adult", "child", "cat"), frames=room.SETTLE_FRAMES):
    """Same views as tour(), saved with ground truth for the body experiment:
    Saved/SpatialRuns/<date>_<name>/<body>/<place>.png + .json (a new folder every time).
    Then run body_check.py on that folder."""
    out = room.run_dir(name)
    room.write_run_info(out, kind="body", bodies=list(bodies))
    room._start(_tour_steps(bodies, frames, out))
