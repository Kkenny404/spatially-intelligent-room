"""
edit_demo.py — run the three-stage room demo (Creation / Continuous Editing / Embodied Adaptation),
or replay saved plans without the API.

Terminal side only. Every stage writes, immediately: plan.json (the moment a plan exists), then
spec.json / log.json / plot.png; state.json marks progress, so an interrupted run can be resumed
(and a stage whose plan made it to disk is re-applied, not re-asked).

    python3 edit_demo.py                          # live, resumes today's unfinished run
    python3 edit_demo.py --stage creation
    python3 edit_demo.py --new                    # always start a fresh run directory
    python3 edit_demo.py --replay                 # no API: specs/plans/<stage>.json
    python3 edit_demo.py --replay RUN_DIR         # no API: that run's saved plan.json files

Output goes to MyProject/Saved/SpatialRuns/<YYYY-MM-DD>_edit_demo[_2...]/ — never into Content/.
"""
import argparse
import datetime
import json
import os
import time

import agent
import plot
from spatial import legacy_v3, ops, scene, schema, validators

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_RUNS = os.path.abspath(os.path.join(HERE, "..", "..", "Saved", "SpatialRuns"))
PLAN_DIR = os.path.join(HERE, "specs", "plans")

CREATION_BRIEF = """Furnish this empty room as a small study and sitting room.
Room: 480 cm deep (x) by 420 cm wide (y). The door is in the x = 0 wall at y 30-110; x = 480 is the
back wall, y = 0 the left wall, y = 420 the right wall.
Add these pieces exactly as given — the ids, pos, yaw and size below are the mockup, so do not rotate
or resize them:
- tall bookshelf, id "shelf": type tall_shelf, pos [462.5, 210], yaw 0, size [35, 180, 255]
  (flat against the back wall);
- wall shelf, id "wall_shelf": type wall_shelf, pos [468.5, 362.5], z 187, yaw 0, size [23, 105, 3],
  params {"spot_name": "wall"} (so its spots are spot_wall_a and spot_wall_b);
- desk, id "desk": pos [398.5, 380], yaw 0, size [117, 70, 75];
- chair, id "chair": pos [396, 318], yaw 115, size [40, 40, 90] (turned to face the desk);
- rug, id "rug": pos [250, 165], yaw 0, size [210, 210, 1];
- sofa, id "sofa": pos [250, 45], yaw 0, size [200, 90, 85] (back to the y = 0 wall, facing +y);
- coffee table, id "coffee": pos [250, 170], yaw 0, size [90, 60, 45];
- side table, id "side_table": pos [382.5, 32.5], yaw 0, size [45, 45, 55];
- floor lamp, id "lamp": pos [445, 30], yaw 0, size [36, 36, 165].
Keep each type's default style and params unless you want to change them.
Then add these items, in this order, on the spots the furniture creates (ops are applied in order):
- "red_book" on spot_shelf2_a, "blue_book" on spot_shelf2_b, "yellow_box" on spot_shelf3_c,
  "lime_book" on spot_shelf5_b — items, any of the four allowed shapes;
- "purple_vase" on spot_wall_b;
- "green_mug" on spot_desk_1, "pink_cone" on spot_coffee_1, "orange_ball" on spot_sofa_2;
- "teal_box" at [170, 245] z 1, "brown_box" at [250, 360] on the floor (z 0).
Use these ids exactly; the demo checks them."""

CREATION_TARGETS = [{"body": "adult", "object": "sofa"},
                    {"body": "child", "object": "sofa"}]

EDITING_BRIEF = """Friends are staying for the weekend, and one of them sleeps in this room.
The sofa becomes a guest bed for two nights. Make the space around the sofa work as a sleeping place:
- keep the sofa where it is (it is the bed) and repurpose it accordingly;
- move the coffee table away from the sofa, to the far side of the room near the desk;
- a side table beside the bed helps, but move something that is already here instead of adding;
- do not add any furniture if you can avoid it, and do not add a bed (there is no bed type).
Keep the room walkable: an adult and a child must both still get from the door to the sofa."""

