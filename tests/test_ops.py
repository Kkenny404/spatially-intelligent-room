"""Structured ops on the Room Spec: every op gives a diff that undoes exactly; the reuse rule."""
import os
import sys

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from spatial import legacy_v3, ops, scene, schema  # noqa: E402


@pytest.fixture()
def v3():
    return schema.load(legacy_v3.OUT)


def roundtrip(spec, op):
    new, diff = ops.apply_op(spec, op)
    assert schema.check(new) == []
    assert ops.undo(new, diff) == spec
    return new, diff


def item_spots_consistent(spec):
    """Every item with an 'on' spot sits exactly on that spot."""
    s = scene.spots(spec)
    for o in scene.items(spec):
        if o.get("on"):
            x, y, z = s[o["on"]]
            assert abs(o["pos"][0] - x) < 1e-3 and abs(o["pos"][1] - y) < 1e-3 and abs(o["z"] - z) < 1e-3, o["id"]


def test_add_with_auto_id_and_undo(v3):
    new, d = roundtrip(v3, {"op": "add", "type": "stool", "pos": [150, 300]})
    assert d["kind"] == "add" and d["id"] == "stool_1"
    o = scene.find(new, "stool_1")
    assert o["size"] == [35, 35, 45] and o["capabilities"] == ["sit", "step_up", "place_items"]
    new2, d2 = ops.apply_op(new, {"op": "add", "type": "stool", "pos": [150, 350]})
    assert d2["id"] == "stool_2"


def test_add_item_on_spot(v3):
    new, d = roundtrip(v3, {"op": "add", "type": "item", "id": "teapot", "on": "spot_coffee_2",
                            "size": [15, 15, 12], "params": {"shape": "sphere"}})
    item_spots_consistent(new)
    with pytest.raises(ops.OpError) as e:
        ops.apply_op(new, {"op": "add", "type": "item", "id": "cup", "on": "spot_coffee_2"})
    assert e.value.errors[0]["rule"] == "spot_taken"


def test_move_desk_carries_its_items(v3):
    on_desk = [o["id"] for o in ops.resting_on(v3, scene.find(v3, "desk"))]
    assert on_desk, "v3 has items on the desk"
    new, d = roundtrip(v3, {"op": "move", "id": "desk", "pos": [398.5, 300]})
    assert d["kind"] == "reuse"
    assert sorted(c["id"] for c in d["changes"][1:]) == sorted(on_desk)
    item_spots_consistent(new)


@pytest.mark.parametrize("yaw", [90, 180, 30])
def test_rotate_sofa_carries_items(v3, yaw):
    sofa = scene.find(v3, "sofa")
    new, d = roundtrip(v3, {"op": "rotate", "id": "sofa", "yaw": sofa.get("yaw", 0) + yaw})
    item_spots_consistent(new)


def test_move_item_between_spots_and_to_floor(v3):
    item = scene.items(v3)[0]
    free = [s for s in scene.spots(v3) if s not in {o.get("on") for o in scene.items(v3)}]
    new, d = roundtrip(v3, {"op": "move", "id": item["id"], "on": free[0]})
    assert d["kind"] == "edit"
    item_spots_consistent(new)
    new, d = roundtrip(v3, {"op": "move", "id": item["id"], "pos": [100, 300]})
    o = scene.find(new, item["id"])
    assert "on" not in o and o["z"] == scene.floor_height(new, 100, 300)


def test_repurpose_within_can_also(v3):
    spec, _ = ops.apply_op(v3, {"op": "add", "type": "stool", "id": "stool", "pos": [150, 300]})
    new, d = roundtrip(spec, {"op": "repurpose", "id": "stool", "role": "side table by the armchair",
                              "add_capabilities": ["side_table"], "remove_capabilities": ["sit"]})
    o = scene.find(new, "stool")
    assert o["role"] == "side table by the armchair" and o["capabilities"] == ["step_up", "place_items", "side_table"]
    with pytest.raises(ops.OpError) as e:
        ops.apply_op(spec, {"op": "repurpose", "id": "stool", "add_capabilities": ["light"]})
    assert e.value.errors[0]["rule"] == "repurpose" and "side_table" in e.value.errors[0]["allowed"]


def test_remove_refuses_when_items_rest_on_it(v3):
    with pytest.raises(ops.OpError) as e:
        ops.apply_op(v3, {"op": "remove", "id": "desk"})
    assert e.value.errors[0]["rule"] == "has_items" and e.value.errors[0]["items"]
    new, d = roundtrip(v3, {"op": "remove", "id": "desk", "items": "remove"})
    assert len(new["objects"]) == len(v3["objects"]) - len(d["changes"])


