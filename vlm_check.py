"""
vlm_check.py — runs OUTSIDE Unreal, in a normal terminal.

For every trial folder made by ue_room.run_trials():
  shows the vision model before.png + after.png (and nothing else from the ground truth
  except the names of the objects the character owns), asks what changed, then scores
  the answer against change.json.

Backends
  Claude:             export ANTHROPIC_API_KEY=...        python vlm_check.py RUN_DIR
  OpenAI-compatible:  export VLM_API_KEY=... VLM_BASE_URL=... VLM_MODEL=...
                      python vlm_check.py RUN_DIR --backend openai
                      (works with any OpenAI-compatible vision endpoint, e.g. Qwen-VL)

  Gemini:             export VLM_API_KEY=... VLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
                      python vlm_check.py RUN_DIR --backend openai --model <gemini model>
  GPT:                export VLM_API_KEY=...   (and unset VLM_BASE_URL)
                      python vlm_check.py RUN_DIR --backend openai --model <gpt model>

Each model's answers are cached as pred_<model>.json in each trial folder, and its scores go to
results_<model>.json, so several models can be compared on the same trials. --redo re-asks.
"""

import argparse
import base64
import glob
import json
import os
import re
import sys

PROMPT = """You are a character who lives in this room. The first image is what you saw before you left.
The second image is what you see now that you're back, {where}.
Things you own in this room: {names}

Did anything change while you were away? Possible changes: an object was moved somewhere else,
or an object is gone. There may also be no change at all.

Reply with JSON only, no other text:
{{"changes": [{{"object": "<one of the names above>", "type": "move" | "remove", "evidence": "<short>"}}]}}
Use an empty list if nothing changed."""


def b64(path):
    with open(path, "rb") as f:
        return base64.standard_b64encode(f.read()).decode()


def ask_claude(images, prompt, model, max_tokens=1024):
    import anthropic
    client = anthropic.Anthropic()
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64(p)}}
               for p in images]
    content.append({"type": "text", "text": prompt})
    msg = client.messages.create(model=model, max_tokens=max_tokens,
                                 messages=[{"role": "user", "content": content}])
    return "".join(block.text for block in msg.content if block.type == "text")


def ask_openai_compat(images, prompt, model, max_tokens=1024):
    from openai import OpenAI
    client = OpenAI(api_key=os.environ["VLM_API_KEY"], base_url=os.environ.get("VLM_BASE_URL"))
    content = [{"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64(p)}"}} for p in images]
    content.append({"type": "text", "text": prompt})
    resp = client.chat.completions.create(model=model, max_tokens=max_tokens,
                                          messages=[{"role": "user", "content": content}])
    return resp.choices[0].message.content


def parse_json(text):
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return {"changes": [], "parse_error": text}
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return {"changes": [], "parse_error": text}


def score(change, pred):
    """Returns dict of per-trial outcomes."""
    preds = [(str(c.get("object", "")).strip().lower(), str(c.get("type", "")).strip().lower())
             for c in pred.get("changes", [])]
    if change["type"] == "none":
        return {"kind": "none", "correct": len(preds) == 0, "false_positives": len(preds)}
    truth_obj = change["object"].lower()
    found_obj = any(o == truth_obj for o, _ in preds)
    found_both = any(o == truth_obj and t == change["type"] for o, t in preds)
    extra = sum(1 for o, _ in preds if o != truth_obj)
    return {"kind": change["type"], "correct": found_both, "object_found": found_obj, "false_positives": extra}


ROOM_BASE = 10.0      # must match BASE in ue_room.py
DESK_TOP = 75.0       # must match DESK_TOP in ue_room.py


def support_of(obj):
    """Where an object rests: floor, desk, shelf, wall, sofa, coffee ('shelf3' etc. are grouped as 'shelf').
    Uses the 'support' field written by ue_room.py; older runs fall back to a height rule (layout v1)."""
    if obj.get("support"):
        return re.sub(r"\d+$", "", obj["support"])
    bottom = obj["bounds_center"][2] - obj["bounds_extent"][2]
    if bottom < ROOM_BASE + 5:
        return "floor"
    if abs(bottom - (ROOM_BASE + DESK_TOP)) < 5:
        return "desk"
    return "shelf"


