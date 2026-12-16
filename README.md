# Spatially Intelligent Room

**A UE5 room prototype for visual change detection, body-aware spatial questions, and structured world editing.**

![Overhead view of the UE5 experimental room](PORTFOLIO_ASSETS/ue5_room/room_overhead_ue5_editor_2026-12-15.png)

[Two-page project presentation (PDF)](Spatially_Intelligent_Room.pdf) · [Editable HTML](Spatially_Intelligent_Room.html) · [Visual evidence index](PORTFOLIO_ASSETS/ASSET_INDEX.md)

## Project at a glance

This project explores two **independent** directions in the same experimental UE5 room:

1. **Visual perception and embodied affordances.** Given before/after UE5 captures, a vision-language model identifies moved, removed, or unchanged objects. Separate experiments ask what an adult, child, or cat could reach or do from particular viewpoints. The model sees images; the experiment scripts hold the ground truth.
2. **World Agent.** A language model reads a structured `Room Spec` and proposes edits as JSON operations. Python code applies those operations and checks simplified geometric and body-specific constraints before accepting a new state.

The two directions are **not connected end to end**. Visual judgments do not update the Room Spec, and edited Specs are not rendered back into UE5 by this repository. The UE screenshots show the fixed experimental room; the editing-stage images are plots derived from Specs. See [`PORTFOLIO_ASSETS/technical_architecture.svg`](PORTFOLIO_ASSETS/technical_architecture.svg).

## What is implemented

| Area | Current capability | Evidence |
|---|---|---|
| Spatial representation | One-room JSON Spec with named objects, type, pose, size, style, optional role/capabilities, generated parts, footprints, support surfaces, and placement spots. | [`spatial/schema.py`](spatial/schema.py), [`spatial/registry.py`](spatial/registry.py), [`spatial/scene.py`](spatial/scene.py), [`specs/room_v3.json`](specs/room_v3.json) |
| Editing | `add`, `remove`, `move`, `rotate`, `repurpose`; per-operation diffs, undo, item carrying when furniture moves, and a limited reuse rule. `resize` and `restyle` are disabled. | [`spatial/ops.py`](spatial/ops.py), [`tests/test_ops.py`](tests/test_ops.py) |
| Validation | Part collision, support, bounds/doorway, and adult/child/cat walking on a 5 cm grid. A separate platform-based climb check exists. These are simplified checks, not full physical simulation. | [`spatial/validators.py`](spatial/validators.py), [`spatial/walk.py`](spatial/walk.py), [`tests/test_validators.py`](tests/test_validators.py), [`tests/test_walk.py`](tests/test_walk.py) |
| Planner loop | A Claude model proposes complete operation plans. Rejected plans receive structured error feedback and may be retried. Plans, Specs, logs, and plots can be saved and replayed without an API call. | [`agent.py`](agent.py), [`edit_demo.py`](edit_demo.py), [`tests/test_agent.py`](tests/test_agent.py) |
| UE experiment | A fixed UE5 room builder and capture scripts for visual-change and body-view experiments. | [`ue_room.py`](ue_room.py), [`vlm_check.py`](vlm_check.py), [`body_check.py`](body_check.py) |

## Demonstration: creation → editing → adaptation

The reproducible three-stage sequence is a **reference-plan replay**, with checked-in plans under [`specs/plans/`](specs/plans/). It is a demonstration of the operation and validation pipeline, not a three-stage live model result.

| Stage | Human need and operation | Saved evidence |
|---|---|---|
| Creation | Furnish a small study and sitting room. The present brief specifies most furniture IDs, positions, rotations, and sizes. The reference plan adds 19 objects. | [Creation plot](PORTFOLIO_ASSETS/world_agent_replay/01_creation_layout.png), [log](PORTFOLIO_ASSETS/world_agent_replay/01_creation_log.json) |
| Continuous Editing | A friend visits for the weekend. The reference plan designates the existing sofa as a temporary guest bed and moves the coffee table to clear space: two existing objects counted as reused, none added. The guest-bed role is metadata; physical suitability was not tested. | [Editing plot](PORTFOLIO_ASSETS/world_agent_replay/02_editing_reuse.png), [plan](PORTFOLIO_ASSETS/world_agent_replay/02_editing_reference_plan.json), [log](PORTFOLIO_ASSETS/world_agent_replay/02_editing_log.json) |
| Embodied Adaptation | A scripted setup adds a low-shelf nook and a 25 cm threshold. The child walking check fails while the adult passes. A reference plan moves the threshold out of the entrance; the modeled walking targets then pass. The nook setup itself is scripted, not model-generated. | [Failed precheck](PORTFOLIO_ASSETS/world_agent_replay/03_adaptation_precheck_child_blocked.png), [repaired plot](PORTFOLIO_ASSETS/world_agent_replay/04_adaptation_repaired.png), [setup](PORTFOLIO_ASSETS/world_agent_replay/03_adaptation_scripted_setup.json), [log](PORTFOLIO_ASSETS/world_agent_replay/03_adaptation_log.json) |

