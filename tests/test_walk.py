"""walk.py: the same walkable grid as walkmap.py, wrapped as a validator the planner can read."""
import hashlib
import os
import sys

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import walkmap  # noqa: E402
from spatial import legacy_v3, ops, scene, schema, walk  # noqa: E402

# DEVLOG baseline, no floor boxes: (sha1, free cells, reachable cells)
BASELINE = {
    ("adult", False): ("0cebd7868f", 4170, 4170),
    ("adult", True): ("1a99dfd177", 5194, 5179),
    ("child", False): ("2c242755a4", 4715, 4711),
    ("child", True): ("ecd2348c10", 5726, 5688),
    ("cat", False): ("607dda4cb9", 7239, 7237),
    ("cat", True): ("607dda4cb9", 7239, 7237),
}

CHILD_WITH_BOXES = {False: ("1825e1482a", 4335, 4331), True: ("0e35f31fe5", 5506, 5468)}

TARGETS = [{"body": "adult", "object": "sofa"},
           {"body": "adult", "at": [250, 115]},
           {"body": "child", "object": "sofa"},
           {"body": "cat", "object": "coffee"}]


@pytest.fixture()
def v3():
    return schema.load(legacy_v3.OUT)


def floor_boxes(spec):
    """The floor boxes walkmap takes as an argument: the items lying on the floor."""
    out = []
    for o in scene.items(spec):
        if o["z"] <= 1.5:
            x, y = o["pos"]
            w, d, h = o["size"]
            out.append((x - w / 2, x + w / 2, y - d / 2, y + d / 2, o["z"] + h))
    return out


def sha(seen):
    return hashlib.sha1(walk.tobytes(seen)).hexdigest()[:10]


def test_bodies_match_walkmap():
    for name, body in walkmap.BODIES.items():
        assert all(walk.BODIES[name][k] == body[k] for k in ("radius", "side", "height", "step")), name
    assert set(walk.BODIES) == set(walkmap.BODIES)


@pytest.mark.parametrize("name", sorted(walkmap.BODIES))
@pytest.mark.parametrize("sidestep", [False, True])
@pytest.mark.parametrize("items", [False, True])
def test_grid_equals_walkmap(v3, name, sidestep, items):
    """Bit for bit, including where the two implementations use different hypot().

    items=True also draws the two boxes lying on the floor, which only the child has to walk
    around; the DEVLOG hashes were taken without them.
    """
    free, xs, ys = walk.grid(v3, walk.BODIES[name], sidestep=sidestep, include_items=items)
    wfree, wxs, wys = walkmap.grid(walkmap.BODIES[name], floor_boxes(v3) if items else (),
                                   sidestep=sidestep)
    assert (len(xs), len(ys)) == (len(wxs), len(wys))
    assert all(abs(a - b) < 1e-9 for a, b in zip(xs, wxs))
    assert all(abs(a - b) < 1e-9 for a, b in zip(ys, wys))
    differ = [(i, j) for i in range(len(xs)) for j in range(len(ys)) if free[i][j] != bool(wfree[i, j])]
    assert differ == []

    seen = walk.reachable(free)
    wseen = walkmap.reachable(wfree)
    differ = [(i, j) for i in range(len(xs)) for j in range(len(ys)) if seen[i][j] != bool(wseen[i, j])]
    assert differ == []
    n_free = sum(sum(1 for x in row if x) for row in free)
    n_seen = sum(sum(1 for x in row if x) for row in seen)
    if items and name == "child":   # the floor boxes only get in the child's way
        assert (sha(seen), n_free, n_seen) == CHILD_WITH_BOXES[sidestep]
    else:
        assert (sha(seen), n_free, n_seen) == BASELINE[(name, sidestep)]


def test_v3_is_walkable(v3):
    assert walk.check_walkable(v3, TARGETS) == []
    assert walk.check_walkable(v3, []) == []


def test_adult_must_sidestep_to_the_sofa_front(v3):
    free, xs, ys = walk.grid(v3, walk.BODIES["adult"])
    assert not walk.can_reach(walk.reachable(free), (250, 115))
    free, xs, ys = walk.grid(v3, walk.BODIES["adult"], sidestep=True)
    assert walk.can_reach(walk.reachable(free), (250, 115))
    # the child and the cat get there without side-stepping
    for name in ("child", "cat"):
        free, xs, ys = walk.grid(v3, walk.BODIES[name])
        assert walk.can_reach(walk.reachable(free), (250, 115)), name


