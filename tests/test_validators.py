"""validators.py: collision -> support -> bounds/doorway -> walkability, in that order."""
import os
import sys

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from spatial import legacy_v3, ops, scene, schema, validators  # noqa: E402

TARGETS = [{"body": "adult", "object": "sofa"},
           {"body": "child", "object": "sofa"},
           {"body": "cat", "object": "coffee"}]


@pytest.fixture()
def v3():
    return schema.load(legacy_v3.OUT)


def rules(errs):
    return sorted({e["rule"] for e in errs})


def test_v3_passes_every_stage(v3):
    assert validators.collision(v3) == []
    assert validators.support(v3) == []
    assert validators.bounds(v3) == []
    assert validators.validate(v3, TARGETS) == []


def test_collision_between_parts_not_footprints(v3):
    """A stool put inside the sofa collides with it; the rug under everything does not."""
    spec, _ = ops.apply_op(v3, {"op": "add", "type": "stool", "id": "st", "pos": [250, 60]})
    errs = validators.collision(spec)
    assert len(errs) == 1
    e = errs[0]
    assert e["rule"] == "collision" and {e["object"]} | set(e["with_"]) == {"st", "sofa"}
    assert e["area_cm2"] > 0 and e["z_overlap"] > 0 and len(e["where"]) == 2
    assert all(o["type"] != "rug" for o in spec["objects"] if o["id"] in e["with_"])


def test_touching_parts_do_not_collide(v3):
    """Items rest exactly on boards and table tops: a shared z plane is not an overlap."""
    assert [o["id"] for o in scene.items(v3) if o.get("on")]
    assert validators.collision(v3) == []


def test_floating_item(v3):
    mug = scene.find(v3, "green_mug")
    del mug["on"]
    mug["z"] = 100
    e = validators.support(v3)
    assert len(e) == 1 and e[0]["rule"] == "support" and e[0]["object"] == "green_mug"
    assert e[0]["z"] == 100 and "floats" in e[0]["msg"]


def test_item_off_its_spot(v3):
    book = scene.find(v3, "red_book")
    book["pos"] = [462.5, 180]
    e = validators.support(v3)
    assert [x["rule"] for x in e] == ["support"] and e[0]["spot"] == "spot_shelf2_a"


def test_two_items_on_one_spot_and_a_missing_spot(v3):
    blue = scene.find(v3, "blue_book")
    blue["on"], blue["pos"], blue["z"] = "spot_shelf2_a", [462.5, 150.0], 80
    assert [x["rule"] for x in validators.support(v3)] == ["support"]
    assert "already holds" in validators.support(v3)[0]["msg"]

    v3 = schema.load(legacy_v3.OUT)
    scene.find(v3, "red_book")["on"] = "spot_moon"
    e = validators.support(v3)
    assert [x["rule"] for x in e] == ["support"] and "does not exist" in e[0]["msg"]


def test_wall_shelf_must_touch_a_wall(v3):
    shelf = scene.find(v3, "wall_shelf")
    shelf["pos"] = [300, 362.5]
    e = validators.support(v3)
    assert e[0]["rule"] == "support" and e[0]["object"] == "wall_shelf"
    assert "does not touch a wall" in e[0]["msg"]


def test_wall_shelf_needs_a_height(v3):
    scene.find(v3, "wall_shelf")["z"] = 0
    e = validators.support(v3)
    assert e[0]["rule"] == "support" and e[0]["object"] == "wall_shelf"
    assert "above the floor" in e[0]["msg"]


def test_floor_furniture_at_a_height(v3):
    scene.find(v3, "desk")["z"] = 10
    e = [x for x in validators.support(v3) if x["object"] == "desk"]
    assert len(e) == 1 and e[0]["rule"] == "support" and "floor mounted" in e[0]["msg"]


def test_doorway_and_bounds(v3):
    spec, _ = ops.apply_op(v3, {"op": "add", "type": "stool", "id": "in_door", "pos": [20, 70]})
    e = validators.bounds(spec)
    assert [x["rule"] for x in e] == ["doorway"] and e[0]["object"] == "in_door"
    spec, _ = ops.apply_op(v3, {"op": "add", "type": "stool", "id": "outside", "pos": [470, 400]})
    e = validators.bounds(spec)
    assert [x["rule"] for x in e] == ["bounds"] and "sticks out" in e[0]["msg"]


def test_nothing_is_taller_than_the_walls(v3):
    spec, _ = ops.apply_op(v3, {"op": "add", "type": "tall_shelf", "id": "giant", "pos": [250, 250]})
    scene.find(spec, "giant")["z"] = 165        # 165 + 255 > 270
    e = validators.bounds(spec)
    assert [x["rule"] for x in e] == ["bounds"] and e[0]["wall_h"] == 270


def test_stages_run_in_order_and_gate(v3):
    """Collision is reported alone; asking for everything still labels each error with its stage."""
    spec, _ = ops.apply_op(v3, {"op": "add", "type": "stool", "id": "st", "pos": [250, 60]})
    spec, _ = ops.apply_op(spec, {"op": "add", "type": "stool", "id": "in_door", "pos": [20, 70]})
    first = validators.validate(spec, TARGETS)
    assert first and all(e["stage"] == "collision" for e in first)
    assert {e["rule"] for e in first} == {"collision"}

    everything = validators.validate(spec, TARGETS, first_only=False)
    assert {"collision", "doorway"} <= {e["rule"] for e in everything}
    assert {"collision", "bounds"} <= {e["stage"] for e in everything}


def test_walk_errors_are_tagged_walk(v3):
    blocked, _ = ops.apply_op(v3, {"op": "add", "type": "tall_shelf", "id": "block",
                                   "pos": [250, 120], "yaw": 90})
    e = validators.validate(blocked, [{"body": "adult", "at": [250, 115]}])
    assert [x["rule"] for x in e] == ["walk"] and e[0]["stage"] == "walk"