def test_keep_and_disabled_and_bad_params(v3):
    v3["objects"][0]["keep"] = True
    cases = [({"op": "move", "id": "shelf", "pos": [1, 2]}, "keep"),
             ({"op": "resize", "id": "desk", "size": [1, 2, 3]}, "op_disabled"),
             ({"op": "restyle", "id": "desk"}, "op_disabled"),
             ({"op": "move", "id": "nope", "pos": [1, 2]}, "op_param"),
             ({"op": "move", "id": "desk", "pos": [1]}, "op_param"),
             ({"op": "add", "type": "spaceship", "pos": [1, 2]}, "op_param"),
             ({"op": "add", "type": "stool", "id": "desk", "pos": [1, 2]}, "op_param"),
             ({"op": "add", "type": "stool", "pos": [1, 2], "size": [35, 35, 900]}, "size_range"),
             ({"op": "add", "type": "item", "on": "spot_moon_1"}, "op_param"),
             ({"op": "fly", "id": "desk"}, "op_param")]
    for op, rule in cases:
        with pytest.raises(ops.OpError) as e:
            ops.apply_op(v3, op)
        assert e.value.errors[0]["rule"] == rule, op


def test_reuse_rule_blocks_needless_add(v3):
    """v3 already has a side table: adding another one must reuse it or say why not."""
    add = {"op": "add", "type": "side_table", "pos": [200, 250]}
    with pytest.raises(ops.OpError) as e:
        ops.apply_plan(v3, [add])
    err = e.value.errors[0]
    assert err["rule"] == "reuse" and err["candidates"] == ["side_table"] and err["op_index"] == 0
    new, diffs, s = ops.apply_plan(v3, [dict(add, reuse_rejected={"side_table": "it holds the sofa lamp"})])
    assert s["add"] == 1 and s["reuse"] == 0


def test_reuse_stool_as_side_table(v3):
    spec, _ = ops.apply_op(v3, {"op": "add", "type": "stool", "id": "stool", "pos": [150, 300]})
    spec, _ = ops.apply_op(spec, {"op": "remove", "id": "side_table", "items": "remove"})
    with pytest.raises(ops.OpError) as e:
        ops.apply_plan(spec, [{"op": "add", "type": "side_table", "pos": [200, 250]}])
    assert e.value.errors[0]["candidates"] == ["stool"]
    plan = [{"op": "move", "id": "stool", "pos": [200, 250]},
            {"op": "repurpose", "id": "stool", "role": "side table", "add_capabilities": ["side_table"]}]
    new, diffs, s = ops.apply_plan(spec, plan, request="a side table by the sofa")
    assert (s["reuse"], s["add"], s["reuse_ids"]) == (1, 0, ["stool"])
    assert new["meta"]["version"] == spec["meta"]["version"] + 1
    assert new["meta"]["history"][-1]["request"] == "a side table by the sofa"
    assert ops.undo_plan(new, diffs) == spec


def test_explicit_need_matches_capabilities(v3):
    spec, _ = ops.apply_op(v3, {"op": "add", "type": "low_shelf", "id": "low", "pos": [250, 200]})
    with pytest.raises(ops.OpError) as e:
        ops.apply_plan(spec, [{"op": "add", "type": "tall_shelf", "need": "divider", "pos": [250, 300]}])
    assert e.value.errors[0]["candidates"] == ["low"]
    # moving it in the same plan counts as using it
    new, _, s = ops.apply_plan(spec, [{"op": "move", "id": "low", "pos": [250, 150]},
                                      {"op": "add", "type": "tall_shelf", "need": "divider", "pos": [250, 300]}])
    assert (s["reuse"], s["add"]) == (1, 1)


def test_plan_reports_all_errors_and_leaves_input_alone(v3):
    before = schema.clone(v3)
    plan = [{"op": "move", "id": "nope", "pos": [1, 2]},
            {"op": "move", "id": "desk", "pos": [300, 300]},
            {"op": "resize", "id": "desk"}]
    with pytest.raises(ops.OpError) as e:
        ops.apply_plan(v3, plan)
    assert [x["op_index"] for x in e.value.errors] == [0, 2]
    assert v3 == before


def test_moving_something_just_added_is_not_reuse(v3):
    new, diffs, s = ops.apply_plan(v3, [{"op": "add", "type": "cat_perch", "id": "perch", "pos": [100, 300]},
                                        {"op": "move", "id": "perch", "pos": [120, 300]}])
    assert (s["reuse"], s["add"], s["edit"]) == (0, 1, 1)
    assert ops.undo_plan(new, diffs) == v3
