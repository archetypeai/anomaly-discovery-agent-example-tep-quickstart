#!/usr/bin/env python3
"""Stage 6 -- set the operating point for a false-alarm budget, and pin it in the agent.

    python3 fit/operating_point.py --false-alarms-per-week 1 --windows-in-a-row 3   # from a budget
    python3 fit/operating_point.py --false-alarms-per-day 0.5 --windows-in-a-row 3  # the same, counted a day
    python3 fit/operating_point.py --threshold 1.200 --windows-in-a-row 3          # set it yourself
    python3 fit/operating_point.py --threshold 1.200          # a threshold you chose yourself

1. Choose, offline, from Stage 5's scores on val_normal alone (no faults, no
   labels beyond "this was normal"): an alarm rings when `--windows-in-a-row`
   windows in a row score over the threshold, and the threshold is the lowest at
   which val_normal's runs would have rung at most `--false-alarms-per-week`
   alarms a week. The windows in a row are chosen by delay, not by data: each
   adds 24 minutes at step 8.
2. Pin it. `predicted_label` comes from the blueprint's threshold, and a promoted
   blueprint's threshold can't be changed on a copy (`overrides.values.threshold`
   is refused, 400). The fit doesn't read the threshold, though: it is only compared
   with each score. So a new blueprint is created in the project from Stage 5's
   promoted document (`POST /agents/blueprints`), with only `values.threshold`
   changed: the same fitted detector, nothing refitted, in seconds. Where creating
   is refused (403, as on the free trial), a 1-trial optimization pins every value of
   Stage 5's trial with the chosen threshold instead, refits on the same files and is
   promoted (~8 min; scores match to about 1e-5).
3. Check: package the new blueprint, run it on val_normal, and compare with
   Stage 5's output: the scores, and every label `anomaly` exactly when the score
   is over the threshold. `--no-check` skips it.

val_normal is 10 runs, about 19 days: a budget below one alarm in that time can't be
told apart from zero, so it is set to no alarm on val_normal, and said so.

Writes fit/out/operating_point_state.json (resume; for one operating point: to set
another, move it, test_state.json and deliver_state.json aside, then rerun Stages 6 to 9) and
eval_out/calibration/ad-output-val_normal-check.csv. fit/cleanup.py deletes the
check's session, deployment and package; the blueprint stays.
"""
from __future__ import annotations

import argparse
import csv
import datetime
import math
import sys

import numpy as np

from evaluate_detection import read_output
from tep_common import load_labels, pool, series_metrics
from atai import (COLUMN, NORMAL, ROLES, agents_base, aggregate, api_base, base_blueprint, derive, example, load_dotenv,
                  load_state, log, manifest, request, save_state, state_path, upload_all, wait)
from ad_api import (create_package, deploy, deployment_ready, download_results, open_session,  # noqa: E402  (atai puts it on the path)
                    package_ready, poll_session, upload_file)
from calibrate import OUT, SOURCE

CALIBRATION = OUT / "ad-output-val_normal.csv"
CHECK = OUT / "ad-output-val_normal-check.csv"


def alarms(labels, ts, scores, threshold: float, sustain: int) -> dict:
    """Sustained alarms val_normal's runs would have rung, and over how long."""
    o = pool([series_metrics(labels, ts, scores, threshold, sustain)])["overall"]
    return {"window_rate": o["far"], "alarms": o["false_alarm_events"], "days": o["normal_days"],
            "per_week": o["false_alarm_events"] / o["normal_days"] * 7}


PER = {"week": 7, "day": 1}   # days in each budget unit


def lowest_threshold(labels, ts, scores, budget: float, sustain: int, unit: str = "week") -> tuple[float, int, float]:
    """(threshold, alarms allowed, days): the lowest threshold at which these normal scores ring at
    most `budget` false alarms a `unit`, an alarm being `sustain` windows in a row over it."""
    days = alarms(labels, ts, scores, math.inf, sustain)["days"]
    allowed = math.floor(budget * days / PER[unit] + 1e-9)
    # Candidates are the scores themselves, rounded to 3 decimals (a threshold between
    # two of them labels the same windows). Walk down from the highest and stop at the
    # first that breaks the budget: the alarm count is not monotonic, because far enough
    # down the runs over the threshold merge into one long alarm per run, which counts
    # once, and "the lowest that fits" would then flag almost every window.
    chosen = None
    for t in np.unique(np.round(scores, 3))[::-1]:
        if alarms(labels, ts, scores, t, sustain)["alarms"] > allowed:
            break
        chosen = float(t)
    return chosen if chosen is not None else float(np.round(scores.max(), 3)), allowed, days