EDITING_TARGETS = [{"body": "adult", "object": "sofa"},
                   {"body": "child", "object": "sofa"}]

ADAPTATION_BRIEF = """The household has built a sleeping nook for the guest: three low shelves around
the sofa bed, one 60 cm entrance, and a 25 cm box lying across that entrance as a threshold. The child
can no longer get into the nook. Keep the nook exactly as it is built (the shelves and their gap are
deliberate) and make the sleeping place reachable for the child again, reusing what is there instead
of buying something new. An adult must still get in as well."""


def nook_targets(spec):
    """The point just inside the nook's entrance: inside only if the body can cross the threshold."""
    pts = scene.outline(spec, scene.find(spec, "sofa"))
    x0 = min(p[0] for p in pts)
    y1 = max(p[1] for p in pts)
    at = [round(x0 + 60, 1), round(y1 + 25, 1)]
    return [{"body": "adult", "name": "the sleeping nook", "at": at},
            {"body": "child", "name": "the sleeping nook", "at": at}]


def nook_setup(spec):
    """The household's adaptation (script side, not the planner): a low-shelf nook around the bed.

    Three low shelves enclose the sofa and leave one 60 cm entrance; a 25 cm box lies across it. Both
    bodies fit through the width, but only the adult's step height (35 cm) clears the box, so the
    child fails the walk check and the planner has to fix it. Built from the sofa's actual outline,
    so it follows the bed wherever the editing stage left it.
    """
    pts = scene.outline(spec, scene.find(spec, "sofa"))
    x0, x1 = min(p[0] for p in pts), max(p[0] for p in pts)
    y0, y1 = min(p[1] for p in pts), max(p[1] for p in pts)
    depth = 52.5                                   # clear floor between the bed and the front shelf
    length = (y1 - y0) + depth + 2.5               # side shelves run a little past the front shelf
    front_y = y1 + depth + 17.5
    out = []
    if any(o["id"] == "side_table" for o in spec["objects"]):
        out.append({"op": "move", "id": "side_table",
                    "pos": [round(x1 + 50, 1), round(y1 + 110, 1)]})
    out += [
        {"op": "add", "type": "low_shelf", "id": "nook_left",
         "pos": [round(x0 - 17.5, 1), round(y0 + length / 2, 1)], "size": [35, round(length, 1), 90]},
        {"op": "add", "type": "low_shelf", "id": "nook_right",
         "pos": [round(x1 + 17.5, 1), round(y0 + length / 2, 1)], "size": [35, round(length, 1), 90]},
        {"op": "add", "type": "low_shelf", "id": "nook_front",
         "pos": [round((x0 + 60 + x1) / 2, 1), round(front_y, 1)], "size": [round(x1 - x0 - 60, 1), 35, 90]},
        {"op": "add", "type": "item", "id": "threshold",
         "pos": [round(x0 + 30, 1), round(front_y, 1)], "z": 0, "size": [60, 25, 25]},
    ]
    return out


STAGES = [
    {"name": "creation", "brief": CREATION_BRIEF, "targets": CREATION_TARGETS},
    {"name": "editing", "brief": EDITING_BRIEF, "targets": EDITING_TARGETS},
    {"name": "adaptation", "brief": ADAPTATION_BRIEF, "targets": nook_targets,
     "setup": nook_setup, "precheck": True},
]


def _targets_of(stage, spec):
    """A stage's targets: a fixed list, or a function of the spec (points that follow the nook)."""
    t = stage["targets"]
    return t(spec) if callable(t) else t


# ---------------------------------------------------------------- paths and state

def new_run_dir(root, stem):
    """<root>/<stem>, then <stem>_2, _3 ... — an existing run is never written into."""
    path = os.path.join(root, stem)
    if os.path.exists(path):
        n = 2
        while os.path.exists("%s_%d" % (path, n)):
            n += 1
        path = "%s_%d" % (path, n)
    os.makedirs(path)
    return path


