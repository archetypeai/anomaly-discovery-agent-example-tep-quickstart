"""Shared by the platform-path scripts: the upload cache, polling, state files.

Every id these scripts create is recorded in fit/out/, keyed by deployment, so a
rerun resumes rather than uploading, optimizing or evaluating twice.
"""
from __future__ import annotations

import datetime
import json
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
import ad_api  # noqa: E402
from ad_api import agents_base, api_base, deployment, request, upload_file  # noqa: E402,F401

ROLES = REPO / "data" / "roles"
from tep_common import FIT_OUT as OUT  # noqa: E402  (AD_TEP_OUT, or fit/out/)
CACHE = OUT / "uploads.json"
TERMINAL = {"completed", "failed", "canceled", "cancelled"}

# Since the 2026-10-12 re-seed the `ad` blueprint no longer takes window, step or
# features from a detector, so every request pins them. The 180 s cadence needs
# no timestamp overrides: the default 5% sampling-rate tolerance invalidates
# exactly the windows that straddle a seam. zscore_std_floor is not exposed by
# `ad`; the platform fit uses its default.
# The quickstart's search: an earlier 24-trial search's winner, with k 5 and 10
# (10 won there). A 2-point space runs both points.
SEARCH = {"window_size": "48", "step_size": "8", "n_neighbors": "5,10", "metric": "l2",
          "pca_components": "16", "threshold": "1.215", "feature_names": "std,range,slope,median",
          "trials": 2}


PROJECT = "AD TEP quickstart"
BASE_KEY = "ad-tep-qs"           # promoted trials are keyed <BASE_KEY>-<trial id>
ATTR_KEY = f"{BASE_KEY}-attr"    # the copy --sensor-attribution fits on (fit/optimize.py)


def base_blueprint(key: str = BASE_KEY) -> dict:
    """The quickstart's project and its copy of the canonical `ad` blueprint.

    Everything after it lives in the project: an optimization lands in its
    blueprint's project, and so do the blueprints it promotes, their packages,
    deployments and sessions. A deployment needs one, and the canonical `ad`
    is outside any, so the optimizations search this copy instead. Copying
    needs no admin role, unlike registering a blueprint.

    A copy made before `ad` had a value can't take it, so a run that needs a
    newer value (--sensor-attribution) uses its own copy under another `key`.

    Writes fit/out/project_state.json; returns {project, id, key}.
    """
    slot = "base" if key == BASE_KEY else f"base_{key}"
    path = state_path("project")
    state = load_state(path)
    if "project" not in state:
        found = [p for p in request("GET", f"{api_base()}/projects?limit=1000")["data"] if p["name"] == PROJECT]
        state["project"] = found[0]["id"] if found else request(
            "POST", f"{api_base()}/projects", body={
                "name": PROJECT, "description": "Anomaly Discovery agent on the Tennessee Eastman process"})["id"]
        save_state(path, state)
        log(f"project {state['project']} ({PROJECT})")
    if slot not in state:
        found = [bp for bp in request("GET", f"{agents_base()}/blueprints?project_id={state['project']}&key={key}")["data"]
                 if bp["blueprint_key"] == key]   # never a promoted ad-tep-qs-otr_…
        if found:
            bp = found[0]
            log(f"reusing {key} in {state['project']} ({bp['id']})")
        else:
            bp = request("POST", f"{agents_base()}/blueprints/ad/copy",
                         body={"project_id": state["project"], "blueprint_key": key})
            log(f"copied ad into {state['project']} as {key} ({bp['id']})")
        state[slot] = {"id": bp["id"], "key": bp["blueprint_key"]}
        save_state(path, state)
    return {"project": state["project"], **state[slot]}


def base_for(values: dict) -> dict:
    """The copy a refit of these values runs on: the one Stage 4 fitted them on."""
    return base_blueprint(ATTR_KEY if values.get("pca_per_sensor") else BASE_KEY)


def load_dotenv() -> None:
    """The repo's .env, wherever the script is run from."""
    ad_api.load_dotenv(str(REPO / ".env"))


def log(msg: str) -> None:
    print(f"{datetime.datetime.now():%H:%M:%S} {msg}", flush=True)


FREE_TRIAL_HOST = "try.archetypeai.app"


