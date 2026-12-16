"""agent.py / plot.py / edit_demo.py: the plan loop, run directories and replay, all offline."""
import json
import os
import sys

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import agent  # noqa: E402
import edit_demo  # noqa: E402
import plot  # noqa: E402
from spatial import legacy_v3, ops, registry, scene, schema, validators  # noqa: E402

TARGETS = [{"body": "adult", "object": "sofa"},
           {"body": "child", "object": "sofa"},
           {"body": "cat", "object": "coffee"}]


def reference_plan():
    with open(os.path.join(HERE, "specs", "plans", "creation.json"), encoding="utf-8") as f:
        return json.load(f)


def as_text(plan):
    return "Sure, here is the plan:\n```json\n" + json.dumps(plan) + "\n```\n"


class FakePlanner(object):
    """Stands in for the API client: hands out replies in order and records the conversation."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def complete(self, system, messages):
        self.calls.append([dict(m) for m in messages])
        if len(self.replies) > 1:
            text = self.replies.pop(0)
        else:
            text = self.replies[0]
        return text, {"api_retries": 0, "retry_log": [], "model": "fake",
                      "input_tokens": 1, "output_tokens": 1}


@pytest.fixture()
def shell():
    v3 = schema.load(legacy_v3.OUT)
    spec = schema.clone(v3)
    spec["objects"] = []
    spec["meta"] = {"schema": 1, "name": "shell", "version": 0, "source": "", "history": []}
    return spec


# ---------------------------------------------------------------- parsing

def test_parse_plan_takes_json_out_of_a_reply():
    plan = agent.parse_plan(as_text({"notes": "", "ops": []}))
    assert plan == {"notes": "", "ops": []}
    assert agent.parse_plan('{"ops": []}')["ops"] == []


@pytest.mark.parametrize("text", ["no json here", "{broken", '{"ops": 3}'])
def test_parse_plan_rejects_bad_replies(text):
    with pytest.raises(ValueError):
        agent.parse_plan(text)


# ---------------------------------------------------------------- the loop

def test_reference_plan_is_the_v3_room(shell):
    plan = reference_plan()
    assert len(plan["ops"]) == 19
    new, diffs, summary = ops.apply_plan(shell, plan["ops"], request="creation")
    assert validators.validate(new, TARGETS) == []
    v3 = schema.load(legacy_v3.OUT)
    assert [o["id"] for o in new["objects"]] == [o["id"] for o in v3["objects"]]
    assert ([(o["pos"], o.get("z"), o.get("on")) for o in new["objects"]] ==
            [(o["pos"], o.get("z"), o.get("on")) for o in v3["objects"]])
    assert (summary["add"], summary["reuse"], summary["remove"]) == (19, 0, 0)


def test_solve_accepts_the_first_good_plan(shell):
    saved = []
    got = agent.solve(shell, "furnish", TARGETS,
                      FakePlanner([as_text(reference_plan())]),
                      on_plan=lambda plan, n: saved.append((n, len(plan["ops"]))))
    assert saved == [(1, 19)]                    # written before it is applied
    assert [a["status"] for a in got["attempts"]] == ["accepted"]
    assert got["summary"]["add"] == 19
    assert validators.validate(got["spec"], TARGETS) == []


def test_solve_feeds_errors_back_and_accepts_the_second_plan(shell):
    bad = {"ops": [{"op": "add", "type": "stool", "id": "st", "pos": [250, 45]}]}
    fake = FakePlanner([as_text(bad), as_text(reference_plan())])
    got = agent.solve(shell, "furnish", TARGETS, fake)
    assert [a["status"] for a in got["attempts"]] == ["rejected", "accepted"]
    first = got["attempts"][0]
    assert first["errors"] and first["errors"][0]["rule"] in ("collision", "walk", "walk_target")
    # the second request carries the rejection back to the model
    last = fake.calls[-1]
    assert last[-1]["role"] == "user" and "rejected" in last[-1]["content"]


def test_solve_gives_up_after_max_attempts(shell):
    bad = {"ops": [{"op": "add", "type": "stool", "id": "st", "pos": [250, 45]}]}
    with pytest.raises(agent.PlanFailed) as info:
        agent.solve(shell, "furnish", TARGETS, FakePlanner([as_text(bad)]))
    assert len(info.value.attempts) == agent.MAX_PLAN_ATTEMPTS
    assert all(a["status"] == "rejected" for a in info.value.attempts)


def test_feedback_groups_repeats_by_rule():
    errors = [{"rule": "support", "object": "b%d" % n, "msg": "spot does not exist"} for n in range(19)]
    text = agent.feedback_prompt(errors)
    assert text.count("spot does not exist") == 1          # one full example, not 19 copies
    assert '"count": 19' in text and "b1" in text


def test_solve_survives_a_non_json_reply(shell):
    got = agent.solve(shell, "furnish", TARGETS,
                      FakePlanner(["I cannot help with that", as_text(reference_plan())]))
    assert got["attempts"][0]["errors"][0]["rule"] == "plan_json"
    assert got["attempts"][1]["status"] == "accepted"


# ---------------------------------------------------------------- planner wiring

def test_planner_needs_a_key_from_the_environment(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(SystemExit) as info:
        agent.Planner()
    assert "ANTHROPIC_API_KEY" in str(info.value)


def test_prompts_describe_the_room_and_the_types():
    system = agent.system_prompt()
    for piece in ("collision", "support", "bounds", "walkability", "reuse", "tall_shelf", "sofa"):
        assert piece in system
    user = agent.user_prompt({"meta": {}, "room": {}, "objects": []}, "furnish", TARGETS)
    assert "adult must reach sofa" in user and "cat must reach coffee" in user


def test_prompt_lists_every_type_its_params_and_style_slots():
    """The planner can only use what the prompt names: 15 types, their params, their style slots."""
    system = agent.system_prompt()
    for name in registry.TYPES:
        assert name in system, name
    slots = set()
    for name, t in registry.TYPES.items():
        slots |= set(t.style)
        assert json.dumps(t.params) in system or (not t.params and "{}" in system), name
    assert slots == {"main", "accent"}
    for slot in slots:
        assert slot in system, slot
    assert "params.shape is one of cube / cylinder / sphere / cone" in system
    assert "not \"color\"" in system
    assert "Spots exist only after" in system


def test_item_with_style_main_and_params_shape_passes_the_validators():
    v3 = schema.load(legacy_v3.OUT)
    spec, _ = ops.apply_op(v3, {"op": "add", "type": "item", "id": "ball",
                                "on": "spot_sofa_1", "size": [18, 18, 18],
                                "style": {"main": [0.9, 0.2, 0.1]},
                                "params": {"shape": "sphere"}})
    o = scene.find(spec, "ball")
    assert o["style"]["main"] == [0.9, 0.2, 0.1]
    assert o["params"]["shape"] == "sphere"
    assert validators.validate(spec, TARGETS) == []


# ---------------------------------------------------------------- run directories

def test_new_run_dir_adds_a_suffix(tmp_path):
    a = edit_demo.new_run_dir(str(tmp_path), "2026-13-13_edit_demo")
    b = edit_demo.new_run_dir(str(tmp_path), "2026-13-13_edit_demo")
    c = edit_demo.new_run_dir(str(tmp_path), "2026-13-13_edit_demo")
    assert [os.path.basename(p) for p in (a, b, c)] == [
        "2026-13-13_edit_demo", "2026-13-13_edit_demo_2", "2026-13-13_edit_demo_3"]
    assert all(os.path.isdir(p) for p in (a, b, c))


def _stage_dir(run_dir, index, name):
    return os.path.join(run_dir, "steps", "%d_%s" % (index, name))


def _log(run_dir, index, name):
    with open(os.path.join(_stage_dir(run_dir, index, name), "log.json"), encoding="utf-8") as f:
        return json.load(f)


def _state(run_dir):
    with open(os.path.join(run_dir, "state.json"), encoding="utf-8") as f:
        return json.load(f)


def test_replay_runs_all_three_stages_without_the_api(tmp_path):
    """Creation -> editing -> adaptation, each with its own plan/spec/log/plot, no key needed."""
    run_dir = edit_demo.new_run_dir(str(tmp_path), "run")
    edit_demo.run(run_dir, replay={})
    state = _state(run_dir)
    assert [s["name"] for s in state["stages"]] == ["creation", "editing", "adaptation"]
    assert state["chain"] == "replay" and "finished" in state
    for i, name in enumerate(("creation", "editing", "adaptation"), start=1):
        step = _stage_dir(run_dir, i, name)
        for f in ("plan.json", "spec.json", "log.json", "plot.png"):
            assert os.path.exists(os.path.join(step, f)), (name, f)
        assert _log(run_dir, i, name)["chain"] == "replay"

    creation = _log(run_dir, 1, "creation")
    assert creation["result"]["add"] == 19 and creation["precheck"] == []
    assert creation["attempts"][0]["status"] == "accepted"

    editing = _log(run_dir, 2, "editing")
    assert (editing["result"]["reuse"], editing["result"]["add"]) == (2, 0)
    assert "sofa" in editing["result"]["moved_existing"]

    adapt = _log(run_dir, 3, "adaptation")
    assert [e["body"] for e in adapt["precheck"]] == ["child"]
    assert adapt["setup"]["summary"]["add"] == 4 and adapt["setup"]["summary"]["reuse"] == 1
    assert os.path.exists(os.path.join(_stage_dir(run_dir, 3, "adaptation"), "setup.json"))
    assert os.path.getsize(os.path.join(_stage_dir(run_dir, 3, "adaptation"),
                                        "plot_precheck.png")) > 5000
    final = schema.load(os.path.join(_stage_dir(run_dir, 3, "adaptation"), "spec.json"))
    assert agent.validate_targets(final, edit_demo.nook_targets(final)) == []


def test_the_adaptation_precheck_is_the_child_at_the_threshold(tmp_path):
    """The threshold lets the adult step over and stops the child: the reported pinch is its edge."""
    run_dir = edit_demo.new_run_dir(str(tmp_path), "run")
    edit_demo.run(run_dir, replay={})
    e = _log(run_dir, 3, "adaptation")["precheck"][0]
    assert e["rule"] == "walk" and e["body"] == "child" and e["stage"] == "walk"
    assert e["need_cm"] == 36 and e["gap_cm"] == 0
    assert "threshold" in e["blocked_by"] and "nook_front" in e["blocked_by"]
    px, py = e["pinch"]
    assert 150 <= px <= 215 and 140 <= py <= 160, e["pinch"]        # the 60 cm entrance


def test_a_run_belongs_to_one_chain(tmp_path):
    run_dir = edit_demo.new_run_dir(str(tmp_path), "run")
    edit_demo.run(run_dir, replay={}, stages=[edit_demo.STAGES[0]])
    with pytest.raises(SystemExit) as info:
        edit_demo.run(run_dir, replay=None, stages=[edit_demo.STAGES[0]], planner=None)
    assert "replay run" in str(info.value)
    assert _state(run_dir)["chain"] == "replay"


def test_replay_from_another_runs_saved_plan(tmp_path):
    first = edit_demo.new_run_dir(str(tmp_path), "first")
    edit_demo.run(first, replay={})
    second = edit_demo.new_run_dir(str(tmp_path), "second")
    edit_demo.run(second, replay={"dir": first})
    for i, name in enumerate(("creation", "editing", "adaptation"), start=1):
        assert _log(second, i, name)["plan_source"].startswith("replay:")
    final = schema.load(os.path.join(_stage_dir(second, 3, "adaptation"), "spec.json"))
    assert agent.validate_targets(final, edit_demo.nook_targets(final)) == []


def test_a_finished_run_is_not_redone(tmp_path):
    run_dir = edit_demo.new_run_dir(str(tmp_path), "run")
    edit_demo.run(run_dir, replay={})
    mtime = os.path.getmtime(os.path.join(run_dir, "steps", "1_creation", "plot.png"))
    edit_demo.run(run_dir, replay={})
    assert os.path.getmtime(os.path.join(run_dir, "steps", "1_creation", "plot.png")) == mtime


def test_resume_applies_a_plan_left_on_disk_without_the_planner(tmp_path, shell):
    """A crash after the plan was written: the stage finishes from plan.json, no API call."""
    run_dir = edit_demo.new_run_dir(str(tmp_path), "run")
    step = _stage_dir(run_dir, 1, "creation")
    os.makedirs(step)
    with open(os.path.join(step, "plan.json"), "w", encoding="utf-8") as f:
        json.dump({"stage": "creation", "source": "model", "attempt": 1,
                   "plan": reference_plan()}, f)
    edit_demo.run(run_dir, replay=None, resume=True, planner=None, stages=[edit_demo.STAGES[0]])
    log = _log(run_dir, 1, "creation")
    assert log["attempts"][0]["resumed"] is True and log["result"]["add"] == 19


def test_stage_failure_still_writes_a_plot(tmp_path):
    """A rejected replay is visible: the log names the rules and a PNG is drawn with the failure."""
    run_dir = edit_demo.new_run_dir(str(tmp_path), "run")
    good = reference_plan()
    bad = {"notes": "collide", "ops": good["ops"] + [
        {"op": "add", "type": "stool", "id": "oops", "pos": [462, 210]}]}
    src = os.path.join(tmp_path, "src", "steps", "1_creation")
    os.makedirs(src)
    json.dump({"plan": bad}, open(os.path.join(src, "plan.json"), "w", encoding="utf-8"))
    with pytest.raises(SystemExit):
        edit_demo.run(run_dir, replay={"dir": os.path.dirname(os.path.dirname(src))})
    log = _log(run_dir, 1, "creation")
    assert "collision" in log["failure_rules"]
    assert os.path.getsize(os.path.join(_stage_dir(run_dir, 1, "creation"), "plot.png")) > 5000


def _nook_spec():
    """The replay chain up to the moment the household's nook is built."""
    base = edit_demo.base_spec()
    s1, _, _ = ops.apply_plan(base, reference_plan()["ops"], request="creation")
    with open(os.path.join(HERE, "specs", "plans", "editing.json"), encoding="utf-8") as f:
        editing = json.load(f)
    s2, _, _ = ops.apply_plan(s1, editing["ops"], request="editing")
    s3, _, _ = ops.apply_plan(s2, edit_demo.nook_setup(s2), request="setup", reuse_rule=False)
    return s3


