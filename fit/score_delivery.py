#!/usr/bin/env python3
"""Stage 9 -- score the delivery against the held-back labels, and check the budget. Offline.

    python3 fit/score_delivery.py                         # at Stage 6's threshold and windows in a row
    python3 fit/score_delivery.py --windows-in-a-row 4    # another count, same threshold

No API key, no network. Scores the delivery chunks' outputs per fault type
(detection rate, runs detected, delay, AUROC) and the false alarms, at the agent's
own threshold: the one Stage 6 set and Stage 7 tested. Then checks the budget: the
alarms the delivery's normal running would have rung, a week, against Stage 6's
`--false-alarms-per-week` (or `--false-alarms-per-day`).

Writes eval_out/delivery/evaluation.json.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
OUT = REPO / "eval_out" / "delivery"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--windows-in-a-row", dest="sustain", type=int,
                    help="alarm rule applied to the agent's labels, not an agent setting: windows "
                         "labelled anomaly in a row that ring an alarm (default: Stage 6's)")
    args = ap.parse_args()
    state = REPO / "fit" / "out" / "operating_point_state.json"
    if not state.exists():
        raise SystemExit("no operating point: run fit/operating_point.py first")
    op = json.loads(state.read_text())
    sustain = args.sustain or op["sustain"]
    outputs = sorted(OUT.glob("ad-output-full_chunk_*.csv"))
    if not outputs:
        raise SystemExit("no delivery outputs: run fit/deliver.py first")
    rel = lambda p: str(p.relative_to(REPO))  # noqa: E731  (no home directory in the results)
    report = OUT / "evaluation.json"
    code = subprocess.run([sys.executable, "fit/evaluate_detection.py",
                           "--platform-output", *map(rel, outputs),
                           "--threshold", str(op["threshold"]), "--sustain", str(sustain),
                           "--out", rel(report)], cwd=REPO).returncode
    if code or op.get("budget_per_week") is None:
        return code
    o = json.loads(report.read_text())["artifact"]["overall"]
    per_week = o["false_alarm_events"] / o["normal_days"] * 7
    held = per_week <= op["budget_per_week"] + 1e-9
    unit = op.get("budget_unit", "week")
    scale = 1 if unit == "week" else 1 / 7
    print(f"\nbudget: {o['false_alarm_events']} false alarm(s) in {o['normal_days']:.1f} days of normal running = "
          f"{per_week * scale:.2f} a {unit}, against {op['budget_per_week'] * scale:g} a {unit} set on val_normal: "
          + ("held" if held else "NOT held: set it on more normal running time, or raise the threshold"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