def choose(budget: float, sustain: int, threshold: float | None = None, unit: str = "week") -> float:
    """The lowest threshold within `budget` false alarms a `unit`; or, given `threshold`, what it would ring."""
    ts, scores, _ = read_output(CALIBRATION)
    labels = load_labels("val_normal")
    days = alarms(labels, ts, scores, math.inf, sustain)["days"]
    head = (f"\nval_normal: {len(scores):,} windows over {days:.1f} days; an alarm is {sustain} windows in a row "
            f"over the threshold ({(sustain - 1) * 24} min after the first)")
    if threshold is None:
        threshold, allowed, days = lowest_threshold(labels, ts, scores, budget, sustain, unit)
        if allowed < 1:
            log(f"val_normal covers {days:.1f} days: {budget:g} false alarm(s) a {unit} allows none in that "
                f"time, so the threshold is set to ring none on val_normal")
        print(f"{head}; at most {budget:g} false alarm(s) a {unit} = {allowed} in {days:.1f} days")
        mark = "   <- chosen"
    else:
        a = alarms(labels, ts, scores, threshold, sustain)
        print(f"{head}; your threshold {threshold:g} would have rung {a['alarms']} false alarm(s) in "
              f"{days:.1f} days, {a['per_week']:.2f} a week")
        mark = "   <- yours"
    print(f"  {'threshold':>10}{'window rate':>12}{'alarms':>8}{'per ' + unit:>9}")
    for t in sorted({*np.quantile(scores, [0.90, 0.95, 0.98, 0.99, 0.995]).round(3), threshold}):
        a = alarms(labels, ts, scores, t, sustain)
        print(f"  {t:>10.3f}{a['window_rate']:>12.2%}{a['alarms']:>8}{a['alarms'] / days * PER[unit]:>9.2f}"
              + (mark if t == threshold else ""))
    rung = alarms(labels, ts, scores, threshold, sustain)["alarms"]
    if mark == "   <- chosen":
        span = days / PER[unit]
        print(f"\nbudget -> threshold: {budget:g} false alarm(s) a {unit} over val_normal's {span:.1f} {unit}s "
              f"= {budget * span:.1f}, so at most {allowed} alarm(s);\n"
              f"  the lowest threshold at which val_normal rings no more than {allowed} is {threshold:g} "
              f"(it rings {rung});\n  pinned as the blueprint's values.threshold = {threshold:g}")
    else:
        print(f"\nthreshold: {threshold:g}, set by you (val_normal would ring {rung} alarm(s) at it); "
              f"pinned as the blueprint's values.threshold = {threshold:g}")
    return threshold


