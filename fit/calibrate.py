#!/usr/bin/env python3
"""Stage 5 -- promote the best setting and score normal data it has never seen.

    python3 fit/calibrate.py                  # best trial across fit/optimize.py's runs
    python3 fit/calibrate.py --trial otr_...  # a specific trial of the best run

1. Promote the best trial to a blueprint in the project: its values and the
   detector Optimize fitted on the library become a reusable model.
2. Package it, deploy it in batch, and run one session on val_normal: 10
   fault-free 48 h runs the detector was not fitted on, and which no setting was
   chosen by. Its scores are what normal running looks like to this detector.

Stage 6 sets the threshold from these scores alone, for a false-alarm budget; the
threshold Stage 4 pinned (1.215) only ranked the settings.

Writes fit/out/calibrate_state.json (resume) and eval_out/calibration/ad-output-val_normal.csv.
fit/cleanup.py deletes the session, deployment and package; the blueprint stays.
"""
from __future__ import annotations

import argparse
import datetime
import sys

import numpy as np

from evaluate_detection import read_output
from atai import REPO, ROLES, best_run, load_dotenv, load_state, log, promote, save_state, state_path
from ad_api import (create_package, deploy, deployment_ready, download_results, open_session,  # noqa: E402  (atai puts it on the path)
                    package_ready, poll_session, upload_file)

OUT = REPO / "eval_out" / "calibration"
SOURCE = ROLES / "delivery" / "tep_val_normal.csv"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--optimization", help="default: the best of fit/out/optimize_state.json's runs")
    ap.add_argument("--trial", help="default: the optimization's best trial")
    ap.add_argument("--blueprint-key", help="promote under this key (takes the admin role); "
                                            "default: the platform's, <blueprint>-otr_<trial id>")
    args = ap.parse_args()
    load_dotenv()
    STATE = state_path("calibrate")
    state = load_state(STATE)
    if "blueprint" not in state:
        opt_id = args.optimization or best_run(load_state(state_path("optimize")))
        state["optimization"] = opt_id
        state["blueprint"] = promote(opt_id, args.trial, args.blueprint_key)
        save_state(STATE, state)
    bp = state["blueprint"]

    dst = OUT / f"ad-output-{SOURCE.stem.removeprefix('tep_')}.csv"
    if not (dst.exists() and dst.stat().st_size):
        if "package" not in state:
            state["package"] = create_package(bp["id"], "AD TEP quickstart calibration")["id"]
            save_state(STATE, state)
            log(f"package {state['package']} on {bp['key']}")
        if "deployment" not in state:
            package_ready(state["package"])
            state["deployment"] = deploy(state["package"], "batch")["id"]
            save_state(STATE, state)
            log(f"batch deployment {state['deployment']}")
            deployment_ready(state["deployment"])
        if "session" not in state:
            stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            fid = upload_file(str(SOURCE), rename=f"ad-tep-qs-{SOURCE.stem}-{stamp}.csv")["file_id"]
            state["session"] = open_session(state["deployment"], [fid])["id"]
            save_state(STATE, state)
            log(f"session {state['session']} on {SOURCE.name}")
        poll_session(state["session"], 3600, interval_s=30)
        OUT.mkdir(parents=True, exist_ok=True)
        if not download_results(state["session"], str(dst), source_csv=str(SOURCE)):
            sys.exit(f"no output from {state['session']}: rerun to retry")

    _, scores, invalid = read_output(dst)
    pinned = bp["values"]["threshold"]
    print(f"\n{SOURCE.name}: {len(scores) + invalid:,} windows, {invalid} invalid (they span two runs); "
          f"scores median {np.median(scores):.3f}, 99th percentile {np.quantile(scores, .99):.3f}, "
          f"max {scores.max():.3f}; {(scores > pinned).mean():.2%} over Stage 4's {pinned}")
    print("next: python3 fit/operating_point.py --false-alarms-per-week 1 --windows-in-a-row 3")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
