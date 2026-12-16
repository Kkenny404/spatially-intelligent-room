"""
runlog.py — shared by vlm_check.py and body_check.py.

After every scored run:
  * <run folder>/summary_<tag>.json : the headline numbers
  * SpatialRuns/experiment_log.csv  : one line per (run, model, condition), same columns as the
                                       实验日志 sheet; scoring the same run again replaces its line
  * prints that line tab-separated, ready to paste into the sheet (columns A–K)
"""
import csv
import datetime
import json
import os

COLUMNS = ["日期", "实验类型", "模型", "正确", "总数", "准确率", "观察 / 错误分析", "身体", "房间版本",
           "Run 文件夹", "条件 / 设置"]


def git_state(folder):
    """The git commit of the scoring code, and whether it had uncommitted edits (best effort)."""
    import subprocess
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=folder, capture_output=True,
                                text=True, timeout=5).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=folder, capture_output=True,
                               text=True, timeout=5).stdout.strip()
        return {"git_commit": commit, "git_uncommitted_changes": bool(dirty)} if commit else {}
    except Exception:
        return {}


def run_info(run_dir):
    p = os.path.join(run_dir, "run_info.json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}


def record(run_dir, tag, kind, model, correct, total, body, condition, extra=None):
    run_dir = os.path.abspath(run_dir.rstrip("/"))
    info = run_info(run_dir)
    date = (info.get("created") or datetime.datetime.now().isoformat())[:10]
    row = {"日期": date, "实验类型": kind, "模型": model, "正确": correct, "总数": total,
           "准确率": f"{100 * correct / total:.1f}%" if total else "", "观察 / 错误分析": "",
           "身体": body, "房间版本": info.get("room_version", ""),
           "Run 文件夹": "SpatialRuns/" + os.path.basename(run_dir), "条件 / 设置": condition}

    summary = {"row": row, "run_info": info, "scored_at": datetime.datetime.now().isoformat(timespec="seconds"),
               "scoring_code": git_state(os.path.dirname(os.path.abspath(__file__)))}
    if extra:
        summary.update(extra)
    with open(os.path.join(run_dir, f"summary_{tag}.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)

    log = os.path.join(os.path.dirname(run_dir), "experiment_log.csv")
    rows = []
    if os.path.exists(log):
        with open(log, encoding="utf-8-sig", newline="") as f:
            rows = [r for r in csv.DictReader(f)
                    if not (r["Run 文件夹"] == row["Run 文件夹"] and r["模型"] == model
                            and r["条件 / 设置"] == condition)]
    rows.append(row)
    with open(log, "w", encoding="utf-8-sig", newline="") as f:          # utf-8-sig: Excel reads the Chinese
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)

    print("\n=== experiment log ===")
    print(f"written to {log}")
    print("paste into the 实验日志 sheet (columns A–K); add your observation in column G:")
    print("\t".join(str(row[c]) for c in COLUMNS))