def rows(path) -> dict:
    with open(path) as fh:
        return {r["finish_timestamp"]: r for r in csv.DictReader(fh)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    how = ap.add_mutually_exclusive_group()
    how.add_argument("--false-alarms-per-week", dest="per_week", type=float, metavar="N",
                     help="choose the threshold: at most N false alarms a week on normal running (default 1)")
    how.add_argument("--false-alarms-per-day", dest="per_day", type=float, metavar="N",
                     help="the same, counted a day, e.g. per operating day")
    how.add_argument("--threshold", type=float, metavar="X",
                     help="set the threshold yourself; val_normal's alarms at it are shown")
    ap.add_argument("--windows-in-a-row", dest="sustain", type=int, default=3, metavar="N",
                    help="alarm rule, not an AD agent setting: windows labelled anomaly in a row that ring "
                         "an alarm, 24 min each (default 3). Applied where the labels are read")
    ap.add_argument("--no-check", action="store_true", help="promote only; no package or session")
    args = ap.parse_args()
    load_dotenv()
    cal = load_state(state_path("calibrate"))
    if "blueprint" not in cal or not CALIBRATION.exists():
        sys.exit("no scores on val_normal: run fit/calibrate.py first")
    source = cal["blueprint"]
    STATE = state_path("operating_point")
    state = load_state(STATE)

    unit, budget = ("day", args.per_day) if args.per_day is not None else ("week", args.per_week or 1.0)
    threshold = choose(budget, args.sustain, args.threshold, unit)
    chosen = {"source": source["key"], "threshold": threshold, "sustain": args.sustain,
              "budget_per_week": None if args.threshold is not None else budget * 7 / PER[unit],
              "budget_unit": unit}
    if any(k in state and state[k] != v for k, v in chosen.items()):
        sys.exit(f"{STATE} is for threshold {state['threshold']}, sustain {state['sustain']}: to set another, "
                 f"move it, test_state.json and deliver_state.json in fit/out/ aside, then rerun Stages 6 to 9")
    state.update(chosen)

    if "blueprint" not in state and "optimization" not in state:
        bp = derive(source, {"threshold": threshold}, f"{source['key']}-t{threshold:g}".replace(".", "p"),
                    f"AD TEP quickstart, threshold {threshold} ({source['key']})",
                    f"{source['key']}'s detector and values at threshold {threshold}.")
        if bp:
            state.update(endpoint=api_base(), blueprint=bp)
            save_state(STATE, state)

    if "blueprint" not in state and "optimization" not in state:
        m = manifest()
        lib = [ROLES / f["file"] for f in m["library"]]
        val = [ROLES / f["file"] for f in m["validation"]]
        ids = upload_all(lib + val)
        pinned = {k: v for k, v in source["values"].items() if k != "n_neighbors"}
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        body = {"name": f"ad-tep operating point {threshold} {stamp}", "blueprint_id": base_blueprint()["id"],
                "primary": "anomaly.macro_f1",
                "overrides": {"values": {**pinned, "threshold": threshold}},
                # the search space can't be empty: k, with the winner's one value
                "search_space": {"parameters": {"n_neighbors": {
                    "kind": "value", "spec": {"type": "categorical", "values": [source["values"]["n_neighbors"]]}}}},
                "budget": {"max_trials": 1},
                "training_examples": [example(p.stem, ids[p], NORMAL) for p in lib],
                "validation_examples": [example(p.stem, ids[p], COLUMN) for p in val]}
        opt = request("POST", f"{agents_base()}/optimizations", body=body)
        state.update(endpoint=api_base(), optimization=opt["id"])
        save_state(STATE, state)
        log(f"optimization {opt['id']}: 1 trial, {source['key']}'s values at threshold {threshold}")

    if "blueprint" not in state:
        opt = wait("optimizations", state["optimization"], every_s=30)
        trials = request("GET", f"{agents_base()}/optimizations/{opt['id']}/trials?limit=10")["data"]
        trial = next((t for t in trials if t["status"] == "completed"), None)
        if opt["status"] != "completed" or not trial:
            sys.exit(f"{opt['id']} is {opt['status']}; no completed trial")
        a = aggregate(trial["metrics_report"])
        log(f"{trial['id']}: validation macro_f1 {a['macro_f1']:.4f}, "
            f"recall {a['detection_recall']:.4f}, precision {a['detection_precision']:.4f}")
        bp = trial.get("promoted_blueprint") or request(
            "POST", f"{agents_base()}/optimizations/{opt['id']}/trials/{trial['id']}/promote", body={
                "name": f"AD TEP quickstart, threshold {threshold} ({source['key']})",
                "description": f"{source['key']}'s configuration at threshold {threshold}, "
                               f"refitted in {opt['id']}."})
        state["blueprint"] = {"id": bp["id"], "key": bp["blueprint_key"], "trial": trial["id"],
                              "values": {**source["values"], "threshold": threshold}}
        save_state(STATE, state)
        log(f"promoted {trial['id']} -> {bp['blueprint_key']} ({bp['id']})")
    print(f"\noperating point: threshold {threshold}, {args.sustain} windows in a row; "
          f"blueprint {state['blueprint']['key']} ({state['blueprint']['id']})")
    print(f"  in the blueprint: threshold {threshold} (values.threshold): every window scored over it is "
          f"labelled anomaly, in batch and in serving")
    print(f"  not in the blueprint, not an AD agent setting: {args.sustain} windows in a row, counted where the labels are read "
          f"(Stage 9 and fit/serve.py read it from {STATE.name}; the app's SUSTAIN is 3)")
    if args.no_check:
        return 0

    if not (CHECK.exists() and CHECK.stat().st_size):
        if "package" not in state:
            state["package"] = create_package(state["blueprint"]["id"], f"AD TEP quickstart threshold {threshold}")["id"]
            save_state(STATE, state)
            log(f"package {state['package']}")
        if "deployment" not in state:
            package_ready(state["package"])
            state["deployment"] = deploy(state["package"], "batch")["id"]
            save_state(STATE, state)
            log(f"batch deployment {state['deployment']}")
            deployment_ready(state["deployment"])
        if "session" not in state:
            stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            fid = upload_file(str(SOURCE), rename=f"ad-tep-qs-operating-point-{SOURCE.stem}-{stamp}.csv")["file_id"]
            state["session"] = open_session(state["deployment"], [fid])["id"]
            save_state(STATE, state)
            log(f"session {state['session']} on {SOURCE.name}")
        poll_session(state["session"], 3600, interval_s=30)
        if not download_results(state["session"], str(CHECK), source_csv=str(SOURCE)):
            sys.exit(f"no output from {state['session']}: rerun to retry")

    new, old = rows(CHECK), rows(CALIBRATION)
    valid = [t for t, r in new.items() if r["invalid"] != "true"]
    diffs = np.array([abs(float(new[t]["anomaly_score"]) - float(old[t]["anomaly_score"])) for t in valid])
    wrong = [t for t in valid if (new[t]["predicted_label"] == "anomaly") != (float(new[t]["anomaly_score"]) > threshold)]
    same = "identical to Stage 5's" if diffs.max() == 0 else \
        f"within {np.median(diffs):.0e} of Stage 5's (median; max {diffs.max():.1e})"
    print(f"check on {SOURCE.name}: {len(valid):,} windows; scores {same}; "
          f"{sum(new[t]['predicted_label'] == 'anomaly' for t in valid)} "
          f"windows labelled anomaly; {len(wrong)} labels disagree with score > threshold")
    print("next: python3 fit/test.py")
    return 1 if wrong or set(new) != set(old) else 0


if __name__ == "__main__":
    raise SystemExit(main())
