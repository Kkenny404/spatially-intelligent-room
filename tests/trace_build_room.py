"""
trace_build_room.py — runs ue_room.build_room() against a fake `unreal` module and prints, as JSON,
every mesh and spot it would spawn (label, shape, centre, scale, material, yaw) and where each object
is set down. Lets the tests compare the Room Spec with the real builder without opening Unreal.

Run in its own process (it installs a stub `unreal` module):  python3 tests/trace_build_room.py
"""
import json
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class _Any:
    def __init__(self, *a, **k):
        pass

    def __getattr__(self, name):
        return _Any()

    def __call__(self, *a, **k):
        return _Any()


stub = types.ModuleType("unreal")
stub.__getattr__ = lambda name: _Any()
stub.Paths = types.SimpleNamespace(project_saved_dir=lambda: "/tmp/trace_saved",
                                   convert_relative_path_to_full=lambda p: p)
sys.modules["unreal"] = stub

import ue_room  # noqa: E402

parts, spots, placed = [], {}, []


class _Actor:
    def __init__(self, label, loc=None):
        self.label = label
        self.loc = loc

    def get_actor_location(self):
        return types.SimpleNamespace(x=self.loc[0], y=self.loc[1], z=self.loc[2])


def spawn_mesh(shape, label, centre, scale, mat, tags=(), yaw=0.0):
    parts.append({"label": label, "shape": shape, "centre": list(centre), "scale": list(scale),
                  "mat": mat[0], "rgb": list(mat[1]), "tags": list(tags), "yaw": yaw})
    return _Actor(label)


def spot(label, x, y, z):
    spots[label] = [x, y, z]
    return _Actor(label, (x, y, z))


def find(label):
    if label in spots:
        return _Actor(label, spots[label])
    return _Any()


def place_on(actor, point):
    """Basic-shape meshes are 100 cm with the pivot in the middle, so the bottom-centre sits half the height lower."""
    placed.append({"label": actor.label, "point": [point.x, point.y, point.z]})
    for p in parts:
        if p["label"] == actor.label:
            p["centre"] = [point.x, point.y, point.z + p["scale"][2] * 50.0]


ue_room._material = lambda name, rgb: (name, tuple(rgb))
ue_room._spawn_mesh = spawn_mesh
ue_room._spot = spot
ue_room.find = find
ue_room.place_on = place_on
for f in ("clear_room", "aim_sun", "brighten_sky", "_setup_capture", "_add_tag"):
    setattr(ue_room, f, lambda *a, **k: None)
ue_room.objects = ue_room.spots = lambda: []

ue_room.build_room()
json.dump({"base": ue_room.BASE, "parts": parts, "spots": spots, "placed": placed}, sys.stdout)
