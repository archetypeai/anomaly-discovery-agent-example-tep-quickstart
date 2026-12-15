#!/usr/bin/env python3
"""Stage 9b -- which sensors the agent says drove each fault, against the fault's root sensors. Offline.

    python3 fit/attribution.py                 # the delivery outputs, at Stage 6's threshold
    python3 fit/attribution.py --top 5         # count a root sensor found in the top 5

Needs outputs from an agent fitted with `--sensor-attribution` (Stage 4): every row
then has a `sensor_score_<channel>` column per channel, the agent's split of the
window's score above 1 by sensor. They add up to `anomaly_score - 1`; this checks that
first, and that no valid window is missing them.

Then, for every faulty run the agent flagged, it adds up each sensor's scores over the
run's flagged windows and ranks the sensors. A fault whose cause is a known variable
(a feed, a cooling loop) should put that variable's sensors near the top: ROOT lists
them. The others (random variation, sticking valves, unknown faults) are shown too,
without a check. A sensor's score can be negative: it made the window look more like
normal running than its neighbours did.

Writes eval_out/delivery/attribution.json.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

from tep_common import FIT_OUT, IDV_TYPE, REPO, attribution_problem, load_labels

OUT = REPO / "eval_out" / "delivery"

# The sensors each fault acts on first, by the Downs & Vogel variable list.
ROOT = {
    "idv_01": ["xmeas_1", "xmeas_4", "xmv_3", "xmv_4"],     # A/C feed ratio: A feed, A and C feed
    "idv_04": ["xmeas_9", "xmeas_21", "xmv_10"],             # reactor cooling water inlet temp
    "idv_05": ["xmeas_11", "xmeas_22", "xmv_11"],            # condenser cooling water inlet temp
    "idv_06": ["xmeas_1", "xmv_3"],                          # A feed loss
    "idv_07": ["xmeas_4", "xmv_4"],                          # C header pressure loss
    "idv_11": ["xmeas_9", "xmeas_21", "xmv_10"],             # reactor cooling, random
    "idv_12": ["xmeas_11", "xmeas_22", "xmv_11"],            # condenser cooling, random
    "idv_14": ["xmeas_9", "xmeas_21", "xmv_10"],             # reactor cooling water valve sticks
}


def check(o: pd.DataFrame, cols: list[str], name: str) -> pd.DataFrame:
    """The valid windows, after checking every one has its sensor scores and they add up."""
    if problem := attribution_problem(o):
        raise SystemExit(f"{name}: {problem}: the session's events say why (sensor attribution skipped)")
    v = o[~o.invalid.astype(str).str.lower().eq("true")]
    err = float(np.abs(v[cols].sum(axis=1) - (v.anomaly_score - 1)).max())
    print(f"{name}: {len(v):,} valid windows; sensor scores add up to anomaly_score - 1 within {err:.1g}")
    return v


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--top", type=int, default=3, help="a root sensor counts when among this many (default 3)")
    args = ap.parse_args()
    op = FIT_OUT / "operating_point_state.json"
    if not op.exists():
        raise SystemExit("no operating point: run fit/operating_point.py first")
    threshold = json.loads(op.read_text())["threshold"]
    outputs = sorted(OUT.glob("ad-output-full_chunk_*.csv"))
    if not outputs:
        raise SystemExit("no delivery outputs: run fit/deliver.py first")

    runs = []
    for path in outputs:
        o = pd.read_csv(path)
        cols = [c for c in o if c.startswith("sensor_score_")]
        if not cols:
            raise SystemExit(f"{path.name} has no sensor_score_ columns: fit with "
                             "fit/optimize.py --sensor-attribution")
        v = check(o, cols, path.name)
        name = path.stem.removeprefix("ad-output-")
        j = load_labels(name).merge(v.assign(timestamp=v.finish_timestamp.astype(np.int64)), on="timestamp")
        flagged = j[(j.label == "fault") & (j.anomaly_score > threshold)]
        for (fid, sim), seg in flagged.groupby(["fault_id", "simulationrun"]):
            s = seg[cols].sum()
            s.index = [c.removeprefix("sensor_score_") for c in cols]
            share = (s / s.sum()).sort_values(ascending=False)
            runs.append({"fault_id": fid, "sim": int(sim), "windows": len(seg),
                         "top": list(share.index[:args.top]),
                         "share": {k: round(float(x), 3) for k, x in share.items()}})

    print(f"\nfaulty runs the agent flagged (threshold {threshold:g}), the sensors it puts first:")
    print(f"  {'IDV':<7}{'type':<32}{'runs':>5}  {'most often first':<22}"
          f"{'root sensor in top ' + str(args.top):>22}")
    summary, hit, tot = {}, 0, 0
    for fid in sorted({r["fault_id"] for r in runs}):
        rs = [r for r in runs if r["fault_id"] == fid]
        first = Counter(r["top"][0] for r in rs).most_common(2)
        row = {"runs": len(rs), "first": dict(first)}
        cell = ""
        if fid in ROOT:
            n = sum(any(c in ROOT[fid] for c in r["top"]) for r in rs)
            hit, tot = hit + n, tot + len(rs)
            row |= {"root": ROOT[fid], "root_in_top": n}
            cell = f"{n} of {len(rs)}"
        summary[fid] = row
        print(f"  {fid:<7}{IDV_TYPE.get(fid, ''):<32}{len(rs):>5}  "
              f"{', '.join(f'{c} ({k})' for c, k in first):<22}{cell:>22}")
    if tot:
        print(f"\nfaults with a known root: a root sensor in the agent's top {args.top} in {hit} of {tot} flagged runs")
    (OUT / "attribution.json").write_text(json.dumps(
        {"threshold": threshold, "top": args.top, "summary": summary, "runs": runs}, indent=1))
    print(f"wrote {(OUT / 'attribution.json').relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