def test_solve_carries_the_precheck_as_seed_errors():
    spec = _nook_spec()
    targets = edit_demo.nook_targets(spec)
    pre = agent.validate_targets(spec, targets)
    assert [e["body"] for e in pre] == ["child"]
    fix = {"ops": [{"op": "move", "id": "threshold", "pos": [180, 215]}]}
    fake = FakePlanner([as_text(fix)])
    got = agent.solve(spec, "fix the nook", targets, fake, seed_errors=pre)
    first = fake.calls[0][0]["content"]
    assert "already fails" in first and "\"child\"" in first and "walk" in first
    assert got["seed_errors"] == pre
    assert agent.validate_targets(got["spec"], edit_demo.nook_targets(got["spec"])) == []


def test_defaults_used_lists_the_params_the_plan_left_out():
    plan = {"ops": [{"op": "add", "type": "tall_shelf", "id": "s", "pos": [100, 100]},
                    {"op": "add", "type": "stool", "id": "t", "pos": [200, 100],
                     "params": {"thick": 4}},
                    {"op": "move", "id": "sofa", "pos": [250, 45]}]}
    used = agent.defaults_used(plan)
    assert used["s"] == ["boards", "spot_y", "thick"]
    assert used["t"] == ["leg", "spots"]
    assert agent.defaults_used({"ops": []}) == {}


def test_plot_marks_validator_failures(tmp_path, shell):
    new, _, _ = ops.apply_plan(shell, reference_plan()["ops"])
    blocked, _ = ops.apply_op(new, {"op": "add", "type": "tall_shelf", "id": "block",
                                    "pos": [250, 120], "yaw": 90})
    errors = validators.validate(blocked, [{"body": "adult", "at": [250, 115]}])
    assert errors and errors[0]["rule"] == "walk"
    out = plot.draw(str(tmp_path / "fail.png"), blocked, [], errors, [{"body": "adult", "at": [250, 115]}],
                    title="test", note="one failure")
    assert os.path.getsize(out) > 5000
