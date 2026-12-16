"""
check_images.py — sanity-check the trial images before spending API calls on them.

For every trial: how much of the picture changed between before.png and after.png,
next to what the ground truth says happened. "none" trials should show ~0% changed;
"move"/"remove" trials should show a clear patch of change (unless the object was
hidden behind something). Also writes diff.png into each trial folder (changed pixels in red).

    pip install pillow numpy
    python check_images.py ~/path/to/Saved/SpatialRuns
"""

import glob
import json
import os
import sys

import numpy as np
from PIL import Image

THRESH = 25          # per-pixel colour difference (0-255) that counts as "changed"


def main():
    if len(sys.argv) < 2:
        sys.exit("usage: python check_images.py RUN_DIR")
    trials = sorted(glob.glob(os.path.join(sys.argv[1], "trial_*")))
    if not trials:
        sys.exit("no trial_* folders found")

    suspicious = 0
    print(f"{'trial':10s} {'truth':28s} {'changed px':>11s}  note")
    for t in trials:
        change = json.load(open(os.path.join(t, "change.json"), encoding="utf-8"))
        a = np.asarray(Image.open(os.path.join(t, "before.png")).convert("RGB"), dtype=np.int16)
        b = np.asarray(Image.open(os.path.join(t, "after.png")).convert("RGB"), dtype=np.int16)
        mask = np.abs(a - b).max(axis=2) > THRESH
        pct = 100.0 * mask.mean()

        vis = (a.astype(np.uint8) // 2)
        vis[mask] = [255, 0, 0]
        Image.fromarray(vis.astype(np.uint8)).save(os.path.join(t, "diff.png"))

        truth = f"{change['type']}:{change.get('object') or ''}"
        note = ""
        if change["type"] == "none" and pct > 0.2:
            note = "!! nothing should have changed"
            suspicious += 1
        elif change["type"] != "none" and pct < 0.05:
            note = "!! change not visible (hidden? or capture problem)"
            suspicious += 1
        print(f"{os.path.basename(t):10s} {truth:28s} {pct:10.2f}%  {note}")

    print(f"\n{suspicious} suspicious trial(s). Open diff.png in a trial folder to see what changed.")


if __name__ == "__main__":
    main()