def support_breakdown(rows):
    """rows: (gt_before, change, pred). Misses and false alarms grouped by where the object rests.
    A false alarm = reporting an object that did not change. Its rate is per opportunity:
    every unchanged object in every trial is one chance to raise a false alarm."""
    stats = {}
    for gt, change, pred in rows:
        where = {o["label"].lower(): support_of(o) for o in gt}
        changed = (change.get("object") or "").lower()
        reported = {str(c.get("object", "")).strip().lower(): str(c.get("type", "")).strip().lower()
                    for c in pred.get("changes", [])}
        for label, sup in where.items():
            s = stats.setdefault(sup, {"changed": 0, "missed": 0, "unchanged": 0, "false_alarm": 0})
            if label == changed:
                s["changed"] += 1
                if reported.get(label) != change["type"]:
                    s["missed"] += 1
            else:
                s["unchanged"] += 1
                if label in reported:
                    s["false_alarm"] += 1

    def pct(a, b):
        return f"{a}/{b} ({100.0 * a / b:.1f}%)" if b else "-"

    print("\n=== by where the object rests ===")
    print(f"{'support':8s} {'missed or wrong type':>24s} {'false alarms':>22s}")
    order = ["floor", "sofa", "coffee", "side", "desk", "shelf", "wall"]
    for sup in order + sorted(k for k in stats if k not in order):
        if sup in stats:
            s = stats[sup]
            print(f"{sup:8s} {pct(s['missed'], s['changed']):>24s} {pct(s['false_alarm'], s['unchanged']):>22s}")
    return stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir", help="the SpatialRuns folder (contains trial_XXX/)")
    ap.add_argument("--backend", choices=["claude", "openai"], default="claude")
    ap.add_argument("--model", default=None)
    ap.add_argument("--redo", action="store_true")
    args = ap.parse_args()

    model = args.model or (os.environ.get("VLM_MODEL") if args.backend == "openai" else "claude-sonnet-5-5")
    if not model:
        sys.exit("No model given: use --model or set VLM_MODEL")
    ask = ask_claude if args.backend == "claude" else ask_openai_compat
    tag = re.sub(r"[^A-Za-z0-9._-]+", "_", model)   # each model keeps its own cached answers

    trials = sorted(glob.glob(os.path.join(args.run_dir, "trial_*")))
    if not trials:
        sys.exit(f"No trial_* folders in {args.run_dir}")

    results = []
    rows = []
    for t in trials:
        change = json.load(open(os.path.join(t, "change.json"), encoding="utf-8"))
        gt_before = json.load(open(os.path.join(t, "gt_before.json"), encoding="utf-8"))
        names = [o["label"] for o in gt_before]
        pred_path = os.path.join(t, f"pred_{tag}.json")
        where = "from the same spot"
        view_path = os.path.join(t, "view.json")
        if os.path.exists(view_path):
            v = json.load(open(view_path, encoding="utf-8"))
            if v["before"] != v["after"]:
                where = "standing in a different spot, so the room is seen from another angle"

        if os.path.exists(pred_path) and not args.redo:
            pred = json.load(open(pred_path, encoding="utf-8"))
        else:
            raw = ask([os.path.join(t, "before.png"), os.path.join(t, "after.png")],
                      PROMPT.format(names=", ".join(names), where=where), model)
            pred = parse_json(raw)
            pred["raw"] = raw
            json.dump(pred, open(pred_path, "w", encoding="utf-8"), indent=2, ensure_ascii=False)

        r = score(change, pred)
        r["trial"] = os.path.basename(t)
        results.append(r)
        rows.append((gt_before, change, pred))
        mark = "✓" if r["correct"] else "✗"
        print(f"{mark} {r['trial']}  truth={change['type']}:{change.get('object')}  "
              f"pred={[(c.get('object'), c.get('type')) for c in pred.get('changes', [])]}")

    def acc(rows):
        return f"{sum(r['correct'] for r in rows)}/{len(rows)}" if rows else "-"

    changed = [r for r in results if r["kind"] != "none"]
    print("\n=== summary ===")
    print(f"model: {model}")
    print(f"overall correct       : {acc(results)}")
    print(f"  move                : {acc([r for r in results if r['kind'] == 'move'])}")
    print(f"  remove              : {acc([r for r in results if r['kind'] == 'remove'])}")
    print(f"  no change (no FP)   : {acc([r for r in results if r['kind'] == 'none'])}")
    if changed:
        print(f"right object, any type: {sum(r['object_found'] for r in changed)}/{len(changed)}")
    print(f"false positives total : {sum(r['false_positives'] for r in results)}")
    support_breakdown(rows)

    json.dump(results, open(os.path.join(args.run_dir, f"results_{tag}.json"), "w", encoding="utf-8"), indent=2)

    import runlog
    info = runlog.run_info(args.run_dir)
    shifted = info.get("view_shift")
    if shifted is None:                      # older runs without run_info.json
        shifted = any(os.path.exists(os.path.join(t, "view.json")) and
                      json.load(open(os.path.join(t, "view.json")))["before"] != json.load(open(os.path.join(t, "view.json")))["after"]
                      for t in trials[:3])
    condition = f"{'换一个位置回来' if shifted else '同一视角回来'}；{len(results)} 组" + \
                (f"；seed {info['seed']}" if "seed" in info else "")
    runlog.record(args.run_dir, tag, "变化感知", model, sum(r["correct"] for r in results), len(results),
                  "固定视角（无身体）", condition)


if __name__ == "__main__":
    main()
