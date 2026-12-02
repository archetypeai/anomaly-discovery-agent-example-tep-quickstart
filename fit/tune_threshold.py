#!/usr/bin/env python3
"""Choose an operating point for a false-alarm budget. Offline.

    python3 fit/tune_threshold.py
    python3 fit/tune_threshold.py --far 0.01 0.02 --sustain 2 3 4

No API key, no network. Reads Stage 6's outputs. For each target false-alarm rate it
sets the threshold on val_normal's scores (as Stage 7 does), and for each sustain (how
many windows in a row over it ring an alarm) it reports, on the delivery:

    window FAR        share of normal windows over the threshold
    false alarms      alarms that would have rung during normal running, and per week
    runs detected     faulty runs with an alarm at or after onset
    time to alarm     median and 90th percentile, onset to the window that rings it

The delivery's labels are read, so this shows the trade-off; it does not tune on
unseen data. On your own data, choose on validation-like data and confirm on new data.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from evaluate_detection import read_output, target_of
from tep_common import REPO, calibrate_threshold, load_labels, pool, series_metrics

OUT = REPO / "eval_out" / "delivery"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--far", type=float, nargs="+", default=[0.005, 0.01, 0.02, 0.05],
                    help="target false-alarm rates on val_normal")
    ap.add_argument("--sustain", type=int, nargs="+", default=[1, 2, 3, 5],
                    help="consecutive windows over the threshold that ring an alarm")
    args = ap.parse_args()

    outputs = sorted(OUT.glob("ad-output-full_chunk_*.csv"))
    val = OUT / "ad-output-val_normal.csv"
    if not outputs or not val.exists():
        raise SystemExit("no delivery outputs: run fit/deliver.py first")
    _, vscore, _ = read_output(val)
    loaded = [(load_labels(target_of(p)), *read_output(p)[:2]) for p in outputs]
    print(f"val_normal: {len(vscore):,} normal windows", end="")
    state = REPO / "fit" / "out" / "test_state.json"   # Stage 5's; absent when you start from the shipped outputs
    if state.exists():
        trial = json.loads(state.read_text())["blueprint"]["values"]["threshold"]
        print(f"; the trial's threshold {trial} is a {(vscore > trial).mean():.2%} target", end="")
    print()
    print(f"\n  {'target':>7}{'threshold':>10}{'sustain':>8}{'window FAR':>11}"
          f"{'false alarms':>14}{'per week':>9}{'runs detected':>15}{'time to alarm h':>17}")
    for far in args.far:
        thr = calibrate_threshold(vscore, far)
        for sustain in args.sustain:
            files = [series_metrics(labels, ts, score, thr, sustain) for labels, ts, score in loaded]
            o = pool(files)["overall"]
            delays = [s["alarm_delay_h"] for f in files for s in f["segments"]
                      if s.get("alarm_delay_h") is not None]
            per_week = o["false_alarm_events"] / o["normal_days"] * 7
            timing = f"{np.median(delays):.1f} / {np.quantile(delays, 0.9):.1f}" if delays else "—"
            print(f"  {far:>7.1%}{thr:>10.3f}{sustain:>8}{o['far']:>11.2%}"
                  f"{o['false_alarm_events']:>14}{per_week:>9.2f}"
                  f"{o['sims_detected']:>9}/{o['sims_total']:<5}{timing:>17}")
        print()
    print(f"over {o['normal_days']:.1f} days of normal running and {o['sims_total']} faulty runs; "
          f"time to alarm is median / 90th percentile")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