def free_trial() -> bool:
    """True on the free trial: batch jobs on GPU, serving on CPU, 3 jobs at once, each stopped after 2 hours.

    The free trial is its own deployment, so its endpoint's host says so; a free-trial
    key works nowhere else. Its defaults keep every job under the 2 hours."""
    return urllib.parse.urlparse(api_base()).hostname == FREE_TRIAL_HOST


def manifest() -> dict:
    p = ROLES / "manifest.json"
    if not p.exists():
        sys.exit(f"{p} not found -- run prep/build_roles.py and prep/preflight_roles.py")
    return json.loads(p.read_text())


def base_values(m: dict) -> dict:
    return {"timestamp_column": "timestamp", "data_columns": m["channels"]}


def upload_all(paths: list, jobs: int = 4) -> dict:
    """Platform file ids for `paths`, uploading only what the cache doesn't hold."""
    cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}

    def key(p: Path) -> str:
        st = p.stat()
        # file ids from one deployment don't exist on another
        return f"{api_base()}|{p.relative_to(REPO)}|{st.st_size}|{int(st.st_mtime)}"

    todo = [p for p in paths if key(p) not in cache]
    if todo:
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        log(f"uploading {len(todo)} of {len(paths)} files "
            f"({sum(p.stat().st_size for p in todo) / 1e6:,.0f} MB)")

        def one(p: Path):
            name = "ad-tep-qs-" + str(p.relative_to(REPO)).replace("/", "__").replace(".csv", f"-{stamp}.csv")
            return key(p), upload_file(str(p), rename=name)["file_id"]

        OUT.mkdir(parents=True, exist_ok=True)
        with ThreadPoolExecutor(jobs) as pool:
            for k, fid in pool.map(one, todo):
                cache[k] = fid
                CACHE.write_text(json.dumps(cache, indent=1))  # an interrupted upload resumes
    return {p: cache[key(p)] for p in paths}


def example(name: str, file_id: str, truth: dict) -> dict:
    return {"name": name, "inputs": [{"type": "file", "id": file_id, "format": "csv"}],
            "ground_truth": {"anomaly": truth}}


COLUMN = {"from": {"column": "label"}, "downsampling": "last_record"}
NORMAL = {"from": {"constant": "normal"}, "downsampling": "last_record"}


def state_path(kind: str) -> Path:
    return OUT / f"{kind}_state.json"


def load_state(path: Path) -> dict:
    state = json.loads(path.read_text()) if path.exists() else {}
    # Compare deployments, not endpoint strings: the same deployment answers on
    # more than one hostname, and renaming it must not invalidate run state.
    was = state.get("endpoint")
    if was and deployment(was) != deployment(api_base()):
        sys.exit(f"{path} is from {was}, not {api_base()}: move it aside")
    check_run_is_yours()
    state["endpoint"] = api_base()
    return state


_RUN_CHECKED = False


def check_run_is_yours() -> None:
    """Exit when fit/out/ records a run in a project this key can't see.

    A clone carries this repo's own run in fit/out/: its project, uploads,
    optimizations and blueprints belong to the account that made them, and
    answer 404 to anyone else's key. Every stage would then resume or reuse
    those ids, so stop before the first one does."""
    global _RUN_CHECKED
    if _RUN_CHECKED:
        return
    _RUN_CHECKED = True
    recorded = state_path("project")
    if not recorded.exists():
        return
    saved = json.loads(recorded.read_text())
    if not saved.get("project") or deployment(saved.get("endpoint", "")) != deployment(api_base()):
        return
    try:
        request("GET", f"{api_base()}/projects/{saved['project']}")
    except SystemExit as e:
        if "(404)" not in str(e):
            raise
        sys.exit(f"fit/out/ records a run in project {saved['project']}, which this API key can't see "
                 "(it is this repo's run, or another account's). Move fit/out/ and eval_out/ aside, "
                 "then rerun: Stage 4 finds or creates your own project.")


def save_state(path: Path, state: dict) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=1))


def best_run(opt_state: dict) -> str:
    """The optimization whose best trial scores highest, across fit/optimize.py's runs."""
    best = None
    for r in opt_state.get("runs", []):
        opt = request("GET", f"{agents_base()}/optimizations/{r['optimization']}")
        value = (opt.get("best_trial") or {}).get("objective_value")
        log(f"{opt['id']}: {opt['status']}, best {value}")
        if opt["status"] == "completed" and value is not None and (best is None or value > best[1]):
            best = (opt["id"], value)
    if not best:
        raise SystemExit("no completed optimization with a scored trial: run fit/optimize.py")
    return best[0]