def load_state(run_dir):
    p = os.path.join(run_dir, "state.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    return {"created": datetime.datetime.now().isoformat(timespec="seconds"), "stages": []}


def save_state(run_dir, state):
    with open(os.path.join(run_dir, "state.json"), "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1, ensure_ascii=False)


def _stage_state(state, name):
    for s in state["stages"]:
        if s["name"] == name:
            return s
    return None


def find_unfinished_run(root, stem):
    """The newest <stem>[_n] directory under root whose state says not every stage is done."""
    if not os.path.isdir(root):
        return None
    best, best_n = None, 0
    for name in os.listdir(root):
        if name == stem or (name.startswith(stem + "_") and name[len(stem) + 1:].isdigit()):
            n = 1 if name == stem else int(name[len(stem) + 1:])
            p = os.path.join(root, name)
            st = load_state(p)
            done = {s["name"] for s in st.get("stages", []) if s.get("status") == "done"}
            if set(s["name"] for s in STAGES) <= done:
                continue
            if n >= best_n:
                best, best_n = p, n
    return best


# ---------------------------------------------------------------- spec IO

def base_spec():
    """The v3 room's walls and door with no objects: Creation starts here."""
    v3 = schema.load(legacy_v3.OUT)
    spec = schema.clone(v3)
    spec["objects"] = []
    spec["meta"] = {"schema": v3["meta"].get("schema", 1), "name": "edit_demo_creation",
                    "version": 0, "source": "v3 room shell, empty objects", "history": []}
    return spec


def _step_dir(run_dir, index, name):
    return os.path.join(run_dir, "steps", "%d_%s" % (index, name))


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _write_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False, default=str)


def _summary_line(summary, errors):
    if summary is None:
        return "plan not applied: %d error(s)" % len(errors)
    moved = summary.get("reuse_ids") or []
    line = ("reuse %d | add %d | remove %d | edit %d"
            % (summary["reuse"], summary["add"], summary["remove"], summary["edit"]))
    line += " | moved existing: " + (", ".join(moved) if moved else "none")
    if errors:
        line += " | %d validator failure(s)" % len(errors)
    return line


def _prepare(spec, stage):
    """Apply the stage's scripted setup (if any), then precheck it. Returns (spec, setup, precheck).

    The setup is the world changing under the planner's feet (the household builds a nook); the
    precheck is what that change breaks. Both are logged, and the precheck errors are shown to the
    model as the first thing it has to fix.
    """
    fn = stage.get("setup")
    if not fn:
        return spec, None, []
    setup_ops = fn(spec)
    new, diffs, summary = ops.apply_plan(spec, setup_ops, request="setup: " + stage["name"],
                                         reuse_rule=False)
    pre = agent.validate_targets(new, _targets_of(stage, new)) if stage.get("precheck") else []
    return new, {"ops": setup_ops, "diffs": diffs, "summary": summary}, pre


def _write_step(step_dir, index, stage, targets, chain, plan_source, attempts, new_spec, diffs,
                summary, errors, base, setup=None, precheck=(), defaults=None):
    """spec / log / plot for one stage. Written after the plan, whatever the outcome."""
    spec_path = os.path.join(step_dir, "spec.json")
    log_path = os.path.join(step_dir, "log.json")
    png_path = os.path.join(step_dir, "plot.png")
    result = None
    if summary is not None:
        result = {"reuse": summary["reuse"], "add": summary["add"],
                  "remove": summary["remove"], "edit": summary["edit"],
                  "reuse_ids": summary.get("reuse_ids", []), "add_ids": summary.get("add_ids", []),
                  "remove_ids": summary.get("remove_ids", []),
                  "moved_existing": summary.get("reuse_ids", []),
                  "errors": errors}
        schema.save(new_spec, spec_path)
    reason = ", ".join(sorted({e["rule"] for e in errors})) if errors else "none"
    setup_rec = None
    if setup is not None:
        setup_rec = {"ops": setup["ops"], "summary": setup["summary"],
                     "text": [d["text"] for d in setup["diffs"]]}
    log = {"stage": stage["name"], "index": index, "chain": chain, "request": stage["brief"],
           "targets": targets, "plan_source": plan_source,
           "setup": setup_rec, "precheck": list(precheck),
           "defaults_used": defaults or {},
           "attempts": attempts, "result": result, "failure_rules": reason,
           "elapsed_s": None}
    _write_json(log_path, log)
    note = _summary_line(summary, errors)
    if precheck:
        note += " | precheck %d error(s) fixed by this plan" % len(precheck)
    plot.draw(png_path, new_spec if new_spec is not None else base, diffs or (), errors,
              targets, title="%d. %s" % (index, stage["name"]), note=note)
    return log, log_path, png_path


def _write_setup_plot(step_dir, index, stage, targets, spec, setup, precheck):
    """The 'before the fix' picture: what the setup built and what it broke."""
    _write_json(os.path.join(step_dir, "setup.json"),
                {"ops": setup["ops"], "summary": setup["summary"],
                 "text": [d["text"] for d in setup["diffs"]]})
    plot.draw(os.path.join(step_dir, "plot_precheck.png"), spec, setup["diffs"], precheck,
              targets, title="%d. %s - before the fix" % (index, stage["name"]),
              note="precheck: " + (", ".join(sorted({e["rule"] for e in precheck}))
                                   + " (%d)" % len(precheck) if precheck else "clean"))


def _plan_paths(source_dir, index, name):
    p = os.path.join(source_dir, "steps", "%d_%s" % (index, name), "plan.json")
    return p if os.path.exists(p) else None


# ---------------------------------------------------------------- stages

def replay_stage(stage, index, run_dir, spec, source):
    """Apply a saved plan. No API, no key. Writes everything, then raises if it fails."""
    step_dir = _step_dir(run_dir, index, stage["name"])
    os.makedirs(step_dir, exist_ok=True)
    if source.get("dir"):
        p = _plan_paths(source["dir"], index, stage["name"])
        if p is None:
            raise SystemExit("No saved plan for stage '%s' in %s" % (stage["name"], source["dir"]))
        saved = _read_json(p)
        plan = saved.get("plan", saved)
        plan_source = "replay:%s" % p
    else:
        p = os.path.join(PLAN_DIR, stage["name"] + ".json")
        if not os.path.exists(p):
            raise SystemExit("No reference plan at %s" % p)
        plan = _read_json(p)
        plan_source = "reference:%s" % p
    _write_json(os.path.join(step_dir, "plan.json"),
                {"stage": stage["name"], "source": plan_source, "attempt": 1, "plan": plan})

    t0 = time.time()
    base, setup, precheck = _prepare(spec, stage)
    targets = _targets_of(stage, base)
    if setup is not None:
        _write_setup_plot(step_dir, index, stage, targets, base, setup, precheck)
    attempts, new_spec, diffs, summary, errors = [], None, [], None, []
    try:
        new_spec, diffs, summary = ops.apply_plan(base, plan["ops"], request=stage["brief"])
    except ops.OpError as e:
        errors = e.errors
    else:
        errors = agent.validate_targets(new_spec, targets)
    attempts.append({"n": 1, "api_retries": 0, "retry_log": [], "status":
                     "accepted" if not errors else "rejected", "errors": errors, "plan": plan,
                     "summary": summary})
    log, log_path, png_path = _write_step(step_dir, index, stage, targets, "replay", plan_source,
                                          attempts, new_spec, diffs, summary, errors, base,
                                          setup=setup, precheck=precheck,
                                          defaults=agent.defaults_used(plan))
    log["elapsed_s"] = round(time.time() - t0, 2)
    _write_json(log_path, log)
    if errors:
        raise SystemExit("Replay of '%s' failed (%d errors, rules: %s). See %s"
                         % (stage["name"], len(errors),
                            ", ".join(sorted({e["rule"] for e in errors})), log_path))
    return new_spec, log


def live_stage(stage, index, run_dir, spec, planner, resume):
    """Ask the model for a plan; reuse one already on disk if the previous run stopped after it."""
    step_dir = _step_dir(run_dir, index, stage["name"])
    os.makedirs(step_dir, exist_ok=True)
    plan_path = os.path.join(step_dir, "plan.json")
    attempts = []
    t0 = time.time()

    def on_plan(plan, n):
        _write_json(plan_path, {"stage": stage["name"], "source": "model", "attempt": n,
                                "plan": plan})

    if resume and os.path.exists(plan_path):
        saved = _read_json(plan_path)
        plan = saved.get("plan") or saved
        base, setup, precheck = _prepare(spec, stage)
        targets = _targets_of(stage, base)
        if setup is not None:
            _write_setup_plot(step_dir, index, stage, targets, base, setup, precheck)
        try:
            new, diffs, summary = ops.apply_plan(base, plan["ops"], request=stage["brief"])
        except ops.OpError as e:
            errors = e.errors
        else:
            errors = agent.validate_targets(new, targets)
            if not errors:
                attempts.append({"n": 0, "api_retries": 0, "retry_log": [], "status": "accepted",
                                 "resumed": True, "errors": [], "plan": plan, "summary": summary})
                log, log_path, _ = _write_step(step_dir, index, stage, targets, "live",
                                               "resume:%s" % plan_path, attempts, new, diffs,
                                               summary, [], base, setup=setup, precheck=precheck,
                                               defaults=agent.defaults_used(plan))
                log["elapsed_s"] = round(time.time() - t0, 2)
                _write_json(log_path, log)
                return new, log

    base, setup, precheck = _prepare(spec, stage)
    targets = _targets_of(stage, base)
    if setup is not None:
        _write_setup_plot(step_dir, index, stage, targets, base, setup, precheck)
    try:
        got = agent.solve(base, stage["brief"], targets, planner, on_plan=on_plan,
                          notes=stage.get("notes", ""), seed_errors=precheck)
    except agent.PlanFailed as e:
        attempts += e.attempts
        last = e.attempts[-1]["errors"] if e.attempts else []
        _write_step(step_dir, index, stage, targets, "live", "model", attempts, None, [], None,
                    last, base, setup=setup, precheck=precheck)
        raise

    attempts += got["attempts"]
    log, log_path, _ = _write_step(step_dir, index, stage, targets, "live", "model", attempts,
                                   got["spec"], got["diffs"], got["summary"], [], base,
                                   setup=setup, precheck=precheck,
                                   defaults=agent.defaults_used(got["plan"]))
    log["elapsed_s"] = round(time.time() - t0, 2)
    _write_json(log_path, log)
    return got["spec"], log


# ---------------------------------------------------------------- driver

def run(run_dir, replay=None, stages=None, resume=False, planner=None):
    """Run the stages in order into run_dir. replay = None (live) | {} (reference) | {"dir": ...}.

    A run directory belongs to one chain: live plans come from the model, replay plans come from
    specs/plans (or another run). The two are never mixed, because a live creation spec differs from
    the reference one and the later plans are written against the chain they belong to.
    """
    chain = "replay" if replay is not None else "live"
    wanted = [s["name"] for s in stages] if stages else None
    state = load_state(run_dir)
    if state.get("chain") and state["chain"] != chain:
        raise SystemExit("%s is a %s run; start a fresh directory for a %s run (--new)."
                         % (run_dir, state["chain"], chain))
    state["chain"] = chain
    save_state(run_dir, state)
    spec = base_spec()
    for index, stage in enumerate(STAGES, start=1):
        if wanted and stage["name"] not in wanted:
            continue
        st = _stage_state(state, stage["name"])
        if st and st.get("status") == "done":
            spec = schema.load(os.path.join(_step_dir(run_dir, index, stage["name"]), "spec.json"))
            print("[%d] %s: already done, loaded from disk" % (index, stage["name"]))
            continue
        print("[%d] %s ..." % (index, stage["name"]))
        if replay is not None:
            spec, log = replay_stage(stage, index, run_dir, spec, replay)
        else:
            spec, log = live_stage(stage, index, run_dir, spec, planner, resume)
        st = _stage_state(state, stage["name"])
        entry = {"name": stage["name"], "index": index, "status": "done",
                 "dir": "steps/%d_%s" % (index, stage["name"]),
                 "spec_version": spec.get("meta", {}).get("version")}
        if st:
            st.update(entry)
        else:
            state["stages"].append(entry)
        save_state(run_dir, state)
        res = log.get("result")
        if res:
            line = ("reuse %d | add %d | remove %d | edit %d | moved existing: %s"
                    % (res["reuse"], res["add"], res["remove"], res["edit"],
                       ", ".join(res["moved_existing"]) or "none"))
            if log.get("precheck"):
                line += " | precheck %d -> fixed" % len(log["precheck"])
            if log.get("defaults_used"):
                line += " | defaults: " + ", ".join(sorted(log["defaults_used"]))
            print("    " + line)
        else:
            print("    failed (%s), see %s" % (log.get("failure_rules"), log.get("plan_source")))
    done = {s["name"] for s in state["stages"] if s.get("status") == "done"}
    if all(s["name"] in done for s in STAGES):
        state["finished"] = datetime.datetime.now().isoformat(timespec="seconds")
        save_state(run_dir, state)
    return run_dir


def main(argv=None):
    ap = argparse.ArgumentParser(description="Room Spec agent demo: creation / editing / adaptation.")
    ap.add_argument("--stage", action="append", choices=[s["name"] for s in STAGES],
                    help="only this stage (repeatable)")
    ap.add_argument("--replay", nargs="?", const="", default=None, metavar="RUN_DIR",
                    help="replay saved plans without the API (RUN_DIR = a previous run; "
                         "no argument = specs/plans/)")
    ap.add_argument("--run", default=None, help="continue in this run directory")
    ap.add_argument("--new", action="store_true", help="start a fresh run even if today's is unfinished")
    ap.add_argument("--runs-root", default=DEFAULT_RUNS)
    args = ap.parse_args(argv)

    today = datetime.date.today().isoformat()
    if args.replay is not None:
        replay = {"dir": os.path.abspath(args.replay)} if args.replay else {}
        run_dir = new_run_dir(args.runs_root, today + "_edit_demo_replay")
        resume, planner = False, None
    else:
        replay = None
        planner = agent.Planner()             # before any directory exists: no key, no empty run dir
        if args.run:
            run_dir = os.path.abspath(args.run)
            os.makedirs(run_dir, exist_ok=True)
            resume = os.path.exists(os.path.join(run_dir, "state.json"))
        else:
            unfinished = None if args.new else find_unfinished_run(args.runs_root,
                                                                   today + "_edit_demo")
            if unfinished:
                run_dir, resume = unfinished, True
            else:
                run_dir, resume = new_run_dir(args.runs_root, today + "_edit_demo"), False
    os.makedirs(run_dir, exist_ok=True)
    print("run:", run_dir)
    stages = [s for s in STAGES if not args.stage or s["name"] in args.stage]
    try:
        run(run_dir, replay=replay, stages=stages, resume=resume, planner=planner)
    except agent.PlanFailed as e:
        last = e.attempts[-1] if e.attempts else {}
        rules = sorted({x["rule"] for x in last.get("errors", [])})
        print("no plan was accepted after %d attempts (%s)."
              % (len(e.attempts), ", ".join(rules) or "no errors"))
        print("the attempts are in %s" % run_dir)
        return 1
    print("done:", run_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