def test_blocked_path_reports_body_target_and_pinch(v3):
    blocked, _ = ops.apply_op(v3, {"op": "add", "type": "tall_shelf", "id": "block",
                                   "pos": [250, 120], "yaw": 90})
    errs = walk.check_walkable(blocked, [{"body": "adult", "at": [250, 115]}])
    assert len(errs) == 1
    e = errs[0]
    assert e["rule"] == "walk" and e["body"] == "adult"
    assert e["need_cm"] == 50
    assert e["gap_cm"] == 0
    assert set(e["blocked_by"]) >= {"block", "coffee"}
    px, py = e["pinch"]
    assert 180 < px < 260 and 90 < py < 160, e["pinch"]
    # the cat walks over the sofa seat and still gets there
    assert walk.check_walkable(blocked, [{"body": "cat", "at": [250, 115]}]) == []


def test_unknown_body_and_empty_target(v3):
    e = walk.check_walkable(v3, [{"body": "dragon", "object": "sofa"}])
    assert [x["rule"] for x in e] == ["walk_body"]
    e = walk.check_walkable(v3, [{"body": "adult", "object": "nope"}])
    assert [x["rule"] for x in e] == ["walk_target"]


def test_check_walkable_names_the_target(v3):
    e = walk.check_walkable(v3, [{"body": "adult", "spot": "spot_sofa_1e"}])
    assert e and e[0]["target"] == "spot_sofa_1e"


# ---------------------------------------------------------------- climb

@pytest.fixture()
def perch(v3):
    spec, _ = ops.apply_op(v3, {"op": "add", "type": "cat_perch", "id": "perch", "pos": [100, 300]})
    return spec


def old_cat():
    return dict(walk.BODIES, old_cat=dict(walk.BODIES["cat"], jump_up=45))


def test_cat_reaches_the_perch(perch):
    goals = [{"body": "cat", "surface": "perch3"}, {"body": "cat", "spot": "spot_perch1_a"},
             {"body": "cat", "object": "perch"}]
    assert walk.check_climb(perch, goals) == []
    names = [(p["name"], p["z"]) for p in walk.platforms(perch) if p["object"] == "perch"]
    assert names == [("perch1", 55), ("perch2", 100), ("perch3", 140)]


def test_old_cat_cannot_climb_and_reports_where(perch):
    errs = walk.check_climb(perch, [{"body": "old_cat", "spot": "spot_perch1_a"},
                                    {"body": "old_cat", "surface": "perch3"}], bodies=old_cat())
    assert [e["rule"] for e in errs] == ["climb", "climb"]
    low = errs[0]
    assert (low["need_cm"], low["jump_up"]) == (55, 45)
    assert low["from"] == "coffee" and low["gap_cm"] > low["jump_far"] - 1
    assert "cm away" in low["msg"]
    high = errs[1]
    assert high["need_cm"] == 140 and high["rise_cm"] > 45
    assert "the highest surface it reaches" in high["msg"]


def test_a_stool_is_the_step_the_old_cat_needs(perch):
    fixed, _ = ops.apply_op(perch, {"op": "add", "type": "stool", "id": "step", "pos": [100, 255]})
    errs = walk.check_climb(fixed, [{"body": "old_cat", "spot": "spot_perch1_a"}], bodies=old_cat())
    assert errs == []
    # perch2 is only 45 cm above perch1, but perch3 sits right over it: no headroom to spring up
    errs = walk.check_climb(fixed, [{"body": "old_cat", "surface": "perch2"}], bodies=old_cat())
    assert len(errs) == 1
    assert errs[0]["covered_by"] == "perch3" and errs[0]["headroom_cm"] == 40
    assert "headroom" in errs[0]["msg"]


def test_shelf_boards_are_not_a_stairway(perch):
    """Boards 45 cm apart leave no headroom to spring up, so the cat tops out on the chair."""
    errs = walk.check_climb(perch, [{"body": "cat", "surface": "shelf_top"}])
    assert len(errs) == 1
    assert (errs[0]["need_cm"], errs[0]["reach_z"], errs[0]["from"]) == (255, 190, "chair_seat")


def test_climb_target_names_the_thing(perch):
    e = walk.check_climb(perch, [{"body": "cat", "surface": "perch_top"}])
    assert len(e) == 1 and e[0]["rule"] == "climb_target" and e[0]["target"] == "perch_top"