**Live model evidence is narrower:** one saved Creation run was accepted in one attempt; an earlier Creation run contains three rejected attempts. No live Editing or Adaptation run is included here. See the [accepted live log](PORTFOLIO_ASSETS/world_agent_live_creation/creation_accepted_log.json) and [rejected-attempt log](PORTFOLIO_ASSETS/world_agent_live_creation/creation_rejected_attempts_log.json).

Repurposing a bookshelf as a room divider is an **illustrative future scenario**, not a demonstrated edit in the saved run.

## Experimental observations

- **Visual change detection, fixed viewpoint:** 20/20 saved trials scored correct, with no false positives: [results](results/vlm_fixed_view_results.json). The scorer and prompt are in [`vlm_check.py`](vlm_check.py).
- **Visual change detection, changed viewpoint:** 19/20 in one saved set and 98/100 in a larger set; the latter has two false positives on no-change trials: [20-trial results](results/vlm_shifted_view_20_results.json), [100-trial results](results/vlm_shifted_view_100_results.json). In [trial 007](PORTFOLIO_ASSETS/vlm_viewpoint_false_positive/), only the camera pose changed, but the model reported that `teal_box` moved. This is a concrete perception-to-state risk, not a measured causal explanation of why the model erred.
- **Body-affordance questions:** the original saved score was 184/223 against an always-first-option baseline of 122/223: [model score](results/body_original_score.json), [baseline](results/body_baseline_score.json). A later [ground-truth audit](results/body_ground_truth_audit.md) found that 66 questions should not be scored under the revised criteria. The 157-question filtered number was computed **after error review** and is exploratory, not independent validation.
- **Software regression:** the current automated suite passed **109 tests** in the reviewed Python environment. Tests cover baseline geometry export, operations/undo, walking-grid equivalence, validators, planner-loop behavior with a fake planner, and three-stage replay. They do not measure success on open-ended live requests. See [`tests/`](tests/).

## Run the Python demo

The repository contains the Python side and selected visual evidence. It does **not** contain the full UE5 project assets (`.uasset`) or an arbitrary Spec-to-UE scene builder. The replay below works without opening UE5 and does not call a model API.

The reviewed environment used Python 3.13.0 with `anthropic 2.4.0`, `matplotlib 3.11.2`, `numpy 2.5.4`, and `pytest 9.2.0`. Install the listed Python dependencies, then run:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pytest tests -q
python edit_demo.py --replay --runs-root ./runs
```

`runs/` is ignored by Git. Its new run directory contains `state.json` and per-stage `plan.json`, `spec.json`, `log.json`, and `plot.png`; Adaptation also writes `setup.json` and `plot_precheck.png`. The run uses the checked-in reference plans. See [`edit_demo.py`](edit_demo.py) and [`tests/test_agent.py`](tests/test_agent.py).

A fresh **live** planning run requires the user's own `ANTHROPIC_API_KEY`, invokes a paid external API, and has no guaranteed success on Editing or Adaptation:

```bash
export ANTHROPIC_API_KEY=YOUR_KEY
python edit_demo.py --new --runs-root ./runs
```

## Current limits and research questions

- **Visual state versus world state:** camera movement, occlusion, and uncertain observations can make a changed image look like a changed object. How should a persistent spatial representation record and reconcile such uncertainty? See [false-positive trial](PORTFOLIO_ASSETS/vlm_viewpoint_false_positive/).
- **Edited state versus rendered state:** current validation and plots are Spec-derived. Applying an arbitrary edited Spec to UE5 and verifying the resulting render is future work. See [`ue_room.py`](ue_room.py) and [`edit_demo.py`](edit_demo.py).
- **Function versus geometry:** passing collision, support, bounds, and walking checks does not establish that a room meets a person's needs, that a sofa is a safe bed, or that furniture is physically stable. See [`spatial/validators.py`](spatial/validators.py).
- **Generalization:** the prototype uses one rectangular room, finite object types, a highly specified Creation brief, and simplified body models. Multi-room scenes, object-part disassembly/reassembly, reach/grasp validation, and reliable open-ended multi-turn editing remain research directions.

## Repository map

```text
agent.py / edit_demo.py / plot.py    planner, demo runner, Spec-derived plots
spatial/                            representation, geometry, operations, validation
specs/                              baseline Room Spec and reference plans
ue_room.py / vlm_check.py            fixed UE room and visual-change experiment
body_check.py / walkmap.py           body questions and earlier walkability experiment
tests/                              offline regression suite
PORTFOLIO_ASSETS/                   selected visual evidence and provenance index
results/                            compact saved experimental scores and audit
Spatially_Intelligent_Room.pdf      two-page project presentation
```

The public repository is a **clean project snapshot**. Selected evidence retains provenance in [`PORTFOLIO_ASSETS/ASSET_INDEX.md`](PORTFOLIO_ASSETS/ASSET_INDEX.md); the full original UE project and raw run archive are outside this repository.
