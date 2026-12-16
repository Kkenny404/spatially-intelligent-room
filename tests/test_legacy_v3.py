"""The v3 Room Spec must describe exactly the room that ue_room.build_room() builds and walkmap.py walks."""
import ast
import glob
import hashlib
import json
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import walkmap  # noqa: E402
from spatial import legacy_v3, registry, scene, schema  # noqa: E402

TOL = 1e-6


@pytest.fixture(scope="module")
def spec():
    return legacy_v3.export()


@pytest.fixture(scope="module")
def trace():
    out = subprocess.run([sys.executable, os.path.join(HERE, "tests", "trace_build_room.py")],
                         capture_output=True, text=True, check=True, cwd=HERE)
    return json.loads(out.stdout)


def close(a, b):
    return len(a) == len(b) and all(abs(x - y) < TOL for x, y in zip(a, b))


def test_committed_json_is_current(spec):
    assert schema.load(legacy_v3.OUT) == json.loads(schema.dumps(spec)), \
        "specs/room_v3.json is stale: run python3 -m spatial.legacy_v3"


def test_structure_ok(spec):
    assert schema.check(spec) == []


def test_footprints_equal_walkmap(spec):
    """Same footprints as walkmap.footprints(), except the wall shelf, which walkmap leaves out
    because nothing is tall enough to hit it (clear 187 cm > the tallest body)."""
    ours = [f for f in scene.footprints(spec, include_items=False) if f[-2] < 180]
    assert sorted(ours) == sorted(walkmap.footprints())
    left_out = [f for f in scene.footprints(spec, include_items=False) if f[-2] >= 180]
    assert left_out == [("rect", 457, 480, 310, 415, 187, 190)]


def test_parts_match_build_room(spec, trace):
    B = trace["base"]
    ours = {p["label"]: p for p in scene.parts(spec)}
    theirs = {p["label"]: p for p in trace["parts"]}
    assert set(ours) == set(theirs)
    assert len(ours) == len(scene.parts(spec))           # no duplicate labels
    for label, t in theirs.items():
        o = ours[label]
        assert o["shape"] == t["shape"], label
        assert close([o["centre"][0], o["centre"][1], o["centre"][2] + B], t["centre"]), label
        assert close(o["scale"], t["scale"]), label
        assert o["mat"] == t["mat"] and close(o["rgb"], t["rgb"]), label
        assert abs(o["yaw"] - t["yaw"]) < TOL, label


def test_spots_match_build_room(spec, trace):
    B = trace["base"]
    ours = scene.spots(spec)
    assert set(ours) == set(trace["spots"])
    assert len(ours) == 30
    for label, (x, y, z) in trace["spots"].items():
        assert close(ours[label], (x, y, z - B)), label


def test_items_on_their_start_spots(spec, trace):
    B = trace["base"]
    placed = {p["label"]: p["point"] for p in trace["placed"]}
    items = scene.items(spec)
    assert len(items) == 10
    for o in items:
        x, y, z = placed[o["id"]]
        assert close((o["pos"][0], o["pos"][1], o["z"]), (x, y, z - B)), o["id"]


def test_spot_names_parse_like_snapshot(spec):
    """snapshot() turns spot_shelf3_b into 'shelf3' with rsplit; every spot must survive that."""
    for label in scene.spots(spec):
        assert label.startswith("spot_")
        surface = label[len("spot_"):].rsplit("_", 1)[0]
        assert surface, label


@pytest.mark.parametrize("type_name", sorted(registry.TYPES))
def test_every_type_builds(type_name):
    t = registry.get(type_name)
    for yaw in (0, 90, 30):
        o = t.new(f"x_{type_name}", (200, 200), yaw=yaw)
        assert schema.check_object(o) == []
        labels = [p["label"] for p in t.parts(o)]
        assert len(labels) == len(set(labels)) and all(l.startswith(o["id"]) for l in labels)
        for f in t.footprints(o):
            assert f[0] in ("rect", "circle") and f[-2] <= f[-1]
        for s in t.surfaces(o):
            for label, x, y, z in s["spots"]:
                assert label.startswith("spot_")


def test_schema_catches_errors(spec):
    bad = schema.clone(spec)
    bad["objects"].append(dict(bad["objects"][0]))
    bad["objects"].append({"id": "x", "type": "spaceship", "pos": [0, 0], "size": [1, 1, 1]})
    bad["objects"][2]["size"] = [117, 70, 900]
    rules = [(e["rule"], e["object"]) for e in schema.check(bad)]
    assert ("schema", "shelf") in rules            # duplicate id
    assert ("schema", "x") in rules                # unknown type
    assert ("size_range", "desk") in rules


def test_walkmap_unchanged():
    """The regression numbers recorded on the baseline commit (see DEVLOG.md)."""
    expect = {("adult", False): "0cebd7868f", ("adult", True): "1a99dfd177",
              ("child", False): "2c242755a4", ("child", True): "ecd2348c10",
              ("cat", False): "607dda4cb9", ("cat", True): "607dda4cb9"}
    for (body, side), h in expect.items():
        free, _, _ = walkmap.grid(walkmap.BODIES[body], sidestep=side)
        assert hashlib.sha1(walkmap.reachable(free).tobytes()).hexdigest()[:10] == h, (body, side)


SPATIAL_FILES = sorted(glob.glob(os.path.join(HERE, "spatial", "*.py")))


@pytest.mark.parametrize("path", SPATIAL_FILES, ids=os.path.basename)
def test_spatial_is_ue_safe(path):
    """Importable by Unreal's Python: parses as 3.9, imports only the standard library."""
    src = open(path, encoding="utf-8").read()
    tree = ast.parse(src, feature_version=(3, 9))
    banned = {"numpy", "unreal", "matplotlib", "anthropic"}
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            names = [node.module]
        for n in names:
            assert n.split(".")[0] not in banned, f"{os.path.basename(path)} imports {n}"
