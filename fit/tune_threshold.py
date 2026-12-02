#!/usr/bin/env python3
"""Stage 9, optional -- what other false-alarm budgets would have done, on the delivery. Offline.

    python3 fit/tune_threshold.py
    python3 fit/tune_threshold.py --false-alarms-per-week 0.5 1 2 --windows-in-a-row 2 3
    python3 fit/tune_threshold.py --false-alarms-per-day 0.5 1

No API key, no network. Reads Stage 5's val_normal scores and Stage 8's outputs. For
each budget and each number of windows in a row, it picks the threshold exactly as
Stage 6 would (fit/operating_point.py's lowest_threshold, on val_normal alone), then
scores the delivery at it, as Stage 9 does:

    threshold         what Stage 6 would have pinned for that budget
    window FAR        share of the delivery's normal windows over it
    false alarms      alarms that would have rung during normal running, and per week (or day)
    held              whether that stayed within the budget it was set for
    runs detected     faulty runs with an alarm at or after onset
    time to alarm     median and 90th percentile, onset to the window that rings it

The delivery's labels are read, so this shows the trade-off after the fact; Stage 6
chooses from val_normal alone, before the test.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from evaluate_detection import read_output, target_of
from tep_common import REPO, load_labels, pool, series_metrics
from operating_point import CALIBRATION, PER, lowest_threshold

OUT = REPO / "eval_out" / "delivery"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    unit = ap.add_mutually_exclusive_group()
    unit.add_argument("--false-alarms-per-week", dest="per_week", type=float, nargs="+", metavar="N",
                      help="budgets to try (default 0.5 1 2 5)")
    unit.add_argument("--false-alarms-per-day", dest="per_day", type=float, nargs="+", metavar="N",
                      help="budgets to try, counted a day")
    ap.add_argument("--windows-in-a-row", dest="sustain", type=int, nargs="+", default=[1, 2, 3, 5], metavar="N",
                    help="alarm rules to try, not an AD agent setting (default 1 2 3 5)")
    args = ap.parse_args()
    per, budgets = ("day", args.per_day) if args.per_day else ("week", args.per_week or [0.5, 1, 2, 5])

    outputs = sorted(OUT.glob("ad-output-full_chunk_*.csv"))
    if not outputs or not CALIBRATION.exists():
        raise SystemExit("no delivery outputs or val_normal scores: run fit/calibrate.py and fit/deliver.py first")
    vts, vscores, _ = read_output(CALIBRATION)
    vlabels = load_labels("val_normal")
    loaded = [(load_labels(target_of(p)), *read_output(p)[:2]) for p in outputs]
    state = REPO / "fit" / "out" / "operating_point_state.json"   # Stage 6's
    stage6 = json.loads(state.read_text()) if state.exists() else {}

    print(f"\n  {'budget':>12}{'in a row':>9}{'threshold':>10}{'window FAR':>11}"
          f"{'false alarms':>14}{'per ' + per:>9}{'held':>6}{'runs detected':>15}{'time to alarm h':>17}")
    for budget in budgets:
        for sustain in args.sustain:
            thr, _, _ = lowest_threshold(vlabels, vts, vscores, budget, sustain, per)
            files = [series_metrics(labels, ts, score, thr, sustain) for labels, ts, score in loaded]
            o = pool(files)["overall"]
            delays = [s["alarm_delay_h"] for f in files for s in f["segments"]
                      if s.get("alarm_delay_h") is not None]
            rate = o["false_alarm_events"] / o["normal_days"] * PER[per]
            timing = f"{np.median(delays):.1f} / {np.quantile(delays, 0.9):.1f}" if delays else "—"
            mine = stage6.get("threshold") == thr and stage6.get("sustain") == sustain
            print(f"  {f'{budget:g} a {per}':>12}{sustain:>9}{thr:>10.3f}{o['far']:>11.2%}"
                  f"{o['false_alarm_events']:>14}{rate:>9.2f}{'yes' if rate <= budget + 1e-9 else 'NO':>6}"
                  f"{o['sims_detected']:>9}/{o['sims_total']:<5}{timing:>17}"
                  + ("   <- Stage 6" if mine else ""))
        print()
    print(f"thresholds set on val_normal's {len(vscores):,} windows, as Stage 6 sets them; scored over "
          f"{o['normal_days']:.1f} days of normal running and {o['sims_total']} faulty runs; "
          f"time to alarm is median / 90th percentile")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
