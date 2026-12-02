#!/usr/bin/env python3
"""Stage 7, optional -- an agent that alarms at the threshold you chose.

    python3 fit/threshold_blueprint.py --threshold 1.200     # ~5 min optimization, promote, check

`predicted_label` comes from the blueprint's threshold, and a blueprint's threshold
can't be changed on its own: a copy with `overrides.values.threshold` is refused
(400), because the fitted detector is only consistent with the values it was fitted
under. So, as fit/app_blueprint.py does for embeddings, a 1-trial optimization pins
every value of Stage 5's winning trial (window, step, k, metric, PCA, features) with
the new threshold, on the same library and validation files, and its trial is
promoted. The detector is refitted on the same data, so the scores match to about
1e-5 (a near tie between neighbours can move one by up to ~1e-2), and labels move
only where the threshold does.

Then the check: package the new blueprint, run one batch session on val_normal, and
compare with Stage 6's output of the same file: the scores, and every label `anomaly`
exactly when the score is over the new threshold. `--no-check` skips it.
Use the blueprint as Stages 6 and 8 use Stage 5's: package it, deploy it in batch or
for serving.

Writes fit/out/threshold_state.json (resume; for one threshold: move it aside to make
another) and eval_out/threshold/ad-output-val_normal.csv. fit/cleanup.py deletes the
check's session, deployment and package; the blueprint stays.
"""
from __future__ import annotations

import argparse
import csv
import datetime
import sys

from atai import (COLUMN, NORMAL, REPO, ROLES, agents_base, aggregate, api_base, base_blueprint, example, load_dotenv,
                  load_state, log, manifest, request, save_state, state_path, upload_all, wait)
from ad_api import (create_package, deploy, deployment_ready, download_results, open_session,  # noqa: E402  (atai puts it on the path)
                    package_ready, poll_session, upload_file)

CHECK = REPO / "eval_out" / "threshold"
STAGE6 = REPO / "eval_out" / "delivery" / "ad-output-val_normal.csv"


def rows(path):
    with open(path) as fh:
        return {r["finish_timestamp"]: r for r in csv.DictReader(fh)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--threshold", type=float, required=True, help="e.g. from fit/tune_threshold.py")
    ap.add_argument("--no-check", action="store_true", help="promote only; no package or session")
    args = ap.parse_args()
    load_dotenv()
    test = load_state(state_path("test"))
    if "blueprint" not in test:
        sys.exit("no promoted blueprint: run fit/test.py first")
    winner = test["blueprint"]
    STATE = state_path("threshold")
    state = load_state(STATE)
    if state.get("threshold", args.threshold) != args.threshold or state.get("source", winner["key"]) != winner["key"]:
        sys.exit(f"{STATE} is for {state['source']} at {state['threshold']}: move it aside")
    state.update(source=winner["key"], threshold=args.threshold)

    if "optimization" not in state:
        m = manifest()
        lib = [ROLES / f["file"] for f in m["library"]]
        val = [ROLES / f["file"] for f in m["validation"]]
        ids = upload_all(lib + val)
        pinned = {k: v for k, v in winner["values"].items() if k != "n_neighbors"}
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        body = {"name": f"ad-tep threshold {args.threshold} {stamp}", "blueprint_id": base_blueprint()["id"],
                "primary": "anomaly.macro_f1",
                "overrides": {"values": {**pinned, "threshold": args.threshold}},
                # the search space can't be empty: k, with the winner's one value
                "search_space": {"parameters": {"n_neighbors": {
                    "kind": "value", "spec": {"type": "categorical", "values": [winner["values"]["n_neighbors"]]}}}},
                "budget": {"max_trials": 1},
                "training_examples": [example(p.stem, ids[p], NORMAL) for p in lib],
                "validation_examples": [example(p.stem, ids[p], COLUMN) for p in val]}
        opt = request("POST", f"{agents_base()}/optimizations", body=body)
        state.update(endpoint=api_base(), optimization=opt["id"])
        save_state(STATE, state)
        log(f"optimization {opt['id']}: 1 trial, {winner['key']}'s values at threshold {args.threshold}")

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
                "name": f"AD TEP quickstart, threshold {args.threshold} ({winner['key']})",
                "description": f"{winner['key']}'s configuration at threshold {args.threshold}, "
                               f"refitted in {opt['id']}."})
        state["blueprint"] = {"id": bp["id"], "key": bp["blueprint_key"], "trial": trial["id"],
                              "values": {**winner["values"], "threshold": args.threshold}}
        save_state(STATE, state)
        log(f"promoted {trial['id']} -> {bp['blueprint_key']} ({bp['id']})")
    print(f"\nblueprint {state['blueprint']['key']} ({state['blueprint']['id']}): "
          f"labels windows over {args.threshold} as anomaly")
    if args.no_check:
        return 0

    if "package" not in state:
        state["package"] = create_package(state["blueprint"]["id"], f"AD TEP quickstart threshold {args.threshold}")["id"]
        save_state(STATE, state)
        log(f"package {state['package']}")
    if "deployment" not in state:
        package_ready(state["package"])
        state["deployment"] = deploy(state["package"], "batch")["id"]
        save_state(STATE, state)
        log(f"batch deployment {state['deployment']}")
        deployment_ready(state["deployment"])
    src = ROLES / "delivery" / "tep_val_normal.csv"
    dst = CHECK / "ad-output-val_normal.csv"
    if not (dst.exists() and dst.stat().st_size):
        CHECK.mkdir(parents=True, exist_ok=True)
        if "session" not in state:
            stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            fid = upload_file(str(src), rename=f"ad-tep-qs-threshold-{src.stem}-{stamp}.csv")["file_id"]
            state["session"] = open_session(state["deployment"], [fid])["id"]
            save_state(STATE, state)
            log(f"session {state['session']} on {src.name}")
        poll_session(state["session"], 3600, interval_s=30)
        if not download_results(state["session"], str(dst), source_csv=str(src)):
            sys.exit(f"no output from {state['session']}: rerun to retry")

    new, old = rows(dst), rows(STAGE6)
    valid = [t for t, r in new.items() if r["invalid"] != "true"]
    score_diff = max(abs(float(new[t]["anomaly_score"]) - float(old[t]["anomaly_score"])) for t in valid)
    wrong = [t for t in valid if (new[t]["predicted_label"] == "anomaly") != (float(new[t]["anomaly_score"]) > args.threshold)]
    moved = sum(new[t]["predicted_label"] != old[t]["predicted_label"] for t in valid)
    print(f"check on {src.name}: {len(valid):,} windows; scores within {score_diff:.1e} of Stage 6's; "
          f"{sum(new[t]['predicted_label'] == 'anomaly' for t in valid)} anomaly at {args.threshold} "
          f"(Stage 6: {sum(old[t]['predicted_label'] == 'anomaly' for t in valid)} at {winner['values']['threshold']}), "
          f"{moved} labels moved; {len(wrong)} labels disagree with score > threshold")
    return 1 if wrong or set(new) != set(old) else 0


if __name__ == "__main__":
    raise SystemExit(main())
