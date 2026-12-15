#!/usr/bin/env python3
"""Stage 11, once -- a blueprint for app-serving: the winning configuration, embeddings on.

    python3 fit/app_blueprint.py        # seconds; a 1-trial refit (~5 min) where creating a blueprint is refused

A package runs a blueprint exactly as promoted, and Stage 6's blueprint has
`output_embeddings: false`, so its agents return no embeddings and the app's
embedding view gets no live trail. A package takes no values, and a copy can't
change a promoted blueprint's, so a new blueprint is created in the project from
the winner's promoted document with `output_embeddings: true` (`POST
/agents/blueprints`): the same fitted detector, nothing refitted. The bridge and
fit/library_embeddings.py package it.

Where this key can't create blueprints (403), a 1-trial optimization pins every
value of the winning trial plus `output_embeddings: true` on the same files and is
promoted instead: a refit, a second artifact of the same configuration, its
validation scores printed next to the winner's.

Writes fit/out/app_blueprint_state.json (resume: an optimization already
started is polled, a trial already promoted is reused).
"""
from __future__ import annotations

import datetime
import sys

from atai import (COLUMN, NORMAL, ROLES, aggregate, agents_base, api_base, base_for, derive, example, load_dotenv,
                  load_state, log, manifest, request, save_state, state_path, upload_all, wait)


def main() -> int:
    load_dotenv()
    test = load_state(state_path("test"))
    if "blueprint" not in test:
        sys.exit("no promoted blueprint: run fit/test.py first")
    winner = test["blueprint"]
    STATE = state_path("app_blueprint")
    state = load_state(STATE)
    if state.get("source") not in (None, winner["key"]):
        sys.exit(f"{STATE} is for {state['source']}, not {winner['key']}: move it aside")
    state["source"] = winner["key"]

    if "blueprint" not in state and "optimization" not in state:
        bp = derive(winner, {"output_embeddings": True}, f"{winner['key']}-emb",
                    f"AD TEP quickstart, app-serving ({winner['key']} with embeddings on)",
                    f"{winner['key']}'s detector and values with output_embeddings: true, for app-serving.")
        if bp:
            state.update(endpoint=api_base(), blueprint=bp)
            save_state(STATE, state)

    if "blueprint" not in state and "optimization" not in state:
        m = manifest()
        lib = [ROLES / f["file"] for f in m["library"]]
        val = [ROLES / f["file"] for f in m["validation"]]
        ids = upload_all(lib + val)
        pinned = {k: v for k, v in winner["values"].items() if k != "n_neighbors"}
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        body = {"name": f"ad-tep app {stamp}", "blueprint_id": base_for(winner["values"])["id"],
                "primary": "anomaly.macro_f1",
                "overrides": {"values": {**pinned, "output_embeddings": True}},
                # the search space can't be empty: k, with the winner's one value
                "search_space": {"parameters": {"n_neighbors": {
                    "kind": "value", "spec": {"type": "categorical", "values": [winner["values"]["n_neighbors"]]}}}},
                "budget": {"max_trials": 1},
                "training_examples": [example(p.stem, ids[p], NORMAL) for p in lib],
                "validation_examples": [example(p.stem, ids[p], COLUMN) for p in val]}
        opt = request("POST", f"{agents_base()}/optimizations", body=body)
        state.update(endpoint=api_base(), optimization=opt["id"])
        save_state(STATE, state)
        log(f"optimization {opt['id']}: 1 trial, {winner['key']}'s values with output_embeddings on")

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
                "name": f"AD TEP quickstart, app-serving ({winner['key']} with embeddings on)",
                "description": f"{winner['key']}'s configuration with output_embeddings: true, "
                               f"refitted in {opt['id']}, for app-serving's embedding view."})
        state["blueprint"] = {"id": bp["id"], "key": bp["blueprint_key"], "trial": trial["id"],
                              "values": {**winner["values"], "output_embeddings": True}}
        save_state(STATE, state)
        log(f"promoted {trial['id']} -> {bp['blueprint_key']} ({bp['id']})")
    print(f"\napp-serving blueprint: {state['blueprint']['key']}; "
          f"next: python3 fit/library_embeddings.py, then app-serving/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