def derive(source: dict, values: dict, key: str, name: str, description: str) -> dict | None:
    """A blueprint that is `source`'s promoted document with `values` changed, created in the
    project: the same fitted detector (models.detection_head), nothing refitted. Only for
    values the fit doesn't read (threshold, output_embeddings). None when this key can't
    create blueprints (403; creating may not be open to free-trial organizations), so the
    caller refits instead. A blueprint already made under `key` is reused."""
    project = load_state(state_path("project"))["project"]
    doc = request("GET", f"{agents_base()}/blueprints/{source['id']}")["document"]
    doc = {k: v for k, v in doc.items() if k != "blueprint_id"}
    doc.update(values={**doc["values"], **values}, name=name, description=description)
    found = [bp for bp in request("GET", f"{agents_base()}/blueprints?project_id={project}&key={key}")["data"]
             if bp["blueprint_key"] == key]
    if found:
        bp = found[0]
        if bp["document"]["models"] != doc["models"]:
            sys.exit(f"{key} ({bp['id']}) runs another detector than {source['key']}: delete it or pick another")
        log(f"reusing {key} ({bp['id']})")
    else:
        try:
            bp = request("POST", f"{agents_base()}/blueprints",
                         body={"blueprint_key": key, "project_id": project, "yaml_document": json.dumps(doc)})
        except SystemExit as e:
            if "(403)" not in str(e):
                raise
            log(f"this key can't create blueprints: {str(e)[:200]}")
            return None
        log(f"created {key} ({bp['id']}): {source['key']}'s detector, "
            + ", ".join(f"{k} {v}" for k, v in values.items()))
    return {"id": bp["id"], "key": bp["blueprint_key"], "values": {**source["values"], **values}}


def promote(opt_id: str, trial_id: str | None, key: str | None = None) -> dict:
    opt = request("GET", f"{agents_base()}/optimizations/{opt_id}")
    trials = request("GET", f"{agents_base()}/optimizations/{opt_id}/trials?limit=1000")["data"]
    tid = trial_id or opt.get("best_trial_id")
    trial = next((t for t in trials if t["id"] == tid), None)
    if not trial or trial["status"] != "completed":
        raise SystemExit(f"trial {tid} of {opt_id} is not a completed trial")
    vals = {**opt["overrides"]["values"], **trial["trial_values"]["values"]}
    if trial.get("promoted_blueprint"):
        bp = trial["promoted_blueprint"]
        log(f"{tid} already promoted -> {bp['blueprint_key']} ({bp['id']})")
        return {"id": bp["id"], "key": bp["blueprint_key"], "trial": tid, "values": vals}
    url = f"{agents_base()}/optimizations/{opt_id}/trials/{tid}/promote"
    body = {
        "name": f"AD TEP quickstart (w {vals['window_size']}, step {vals['step_size']}, k {vals['n_neighbors']}, "
                f"{vals['metric']}, PCA {vals['pca_components']}, threshold {vals['threshold']:.3f})",
        "description": f"Promoted from {opt_id}; detector fitted on the 40 fault-free reference sims."}
    # The platform's key unless one is asked for: <base key>-<trial id>, so
    # ad-tep-qs-otr_... (fit/atai.py's BASE_KEY). Choosing one can take the admin role.
    bp = request("POST", url, body={**body, "blueprint_key": key} if key else body)
    log(f"promoted {tid} -> {bp['blueprint_key']} ({bp['id']})")
    return {"id": bp["id"], "key": bp["blueprint_key"], "trial": tid, "values": vals}


def wait(kind: str, obj_id: str, every_s: int = 30) -> dict:
    """Poll /agents/<kind>/<id> until terminal."""
    last = None
    while True:
        obj = request("GET", f"{agents_base()}/{kind}/{obj_id}")
        now = (obj["status"], json.dumps(obj.get("progress"), sort_keys=True))
        if now != last:
            log(f"{obj_id}: {obj['status']} {obj.get('progress') or ''}")
            last = now
        if obj["status"] in TERMINAL:
            return obj
        time.sleep(every_s)


def aggregate(report: dict) -> dict:
    t = report["targets"]["anomaly"]
    return {**t["aggregate"], "confusion_matrix": t["confusion_matrix"],
            "class_names": t["class_names"]}
