"""
save_case.py — keep a representative success or failure, ready for the SOP, portfolio or an email.

Copies one case into SpatialRuns/_cases/<run>__<item>__<label>/ with its pictures and a case.md that
spells out what was true, what the model said and why, plus your own note.

Change-detection trial (a trial_XXX folder):
    python save_case.py ".../SpatialRuns/2026-11-12_change_shift/trial_007" --label fail \
        --note "视差：近处的地面物品被误判为移动"
Body-experiment view (a <body>/<place>.png or .json):
    python save_case.py ".../SpatialRuns/2026-11-12_body/adult/door.png" --label fail \
        --note "没注意到椅子挡住了去拿花瓶的路"
"""

import argparse
import datetime
import glob
import json
import os
import shutil
import sys


def load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def change_case(trial, out):
    lines = []
    for f in ("before.png", "after.png", "diff.png", "change.json", "view.json", "gt_before.json", "gt_after.json"):
        if os.path.exists(os.path.join(trial, f)):
            shutil.copy2(os.path.join(trial, f), out)
    change = load(os.path.join(trial, "change.json"))
    truth = "nothing changed" if change["type"] == "none" else f"{change['object']} was {change['type']}d"
    lines += ["## What really happened", "", f"- {truth}"]
    if os.path.exists(os.path.join(trial, "view.json")):
        v = load(os.path.join(trial, "view.json"))
        lines.append(f"- came back {'to the same spot' if v['before'] == v['after'] else 'to a different spot'}")
    lines += ["", "## What the model said", ""]
    for p in sorted(glob.glob(os.path.join(trial, "pred*.json"))):
        shutil.copy2(p, out)
        pred = load(p)
        model = os.path.basename(p)[5:-5] or "model"
        said = pred.get("changes") or []
        if not said:
            lines.append(f"- **{model}**: nothing changed")
        for c in said:
            lines.append(f"- **{model}**: {c.get('object')} → {c.get('type')}. Evidence: {c.get('evidence', '')}")
    lines += ["", "![before](before.png) ![after](after.png)"]
    if os.path.exists(os.path.join(trial, "diff.png")):
        lines.append("![diff](diff.png)")
    return lines


def body_case(view_json, out):
    folder, base = os.path.dirname(view_json), os.path.splitext(os.path.basename(view_json))[0]
    meta = load(view_json)
    shutil.copy2(view_json, out)
    img = os.path.join(folder, meta["image"])
    if os.path.exists(img):
        shutil.copy2(img, out)
    lines = ["## Who is looking", "", f"- body: **{meta['body']}**, at **{meta['place']}** ({meta['kind']})",
             f"- eye height: {meta['eye'][2]:.0f} cm", "", f"![view]({meta['image']})", ""]
    for p in sorted(glob.glob(os.path.join(folder, f"ans_{base}_*.json"))):
        shutil.copy2(p, out)
        ans = load(p)
        tag = os.path.basename(p)[len(f"ans_{base}_"):-5]
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        try:
            from body_check import parse_answers, norm
        except Exception:
            parse_answers, norm = None, None
        answers = parse_answers(ans["raw"]) if parse_answers else {}
        whys = {}
        try:
            import re
            m = re.search(r"\{.*\}", ans["raw"], re.S)
            whys = {a["id"]: a.get("why", "") for a in json.loads(m.group(0))["answers"]}
        except Exception:
            pass
        lines += [f"## {tag}", "", "| | question | true answer | model said | why |", "|---|---|---|---|---|"]
        for q in ans.get("questions", []):
            a = answers.get(q["id"], "(no answer)")
            ok = "✓" if norm and norm(a) == norm(q["truth"]) else "✗"
            lines.append(f"| {ok} | {q['text']} | {q['truth']} | {a} | {whys.get(q['id'], '')} |")
        lines.append("")
    return lines


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path", help="a trial_XXX folder, or a body view's .png / .json")
    ap.add_argument("--label", default="case", help="e.g. success / fail / interesting")
    ap.add_argument("--note", default="", help="your observation, in your own words")
    args = ap.parse_args()

    path = os.path.abspath(args.path.rstrip("/"))
    if os.path.isdir(path) and os.path.exists(os.path.join(path, "change.json")):
        run_dir, item, kind = os.path.dirname(path), os.path.basename(path), "change"
    elif path.endswith((".png", ".json")):
        path = os.path.splitext(path)[0] + ".json"
        body_dir = os.path.dirname(path)
        run_dir = os.path.dirname(body_dir)
        item, kind = f"{os.path.basename(body_dir)}-{os.path.splitext(os.path.basename(path))[0]}", "body"
    else:
        sys.exit("Give a trial_XXX folder (change detection) or a <body>/<place>.png (body experiment).")

    runs_root = os.path.dirname(run_dir)
    out = os.path.join(runs_root, "_cases", f"{os.path.basename(run_dir)}__{item}__{args.label}")
    os.makedirs(out, exist_ok=True)

    lines = [f"# {os.path.basename(run_dir)} / {item} — {args.label}", "",
             f"- saved: {datetime.date.today().isoformat()}", f"- source: {path}", ""]
    if args.note:
        lines += ["## My note", "", args.note, ""]
    lines += change_case(path, out) if kind == "change" else body_case(path, out)
    with open(os.path.join(out, "case.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"saved -> {out}")


if __name__ == "__main__":
    main()
