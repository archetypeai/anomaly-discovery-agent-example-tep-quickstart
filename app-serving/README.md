# AD TEP Monitor, served from the platform

A live monitoring workbench for the quickstart's agent. Stage 8's delivery runs are
replayed as if the plant were running now, and every window goes to a **serving
agent** of the detector Stage 6 promoted, on the Archetype AI platform. The answers
come back to a flowsheet, 33 process tags, the anomaly score and an embedding space.

> **It holds a serving deployment while it runs,** and gives it back when you stop it.
> On the free trial it takes one of the 3 jobs an account can run at once.

It serves this repo's winning configuration (k 5) and replays the **delivery** runs
(Stage 8's 4 files, 84 runs), so every served window can be checked against Stage 8's
batch output.

## Architecture

```
  data/prepared/full/tep_full_chunk_*.csv     fit/out/app_blueprint_state.json (the app's blueprint)
                │                                          │ (the replayer reads it too, for the facts it shows)
                ▼                                          ▼                     repo .env: ATAI_API_KEY
┌───────────────────────────┐  GET /status    ┌──────────────────────────────┐          │
│ replayer (node)           │  POST /reset    │ serving bridge (node)        │◀─────────┘
│ one delivery run at a     │  POST /start    │ the API key stays here;      │   POST /query   ┌──────────────────────────┐
│ time, from data/prepared/ │────────────────▶│ keeps the last 48 samples,   │────────────────▶│ serving agent            │
│ waits for each block's    │  admin :9100    │ one query per window         │  the latest 48  │ promoted detector,       │
│ windows before the next   │                 │                              │  samples        │ atai-records,            │
└───────────────────────────┘                 └──────────────────────────────┘◀────────────────│ embeddings on            │
  pub │ sensors/tep (z-scored)                   sub ▲ sensors/tep   │ pub        one record   └──────────────────────────┘
  pub │ tep/raw, tep/status (eng. units)         sub ▲ tep/status    │ ad/results (score, label,
  sub ▲ tep/control, ad/results (pacing)             │ (the step)    ▼ 33 × 768 embedding)
┌─────────────────────────────────────────────────────────────────────────────────────┐
│                     mosquitto · TCP :1890 · WebSockets :9008                        │
└─────────────────────────────────────────────────────────────────────────────────────┘
               sub ▼ tep/raw, tep/status, ad/results, ad/agent   pub ▲ tep/control (play, pause, run, restart, reveal)
                     web app (SvelteKit, :5180, mqtt.js over ws): flowsheet · 33 tags · score · embedding space · detections
```

- **The serving bridge** (`scripts/serving-bridge.js`) is the agent's local end. On
  start it creates a package of the app's blueprint (see
  [The app's blueprint](#the-apps-blueprint-the-winning-configuration-with-embeddings-on)),
  deploys it as `serving` (the agent placed on a worker and loaded) and opens a
  session on the deployment, which is what it queries: the platform supplies the
  `atai-records` serving connectors itself. For every window it sends the
  latest 48 samples as one query, and publishes the answer on `ad/results` with the
  window's timestamps put back (a served agent numbers the samples 0–47 within a
  query).
- **A served agent keeps nothing between queries**, so the bridge keeps the buffer
  and every query carries the whole window. It also answers `GET /status`,
  `POST /reset` and `POST /start` on :9100, which the replayer calls: a run switch
  clears the buffer, so no window mixes two runs.
- **The API key never reaches the browser.** The bridge reads `ATAI_API_ENDPOINT` and
  `ATAI_API_KEY` from the repo's `.env`, the same file the Python stages use.
- **On exit** (Ctrl-C, `npm run stop`) the bridge cancels its session, stops its
  deployment, and deletes both and its package. If it's killed hard, the ids are
  still in `fit/out/app_serving_state.json`, and `python3 fit/cleanup.py --yes`
  removes them. A session that stops taking queries (cancelled elsewhere, or its
  deployment ended) is deleted and replaced on the next window, with a new
  deployment if the old one is gone, retrying while the serving workers are all
  taken. If anything can't be deleted on exit, the bridge says so and keeps the
  ids for `fit/cleanup.py`. See [Stop and clean up](#stop-and-clean-up).
- **It holds the deployment for as long as it runs, and says what it is doing.** Starting
  retries (15 s, doubling to 2 min) while the serving workers are all
  taken, and windows wait in the bridge's queue until the session is running; the
  replayer waits too. The phase (starting, waiting, running, replacing, stopped) goes out on
  `ad/agent`, retained, and shows in the menubar badge and in Settings; an MQTT will
  clears a stale "running" if the bridge is killed. Both scripts read the repo's
  `.env` and then `app-serving/.env` (`scripts/common.js`); an `ATAI_*` line in
  `app-serving/.env` is ignored, so the key lives in one place.

## The app's blueprint: the winning configuration with embeddings on

The embedding view needs each window's embeddings, and agents return them only
when their blueprint has `output_embeddings: true`. Stages 4–10 keep it **off**:
embeddings are 33 × 768 numbers per window, so Stage 8's outputs would grow from
about 100 KB a file to hundreds of MB, for a view only this app shows. A package
runs a blueprint exactly as promoted and can't turn an output on, so the app gets
a blueprint of its own, in the same project:

```sh
python3 fit/app_blueprint.py          # once, from the repo root: seconds
```

- **Stage 6's agent, embeddings on.** It creates a blueprint in the project from
  Stage 6's promoted document (`POST /agents/blueprints`) with only
  `output_embeddings: true` changed: the same fitted detector, threshold and values,
  nothing refitted. A Developer or Admin key may create blueprints. Copying Stage 6's
  blueprint with the value as an override is refused: a blueprint with a fitted
  detector takes no value override.
- **It serves the app and `fit/library_embeddings.py`, nothing else.** Without it,
  the bridge serves Stage 6's blueprint, which has no embeddings, and says so: the
  app works, but the embedding view gets no live trail.
- **On the free trial,** creating blueprints is refused (403), so it refits instead:
  a 1-trial optimization with every winning value pinned plus
  `output_embeddings: true`, promoted (~5 min). Its validation scores are printed next
  to Stage 6's.

It writes `fit/out/app_blueprint_state.json`. The bridge uses that blueprint only
if it was made from the current `fit/out/test_state.json` blueprint, on the same
deployment.

## The embedding space: the reference library, recomputed

The promoted detector is a registry artifact (`aar_…`) with no download route, and
the Optimizations and Evals APIs return values, metrics and predictions, not
embeddings. So the windows the detector was fitted on are recomputed, and the result
is **committed**: `static/detector-view.{json,bin}` (about 320 KB) is all the
embedding view reads, so a clone needs no run for it. It depends only on the
configuration (window 48, step 8, Omega 1.5, the 40 library runs), not on which fit
promoted the blueprint. **Rerun it only if your Stage 4 picks a different window or
step**, or the trail would land in a cloud of different windows:

```sh
python3 fit/library_embeddings.py     # only for a different configuration: 40 batch runs, ~8 min
```

It runs the 40 library files in **batch** through a package of the app's blueprint
(above), at the winning step 8 with `output_embeddings: true`: the same windows and
encoder as the fit, 2,280 of them. PCA 1–2 of their embeddings, whitened, gives the cloud and the
projection, in `static/detector-view.{json,bin}`. Each live window's embedding from
the served agent goes through the same projection. The detector's own PCA is fitted
on these embeddings too, but it can't be read to confirm the axes, so the view is a
recomputed one. The repo has its output, so rerun it only for a different window or
step.

## Which sensors: the agent's own split

With an agent fitted with sensor attribution (Stage 4's `--sensor-attribution`), every
answer carries a `sensor_score_<tag>` per tag, the agent's split of its score by
sensor, adding up to the score minus 1. The bridge passes them on, and the **Sensors**
view (the bar-chart tab next to Plant, Embedding space and Detections) shows two
readings, each as a tag's share of the score above 1:

- **The episode**, open or the latest: its windows' sensor scores added up, the way
  Stage 9b reads a faulty run. The one to act on.
- **The latest window**: moves every 24 minutes, and says little under the threshold,
  where there is almost nothing above 1 to split.

The Detections log adds each episode's top two sensors. The plate's tint stays the
input's deviation, a different reading: a tag far from its usual level is not always
the one the agent's score rests on. Without attribution, the view says the agent
returns no sensor scores, and everything else is unchanged.

## Run it

Prerequisites: Node 20+, `brew install mosquitto`, and Stages 4–8 run on the deployment the app will serve from. In the [repo README](../README.md) this is Stage 11
(`fit/out/test_state.json` names the promoted blueprint). Then:

```sh
python3 fit/app_blueprint.py          # once, from the repo root: the app's blueprint, embeddings on (~5 min)
cd app-serving
npm install
npm run dev                           # broker + serving bridge + replayer + web
open http://localhost:5180
```

When you're done, stop it and check it cleaned up: [Stop and clean up](#stop-and-clean-up).

### Pace

The platform answers a window in under a second, so the replay is paced by the
platform: the replayer publishes a block of samples and waits for its windows.
It asks about a window every 8 samples, the step Stage 4's optimization chose and
every stage uses (read from `fit/out/test_state.json`, not set here): about 115
windows and 2 minutes a run, with the same windows, scores and alarms as Stage 8's
delivery. A detection (3 windows over the line) spans 48 minutes of process time.

## Stop and clean up

A running app holds a serving deployment, and so a serving worker, until the bridge
stops it. Closing the browser tab does not stop it.

1. **Stop the app.** Press Ctrl-C **once** in the `npm run dev` terminal and
   wait for `bridge: deleted its session(s), deployment and package …`; a second Ctrl-C can cut
   that short. Or, from `app-serving/` in any terminal (also for an app started
   in the background or from a terminal since closed):

   ```sh
   npm run stop      # SIGTERM to the bridge, waits up to 60 s for it, stops the rest, checks the ports
   ```

   Either way the bridge cancels its session, stops its deployment, deletes them
   and its package, and removes `fit/out/app_serving_state.json`. `npm run stop` ends with
   `all ports free (1890 · 9008 · 9100 · 5180)`; a port still held names its process.

2. **Check nothing is left**, from the repo root:

   ```sh
   ls fit/out/app_serving_state.json        # "No such file": the bridge cleaned up
   set -a; source .env; set +a
   curl -s "${ATAI_API_ENDPOINT%/api}/api/agents/deployments?status=ready&limit=100" -H "Authorization: Bearer $ATAI_API_KEY" \
     | jq -c '.data[] | select(.kind=="serving") | {id, package_id, project_id, created_at}'
   ```

   No line means no serving deployment of your organization is up (other
   people's in your organization may show up too; `package_id` tells them apart).

3. **If something is left** (the bridge was killed hard with `kill -9`, the
   machine slept or lost power, or it printed `not everything was deleted`), the
   ids are still in `fit/out/app_serving_state.json`:

   ```sh
   python3 fit/cleanup.py            # lists what it would delete, stage by stage
   python3 fit/cleanup.py --yes      # deletes it
   ```

   It lists the package's deployments and their sessions, so it also finds ones the
   bridge replaced; it cancels a session and stops a deployment before deleting
   them, and removes the state file when done. Without a state file, a deployment
   of yours from the listing above can be stopped by its id:

   ```sh
   A="${ATAI_API_ENDPOINT%/api}/api/agents"
   curl -s -X POST "$A/deployments/<dpl_id>/stop" -H "Authorization: Bearer $ATAI_API_KEY" \
     -H "Content-Type: application/json" -d '{}'
   ```

   Its sessions (`GET $A/sessions?deployment_id=<dpl_id>`), then the deployment,
   then its package (`package_id`) can then be deleted with `DELETE`, in that
   order: each holds the next.

`fit/library_embeddings.py`'s 40 batch sessions, their deployment and package, if you ran it, hold no serving
worker; `fit/cleanup.py --yes` deletes them too, with the rest of the platform
path's (see the [repo README](../README.md)), whenever you're done with them.

## Ports

| MQTT TCP | MQTT WS | Web | Agent admin |
|---|---|---|---|
| 1890 | 9008 | 5180 | 9100 (the serving bridge) |

## Layout

| Path | What |
|---|---|
| `scripts/common.js` | the repo and the two `.env` files, shared by the bridge and the replayer |
| `scripts/serving-bridge.js` | the agent's local end: broker ↔ serving agent on the platform, and the admin API the replayer calls |
| `scripts/replayer.js` | replays Stage 8's delivery runs one at a time, paced by the agent, at the blueprint's step |
| `scripts/run-broker.sh`, `scripts/stop.sh`, `mosquitto/` | the broker on 1890 / 9008, and stopping everything (matched by `--app=tep-serving`, so other demos are left alone) |
| `static/detector-view.{json,bin}` | the recomputed reference cloud and projection, from `fit/library_embeddings.py` |
| `src/` | the SvelteKit workbench on the Archetype AI design system (0.19: the labs Menubar, Pane captions in its `Label`, segmented Tabs, Table, Progress) |
| `CLAUDE.md`, `ds-manifest.json` | the design system's rules and component catalogue for a coding agent, from `npx @archetypeai/ds-cli add ds-config-codeagent --claude` |

## Licence and data

The same as the repo: TEP data from Rieth et al. (2017), Harvard Dataverse,
[doi:10.7910/DVN/6C3JR1](https://doi.org/10.7910/DVN/6C3JR1); see the
[repo README](../README.md#data-attribution).
