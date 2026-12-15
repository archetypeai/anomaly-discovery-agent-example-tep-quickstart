# Anomaly Discovery on the Tennessee Eastman Process: quickstart

> **Sensor attribution** (`--sensor-attribution` in Stage 4) needs an `ad` that lists the
> `attribution` value (`GET /api/agents/blueprints/ad`); production didn't yet on 2026-12-14.
> The expected outputs below are from production without it. Where `ad` lacks the value, leave
> the flag out: every stage runs as before, and Stage 9b has nothing to read.

## TL;DR

- **What:** an agent that watches a chemical plant's 33 process variables,
  sampled every 3 minutes, and every 24 minutes scores how far the process has
  moved from normal over the last 2.4 hours. It is fitted
  on **normal operation only**: no fault is labelled, collected or shown to it
  before deployment. Each window is embedded with frozen Omega 1.5, fused with
  per-channel statistics, and scored by a Local Outlier Factor detector.
- **Data:** the Tennessee Eastman Process, Rieth et al. (2017) release
  ([public domain](#data-attribution)): one simulated plant, run many times,
  with 20 kinds of fault.
  - **Training and scoring:** 40 fault-free runs (training), then incidents
    of every fault type, split into validation and test.
  - **Delivery:** 84 more runs of the plant, 80 of them faulty, with their
    labels held back.
- **The lifecycle:**

| stage | what happens | time |
|---|---|---|
| 0 | download the dataset (1.4 GB) and convert it | ~7 min |
| 1a–1c | check the raw data, cut it into runs, check again | ~50 s |
| 2–3 | build the files the platform receives, and check them | ~1 s |
| 4 | **Optimize:** fit on the normal runs, with sensor attribution on, and score 2 settings on validation | 8 min |
| 5 | **promote** the best setting, and score normal data it has never seen (`val_normal`) | 3 min |
| 6 | **set the operating point:** the threshold for a false-alarm budget, from those scores alone, pinned in the agent | 3 min |
| 7 | **test** that agent once with the Evals API | 4 min |
| 8 | **deliver:** package it, deploy it in batch, run a session over each delivery file | 3 min |
| 9 | **score** the delivery against the held-back labels, and check the budget held | seconds |
| 9b | **which sensors** the agent puts first for each fault, against the sensors each fault acts on | seconds |
| 10 | **serve:** the same package deployed for serving, answering one window per query in a session, checked against Stage 8 | ~1–4 min |
| 11 | optional: **watch it live**, the delivery replayed through a serving session ([`app-serving/`](app-serving/README.md)) | seconds once (the app's blueprint), then ~2 min a run |

  About **35 minutes** end to end, 27 of them on the platform. Platform times
  vary with load; Stages 4–10 were measured on production on 2026-12-02. On the free
  trial the same day, Stages 4–8 took about 17 minutes ([below](#on-the-free-trial)).

- **One configuration throughout.** Stage 4's optimization chooses the
  configuration and Stage 6 its threshold, and every later stage runs exactly
  that, step included: the eval, the delivery, serving and the app all score a
  window every 8 samples (24 minutes). A package runs a promoted blueprint as it is, with no
  per-run overrides, so anything a later stage needs, such as scores in the
  output, is pinned in Stage 4's optimization.

- **Which sensors drove a score:** with sensor attribution, every output row also has a
  `sensor_score_<tag>` column for each of the 33 tags, splitting the window's score by
  sensor. It is fitted into the agent in Stage 4, and Stage 9b checks it against what
  each fault is known to act on.

- **The platform lifecycle** (Agent Lifecycle 2.0): everything lives in one
  **project**. The quickstart copies the canonical `ad` blueprint into it,
  optimizes the copy, promotes the best trial, sets its threshold for a
  false-alarm budget, tests it, then **packages** it
  (models resolved once), **deploys** the package as `batch` or `serving`, and
  runs **sessions** on the deployment: a batch session runs over input files, a
  serving session answers `/query`. No step needs an admin key: Stages 6 and 11 create a
  blueprint, which a Developer key may, and refit where that's refused. Moving from
  bundles and instances: [MIGRATION.md](MIGRATION.md).

```mermaid
flowchart LR
  p["project"] --> c["copy of <code>ad</code>"] --> o["optimization<br/>Stage 4"] --> b["promoted blueprint<br/>Stage 5"]
  b --> t["at the chosen threshold<br/>Stage 6, + eval (7)"]
  t --> k["package"]
  k --> db["deployment: batch"] --> sb["a session per file<br/>Stages 8, 11 library"]
  k --> ds["deployment: serving"] --> ss["a session, <code>/query</code><br/>Stage 10, the app"]
```

- **Skip the 1.4 GB download:** Stage 1's prepared files and the role files are
  in the repo, in Git LFS. See [Shortcuts](#shortcuts-skip-the-download).
- **On the free trial** (`try.archetypeai.app`) the same commands work, with no
  extra flags. See [On the free trial](#on-the-free-trial).

## The scenario

- **A plant has normal operation on record and no labelled fault library**: the
  faults that will happen have not happened yet. Here that record is 40
  fault-free runs of the Tennessee Eastman Process, 25 hours each.
- **Settings are chosen on the plant's incident record** (validation): one run of
  every fault type, plus ten more fault-free runs.
- **We report how the agent does on incidents it has never seen** (the test), once.
- **We then run it over more of the plant's operation** (the delivery), with
  its labels hidden, and score the outputs afterwards: how many faults it
  catches, how soon, and how often it fires on normal operation.

### The plant and its faults

A closed-loop simulation of a chemical plant (Downs & Vogel, 1993): five units
(reactor, condenser, separator, compressor, stripper), 41 measurements and 11
controller outputs, sampled every 3 minutes. Controllers compensate for
disturbances, so several faults show mainly in what the controllers *do*. This
example uses 33 variables: the 22 continuous measurements and the 11 controller
outputs. The other 19, laboratory analysers, update only every 6–15 minutes.

The 20 faults (IDV 1–20): step changes (1–7), random variations (8–12), a slow
drift (13), sticking valves (14, 15) and five undisclosed mechanisms (16–20). The
literature agrees that **IDV 3, 9 and 15 are essentially undetectable**: under
control, their effect sits below the measurement noise. Every faulty run is
48 hours: 8 hours of normal operation, then the fault.

### The runs, and what each role's files are

Each simulation run is independent (its own noise and disturbance seeds), so the
**run** is the unit no two roles share.

| role | runs | files | rows (normal / anomaly) | labels | used in |
|---|---|---|---|---|---|
| library (training) | 40 fault-free 25 h runs | 40, one per run | 20,000 / 0 | all `normal`, by a constant | 4: every trial |
| validation | 10 fault-free 48 h runs (`val_normal`) + slice 01: 1 fault-free run and run 1 of each of the 20 faults | 2 | 13,760 / 16,000 | `label` column | 4: scores each trial; 5–6: `val_normal` sets the threshold |
| test | slices 02–04: 3 fault-free runs and runs 2–4 of each fault | 3 | 12,480 / 48,000 | `label` column | 7: scored once |
| delivery | 4 fault-free runs and 4 runs of each fault, drawn with a seed | 4 | 16,640 / 64,000 | none (held back in `_labels.csv` sidecars) | 8: run; 9: scored against the held-back labels |

- **`label`** is `anomaly` from a faulty run's onset (hour 8) and `normal`
  everywhere else, so a faulty run's first 8 hours count as normal operation.
- **Slices and delivery chunks** each join 21 runs into one file, with a one-day
  gap in the timestamps between runs. The platform marks any window across a gap
  invalid instead of mixing two runs.
- **The library is one file per run, 40 runs.**
  - *One file per run* because runs are separate simulations: joined into one
    file, the windows across each boundary would be lost (about 200 in all at
    window 48, step 8). It also keeps each run identifiable, which is how Stage 3
    proves no run is in two roles.
  - *40 runs* because one 500-row run is short (the preflight wants about 2,000
    rows), and 40 give 2,280 windows: well above what the detector's k ≤ 20
    neighbours and 20 PCA components need, and still a fit of about a minute.
    Fits slow to 12–20 minutes above about 3,200 windows. The dataset has 500 fault-free 25-hour runs; the other 460 are
    unused.

## Setup

```sh
git clone https://github.com/archetypeai/anomaly-discovery-agent-example-tep-quickstart.git   # needs Git LFS
cd anomaly-discovery-agent-example-tep-quickstart
./setup.sh
source .venv/bin/activate          # every later command assumes this
```

`setup.sh` fetches the data (Git LFS), creates `.venv`, installs `requirements.txt`
(numpy, pandas) and writes `.env` with `ATAI_API_KEY`, from your environment or a hidden
prompt (the key is needed from Stage 4 on, and is never printed). It then checks the key
before any long job does: it asks production and the free trial which one accepts it and
sets `ATAI_API_ENDPOINT` to that one, so a free-trial key works without choosing the
endpoint by hand. Safe to rerun, and rerunning it is the quick way to check a key and
endpoint: it ends with `ready`, or says the key was rejected by both.

**Python 3.10 or newer** is needed (last tested on 3.12). macOS's built-in `python3` is
3.9, which is too old: install a newer one first (`brew install python`). `setup.sh` uses
the newest Python it finds and says so if there is none.

- **The API key** can have any role: no stage needs an org admin. Your platform
  deployment must serve the lifecycle APIs; `curl -s -o /dev/null -w '%{http_code}\n'
  "${ATAI_API_ENDPOINT%/api}/api/agents/sessions?limit=1" -H "Authorization: Bearer
  $ATAI_API_KEY"` should print `200`.
- **Another deployment** (not production or the free trial): set `ATAI_API_ENDPOINT`
  in your shell before `./setup.sh`; it is tried first and kept if it accepts the key.
- **A variable already set in your shell wins over `.env`,** in the Python stages
  and in `app-serving/`. If your shell profile exports `ATAI_API_KEY` or
  `ATAI_API_ENDPOINT` for another deployment, unset them for this repo
  (`env -u ATAI_API_KEY -u ATAI_API_ENDPOINT python3 …`). `./setup.sh` checks this: when
  your shell sets either one to a different value than `.env`, it names the variable to
  unset instead of saying `ready`.
- **Sensor attribution** needs a deployment whose `ad` lists `attribution` and
  `pca_per_sensor` (`GET /api/agents/blueprints/ad`). Where it doesn't, run Stage 4
  without `--sensor-attribution`.
- **The project** is created by Stage 4 the first time, named `AD TEP quickstart`
  (`PROJECT` in `fit/atai.py`), or reused if you already have one of that name.
  Its id and its copy of `ad` are kept in `fit/out/project_state.json`. The one
  committed here is this repo's run: move `fit/out/` and `eval_out/` aside before
  your own (see [The stages](#the-stages)).

### Shortcuts: skip the download

Both Stage 1's output (`data/prepared/`, 66 MB) and Stage 2's (`data/roles/`,
70 MB, largely the same files) are in the repo, in Git LFS; a clone fetches
them (`git lfs pull` if it did not).

- **Skip Stages 0–2:** `data/roles/` holds everything Stages 3–9 read: the
  library, validation and test files, the delivery files and every label
  sidecar.

  ```sh
  python3 prep/preflight_roles.py    # Stage 3: 180,835 checks passed
  ```

- **Skip Stages 0–1** and build the role files yourself:

  ```sh
  python3 prep/run_preflight.py --window-size 48 --step-size 8   # 1c, to confirm
  python3 prep/build_roles.py                                    # Stage 2
  python3 prep/preflight_roles.py                                # Stage 3
  ```

Then go to [Stage 4](#stage-4-optimize).

### On the free trial

The free trial (`ATAI_API_ENDPOINT=https://try.archetypeai.app/api`, in
`.env.example`) runs at most 3 jobs per org at once and stops every job after 2
hours (`DeadlineExceeded`, with no output). `fit/atai.py`'s `free_trial()` is true
when the endpoint's host is `try.archetypeai.app` (a free-trial key works nowhere
else), and then these defaults change, each script saying so when it starts:

| stage | default | free-trial default | why |
|---|---|---|---|
| 7 `fit/test.py` | one eval of the 3 test slices | `--pieces 2`: each slice cut in two at run boundaries, 6 evals, 3 at a time, pooled | keeps each eval well inside 2 hours |
| 8 `fit/deliver.py` | `--parallel 5` | `--parallel 3` | 3 jobs at once |
| 11 `fit/library_embeddings.py` | 4 sessions at a time | 3 | 3 jobs at once |

**Stages 6 and 11 refit on the free trial.** Elsewhere they create a blueprint from a
promoted one with one value changed (the threshold; `output_embeddings`), which takes
seconds. The free trial refuses creating blueprints (`403 capability_locked: Creating
blueprints is not available in the free trial`), so both run a 1-trial optimization
instead, pinning every value of the trial plus the new one, and promote it: about 5
minutes each, with the same scores (the fit is deterministic). Each says so when it
starts (`this key can't create blueprints: …`); nothing to set.

A flag you give wins (`--pieces 1`). Stage 7 with `--pieces 2` loses only the
windows across a cut (5 per cut, 15 in all); they span two runs, so they are
abstained either way, but the platform's macro-F1 counts an abstention as a miss,
so it reads a little higher than one eval's. A queued job may already be on the
clock: keep other jobs, `app-serving/` included, off the account while Stages 5
to 8 run, and run `fit/library_embeddings.py` before starting `app-serving/`,
since its serving deployment holds one of the 3 slots for as long as it runs.

Measured on the free trial on 2026-12-02, beside production the same day, when both
refitted in Stages 6 and 11; both gave the same scores, threshold and results at every
stage:

| stage | free trial | production |
|---|---|---|
| 4 Optimize | 5½ min | 6½ min |
| 5 promote, score `val_normal` | 1 min | 2½ min |
| 6 refit and check | 5 min | 7½ min |
| 7 test | 2½ min (6 evals, 3 at a time) | 3½ min (1 eval) |
| 8 deliver | 3 min (3 files, then 1) | 3 min |
| 10 serve: median query | 824 ms | 234 ms |
| 11 app blueprint; library view | 4 min; 10 min | 5 min; 13 min |

Stage 7's macro-F1 reads 0.7401 there against 0.7390, from the 15 windows the cuts
leave out.

## The stages

**Before your first run, and to run again from scratch,** move `fit/out/` and
`eval_out/` aside: they hold this repo's run (state files with its ids), and with
them every stage resumes that run instead of starting yours. Its project and
blueprints belong to the account that made them, so a stage stops at once when
your key can't see the recorded project. Without `fit/out/project_state.json`,
Stage 4 finds your `AD TEP quickstart` project by name, or creates it, and reuses
its copy of `ad`. Every script runs from the repo root and is safe to rerun.

To keep this repo's state, set `AD_TEP_OUT` instead of moving `fit/out/`: every stage
then keeps its ids and state in that folder (`export AD_TEP_OUT=$PWD/fit/out.mine`).
Move `eval_out/` aside all the same: Stages 5, 6 and 8 reuse an output that is already
there rather than scoring again.

### Stage 0: download

```sh
pip install -r requirements-download.txt   # pyreadr: only this stage needs it
python3 prep/download.py          # 1.4 GB from Harvard Dataverse, MD5-checked → data/raw/ (5.7 GB of CSV)
```

`pyreadr` is kept out of `requirements.txt` because the [shortcuts](#shortcuts-skip-the-download)
never use it, and where it has no prebuilt wheel its build failure would stop numpy and
pandas from installing too.

Four files, by their Dataverse file id, each checked against the MD5 the dataset
publishes, then converted from R's `.RData` to CSV. The release can only be
downloaded whole: the faulty 48-hour file alone is 837 MB.

### Stage 1: check, prepare, check again

```sh
python3 prep/run_preflight.py --raw                        # 1a: the raw files, read-only
python3 prep/prepare_tep.py                                # 1b: library, validation and test files (38 MB)
python3 prep/prepare_full_eval.py                          # 1b: the delivery files (28 MB)
python3 prep/run_preflight.py --window-size 48 --step-size 8   # 1c: the prepared files, read-only
```

- **1a** runs Archetype AI's preflight checks on one fault-free run, and a purity
  and staircase check on each file. **Expect:** `6 PASS, 3 WARN, 0 FAIL, 1 INFO`
  on the fault-free training file, and one `analyser_staircase` WARN on each of
  the other three. Each WARN prescribes a prep decision: z-score every channel,
  build the library from many short runs, drop the 19 analyser channels.
- **1b** cuts 66 MB out of the raw 5.7 GB into `data/prepared/`: 40 of the
  500 fault-free 25-hour runs, 18 of the 500 fault-free 48-hour runs and 8 runs of
  each fault, on 33 of the 52 variables (the faulty 25-hour file is not used). It
  z-scores every channel with the library runs' statistics only, gives each row a
  timestamp (180 s apart within a run, a day's gap between runs) and writes a
  label sidecar per file. **Expect:** `channels: 33   wrote data/prepared/{40 reference
  files, tep_val_normal, 4 eval slices, …}`, then `wrote 4 chunks (4 faulty + 0
  normal-only), 80,640 rows`.
- **1c** re-checks the prepared files. **Expect:** 40 checks `PASS` and one WARN
  (`nshot_support`: each 500-row run is short on its own, which is why the library
  is 40 of them). It predicts **940 invalid windows per slice** at window 48: the
  windows that cross a gap between runs.

### Stage 2: build the role files

```sh
python3 prep/build_roles.py           # → data/roles/
```

Assigns Stage 1's files to roles; nothing is re-cut. The library files are
linked as they are; validation and test get a `label` column from their
sidecars; the delivery files (the 4 chunks, and `val_normal`, which Stage 5 runs
the agent on so Stage 6 can set its threshold) keep no label column; every sidecar goes to
`data/roles/labels/`. **Expect:**

```
library: 40 files, 20,000 rows, all normal
validation: tep_eval_slice_01.csv 4,160 normal / 16,000 anomaly rows
validation: tep_val_normal.csv 9,600 normal / 0 anomaly rows
test: tep_eval_slice_02.csv 4,160 normal / 16,000 anomaly rows
test: tep_eval_slice_03.csv 4,160 normal / 16,000 anomaly rows
test: tep_eval_slice_04.csv 4,160 normal / 16,000 anomaly rows
delivery: 4 chunks + val_normal under data/roles/delivery, labels held back in data/roles/labels
```

### Stage 3: check the role files against the platform's rules

```sh
python3 prep/preflight_roles.py
```

It checks:
- every row's label against its sidecar, and only `normal` / `anomaly`;
- both classes in validation and in test (macro-F1 scores a missing class 0);
- no label column in the delivery files, the manifest's channels in each, and a
  sidecar for each;
- no run in two roles (a run is its source file and its id). `val_normal` is the
  one file in two: in `data/roles/delivery/` so Stage 5 can run the agent on it and
  Stage 6 set the threshold from its scores, never scored as delivery.
- the manifest against the files on disk.

**Expect:** `218 simulation runs, each in one role`, then `180,835 checks passed`.

### Stage 4: Optimize

```sh
python3 fit/optimize.py --sensor-attribution
```

**`--sensor-attribution`** fits an agent that says which sensors made each score. It
sets `attribution: true`, and each output row then has a `sensor_score_<tag>` column per
tag next to the score; [below](#which-sensors-drove-a-score-sensor-attribution) is how
to read them. It is chosen here, when the agent is fitted, not afterwards: the split
needs a detector whose PCA was fitted for each sensor separately (`pca_per_sensor:
true`). Without the flag, `python3 fit/optimize.py` fits the agent as before, and every
later stage works the same, without the split.

1. **Project:** create the project `AD TEP quickstart` (or reuse yours of that
   name) and copy the canonical `ad` blueprint into it as `ad-tep-qs-attr`
   (`ad-tep-qs` without the flag; a copy made before `ad` had the attribution values
   can't take them) (`POST /api/projects`, `POST /api/agents/blueprints/ad/copy`). An
   optimization lands in its blueprint's project, and so does everything made
   from it; a deployment needs one. **Writes:** `fit/out/project_state.json`.
2. **Upload** the 40 library files and 2 validation files once. The ids are cached
   in `fit/out/uploads.json`.
3. **Optimize:** create an optimization on that copy. Every library row is
   a training example labelled `normal`; each validation file is scored on its
   `label` column, each window by its last row. The platform embeds every window
   with Omega 1.5, fits the detector on the library and reports macro-F1 on
   validation.
4. **Search space:** two settings, window 48, step 8, L2, PCA 16, threshold
   1.215, features `std,range,slope,median`, `output_score` on, with **k = 5** and **k = 10**: the
   winner of an earlier 24-trial search on this data, where k was 10. A space with
   fewer points than the budget runs every point. The step chosen here is the
   step every later stage uses: window 48 at step 8 means a score every 24
   minutes, from the eval to the app.

**Expect:** `uploading 42 of 42 files (16 MB)`, `2 trial(s), searching
['n_neighbors']`, then the ranking. Ours:

```
otr_…  completed {"n_neighbors": 5}   macro_f1 0.8547  foreground_macro_f1 0.8723  detection_recall 0.7805  detection_precision 0.9886
otr_…  completed {"n_neighbors": 10}  macro_f1 0.8540  foreground_macro_f1 0.8703  detection_recall 0.7720  detection_precision 0.9974
```

k = 5 wins by 0.0007, a tie in practice. These are without `--sensor-attribution`. With
it, our run's k = 5 scored macro-F1 0.8526 (detection recall 0.7735), 0.002 under. The
threshold pinned here (1.215) only labels windows so that macro-F1 can rank the settings;
Stage 6 sets the agent's.
Try others with `--new` and
`--window`, `--step`, `--k`, `--metric`, `--pca`, `--threshold LOW:HIGH`,
`--features`, `--trials`. **Writes:** `fit/out/optimize_<optimization id>.json`.

#### Which sensors drove a score: sensor attribution

With `--sensor-attribution`, every output row gets a `sensor_score_<tag>` column per tag
(`sensor_score_xmeas_1` … `sensor_score_xmv_11`), the window's score split by sensor.

- **They add up to `anomaly_score − 1`, not to the score.** A score of 1 is "as dense as
  its nearest normal windows", nothing unusual; only the part above it is split. Divide
  each by `anomaly_score − 1` to read it as a share.
- **A negative score pulls the window toward normal:** that sensor made it look more like
  its nearest normal windows, not less.
- **A sensor is its Omega embedding and its 4 statistics together.** The split says which
  sensor, not whether its shape or its level.
- **Why the baseline of 1.** For each sensor, the agent takes its share of the window's
  distances to its nearest normal windows, times the score, minus the share those
  neighbours give the same sensor among their own. Summed over sensors, that is the score
  minus 1, so an ordinary window has almost nothing to hand out.

**What it changes in the fit.** With PCA per sensor, `pca_components` counts components
for each of the 33 tags, so the flag fits 1 per sensor where the run without it fits 16
in all. In our run (k 5), validation macro-F1 fell as the count grew: 0.8526 at 1,
0.8483 at 2, 0.8335 at 4, 0.7944 at 16; the agent without attribution scores 0.8547.
**What it needs:** `metric` `l1` or `l2` (here `l2`) and PCA per sensor, both set by the
flag. A split the agent can't make doesn't fail the session: it only posts a warning event
(`sensor attribution skipped: …`) and leaves the columns empty, so Stage 9b checks every
output before reading it.

### Stage 5: promote, then score normal data it has never seen

```sh
python3 fit/calibrate.py
```

1. **Promote** the best trial to a blueprint in the project, `ad-tep-qs-<trial>`
   (the platform's default key; choosing one takes the admin role): its settings
   and fitted detector become a reusable model. `--trial otr_…` picks another trial;
   `--blueprint-key` chooses the key.
2. **Score `val_normal`:** package the blueprint, deploy it as `batch`, and run one
   session on `val_normal`: 10 fault-free 48-hour runs that the detector was not
   fitted on and that no setting was chosen by. Its scores are what normal running
   looks like to this detector, and the only thing Stage 6 reads.

**Expect** (ours):

```
promoted otr_… -> ad-tep-qs-otr_… (blp_…)
package pkg_… on ad-tep-qs-otr_…
batch deployment dpl_…
session ses_… on tep_val_normal.csv
  verified: output covers the full input (100.0%)

tep_val_normal.csv: 1,195 windows, 45 invalid (they span two runs); scores median 1.060, 99th percentile 1.219, max 1.279; 1.48% over Stage 4's 1.215
```

- **Stage 4's threshold (1.215) is not the agent's yet.** Macro-F1 needs a threshold
  to label windows, so Stage 4 pins one to rank the settings. Stage 6 sets the one the
  agent will alarm at.

About 3 minutes. **Writes:** `fit/out/calibrate_state.json` and
`eval_out/calibration/ad-output-val_normal.csv`.

### Stage 6: set the operating point for a false-alarm budget

```sh
python3 fit/operating_point.py --false-alarms-per-week 1 --windows-in-a-row 3   # choose the threshold from a budget
python3 fit/operating_point.py --false-alarms-per-day 0.5 --windows-in-a-row 3  # the same, counted a day
python3 fit/operating_point.py --threshold 1.200 --windows-in-a-row 3          # or set it yourself
```

Two settings decide how often an alarm rings, and neither changes the scores. Only
the first is a setting of the AD agent:

- **The threshold** (agent config): the blueprint's `threshold`. The agent labels a
  window `anomaly` when its `anomaly_score` is over it.
- **The windows in a row** (not agent config): how many windows labelled `anomaly`
  in a row ring an alarm. The AD agent has no such setting: it labels each window on
  its own, and whatever reads its labels applies this rule: Stage 9, `fit/serve.py`,
  the app, or your own alarm system. Each extra window adds 24 minutes at step 8, and
  removes most one-off crossings.

Stage 6 needs both because a false-alarm budget counts alarms, and what counts as an
alarm depends on the rule: at 1.219, `val_normal`'s runs would ring 30 alarms in four
weeks at one window, 5 at two in a row, none at three.

Set the false-alarm budget the way the people who answer the alarms count them: alarms a
week or a day (`--false-alarms-per-week`, `--false-alarms-per-day`), not a share of windows. At step 8 there are 60 windows a day, so 2% of
windows is more than one a day, yet three in a row rarely happens on normal data.

1. **Choose**, from Stage 5's scores on `val_normal` alone: the lowest threshold at
   which `val_normal`'s runs would have rung at most that many false alarms a week (or
   a day), an alarm being `--windows-in-a-row` windows in a row over it. No fault data
   is read: the windows in a row are chosen by how much delay you accept, and
   detection is measured afterwards, by the test.

   **Or set the threshold yourself** with `--threshold` (one of the three flags, not two),
   for example a value from another site or from `fit/tune_threshold.py`. Stage 6 then
   shows what `val_normal` would have rung at it before pinning it
   (`your threshold 1.2 would have rung 2 false alarm(s) in 19.2 days, 0.73 a week`),
   and Stage 9 reports the delivery's false alarms with no budget to check them against.
2. **Pin it in the agent.** `predicted_label` comes from the blueprint's threshold, and
   a package carries no values. A promoted blueprint's threshold can't be changed on a
   copy either (`overrides.values.threshold` is refused). The fit doesn't read the
   threshold, though: it is only compared with each score. So Stage 6 creates a new
   blueprint in the project from Stage 5's promoted document (`POST /agents/blueprints`)
   with only `values.threshold` changed: the same fitted detector, nothing refitted,
   in a second. It needs a Developer or Admin key; where creating blueprints is
   refused (403, as on the free trial), a 1-trial optimization pins every value of
   Stage 5's trial with the chosen threshold instead, on the same files, and its trial
   is promoted (~6 min more).
3. **Check** the new blueprint on `val_normal` against Stage 5's output: the same
   scores, and every label `anomaly` exactly when the score is over the threshold.

**Expect** (ours):

```
val_normal: 1,150 windows over 19.2 days; an alarm is 3 windows in a row over the threshold (48 min after the first); at most 1 false alarm(s) a week = 2 in 19.2 days
   threshold window rate  alarms per week
       1.143       9.91%      10     3.65
       1.168       5.04%       7     2.56
       1.189       2.70%       2     0.73   <- chosen
       1.200       2.00%       2     0.73
       1.219       1.04%       2     0.73
       1.245       0.52%       1     0.37

budget -> threshold: 1 false alarm(s) a week over val_normal's 2.7 weeks = 2.7, so at most 2 alarm(s);
  the lowest threshold at which val_normal rings no more than 2 is 1.189 (it rings 2);
  pinned as the blueprint's values.threshold = 1.189
created ad-tep-qs-otr_…-t1p189 (blp_…): ad-tep-qs-otr_…'s detector, threshold 1.189

operating point: threshold 1.189, 3 windows in a row; blueprint ad-tep-qs-otr_…-t1p189 (blp_…)
  in the blueprint: threshold 1.189 (values.threshold): every window scored over it is labelled anomaly, in batch and in serving
  not in the blueprint, not an AD agent setting: 3 windows in a row, counted where the labels are read (Stage 9 and fit/serve.py read it from operating_point_state.json; the app's SUSTAIN is 3)
check on tep_val_normal.csv: 1,150 windows; scores identical to Stage 5's; 31 windows labelled anomaly; 0 labels disagree with score > threshold
```

- **How a budget becomes the threshold.** Stage 5 already ran the agent on
  `val_normal`'s raw data, so every one of its 1,150 windows has an `anomaly_score`;
  the threshold doesn't change those scores, so one run serves every candidate.
  Stage 6 then works offline, on the scores:

  | step | `--false-alarms-per-week 1` | `--false-alarms-per-day 0.5` |
  |---|---|---|
  | 1. the budget over `val_normal`'s 19.2 days, rounded down | 1 × 2.7 weeks = 2.7, so **2** alarms | 0.5 × 19.2 days = 9.6, so **9** alarms |
  | 2. for each candidate threshold, the alarms `val_normal` would ring: runs of 3 windows in a row over it, within each of its 10 runs | 1.168 rings 7; 1.189 rings 2 | 1.143 rings 10; 1.146 rings 8 |
  | 3. the lowest threshold within the count: the most sensitive agent the budget allows | **1.189** | **1.146** |
  | 4. pinned in the agent | `values.threshold` = 1.189 | `values.threshold` = 1.146 |

  The threshold is set in the agent's own score units, on normal data it has never
  seen: a threshold applies to `anomaly_score`, not to any sensor, so the raw data
  alone couldn't give it. Above 1.189 the count hardly falls (2 up to 1.219); below it,
  it climbs fast (7 at 1.168). `--false-alarms-per-day 0.1` allows 1 and picks 1.243.
  Stage 9 checks the budget on the delivery in the unit it was set in.
- **Only the labels change:** the new blueprint runs Stage 5's own fitted detector, so
  its scores are identical to Stage 5's, sensor scores included. The threshold isn't
  used to fit the detector, only to label its scores. (A refit, where creating is
  refused, gives the same scores too: the fit is deterministic.)
- **What ends up in the agent:**

  | flag | becomes | where it lives |
  |---|---|---|
  | `--false-alarms-per-week 1`, `--false-alarms-per-day N` or `--threshold X` | the threshold, 1.189 here | the new blueprint's `values.threshold`, next to every value of Stage 5's trial. The agent labels a window `anomaly` when its `anomaly_score` is over it, in batch and in serving, for anyone who packages that blueprint |
  | `--windows-in-a-row 3` | the alarm rule | **not** in the blueprint, and not an AD agent setting: the agent labels each window on its own. It's kept in `fit/out/operating_point_state.json`, which Stage 9 and `fit/serve.py` read; the app's is `SUSTAIN` in `app-serving/src/lib/stores/tep.svelte.js` (3), so change it there if you choose another |

  To see the threshold in the agent:

  ```sh
  set -a; source .env; set +a
  BP=$(jq -r .blueprint.id fit/out/operating_point_state.json)
  curl -s "${ATAI_API_ENDPOINT%/api}/api/agents/blueprints/$BP" -H "Authorization: Bearer $ATAI_API_KEY" \
    | jq .document.values.threshold                    # 1.189
  ```
- **`val_normal` covers 19 days,** so a budget below one alarm in that time can't be
  told apart from zero: the script says so and picks the threshold that rings none.
  For a tighter budget, set it on more normal running time, and on normal data from
  every operating condition the agent will see.
- **Leave margin: a budget set on 19 days doesn't always hold.** `val_normal`'s 10
  runs score lower than the delivery's normal running: 2.70% of their windows are
  over 1.189, against 5.12% of the delivery's, fault-free runs and the hours before
  a fault alike. Each run has its own disturbance seed, and 10 runs is a small sample
  of normal. At a tight budget the threshold sits in the far tail and the gap barely
  matters: 1 a week rang 0.25 a week on the delivery. At a loose one it sits in the
  bulk of the scores and the gap multiplies: `--false-alarms-per-day 0.5` picks 1.146,
  which rang 1.70 a day. Ask for less than you can afford, or set it on more normal
  running time; Stage 9 says whether it held, and `fit/tune_threshold.py` shows where
  it stops holding.
- **To set another operating point,** move `operating_point_state.json`,
  `test_state.json` and `deliver_state.json` in `fit/out/` aside and rerun Stages 6
  to 9: the agent changes, so its test and its delivery are redone.

About 3 minutes, nearly all of it the check's session (about 9 where Stage 6 refits). **Writes:**
`fit/out/operating_point_state.json` and `eval_out/calibration/ad-output-val_normal-check.csv`.

### Stage 7: test once

```sh
python3 fit/test.py
```

1. **Evaluate** the 3 test slices **once** with the Evals API, on Stage 6's blueprint,
   at its threshold, with predictions.
2. **Check** every prediction's gold label against the sidecar, and the offline
   confusion matrix against the platform's, before reporting.

**Expect** (ours):

```
eval evl_…  blueprint ad-tep-qs-otr_…  (window 48, step 8, threshold 1.189; 300 abstained)
  platform: macro-F1 0.7390  anomaly F1 0.8794  recall 0.7915  precision 0.9894
  false alarms, fault-free run            31 /    345  0.0899
  false alarms, faulty runs, first 8 h    20 /    900  0.0222
  window detection per IDV (mean 0.791):
```

then one line per fault type: IDV 1, 4–7, 11, 12 and 14 at 99–100%, IDV 10 and 16
at 55% and 44%, IDV 3, 9 and 15 at 2–4%. The 300 abstained windows are the ones
across a gap between runs.

- **Macro-F1 is lower than on validation (0.857) because of the class mix,** not
  the detector: the test is 21% normal rows, validation 46%. Anomaly F1 is about
  the same on both (0.876 and 0.879).
- **This is the one-shot test, of the agent you deploy.** The threshold was set
  before it, so nothing changes afterwards: Stages 8 to 11 run this blueprint.
- **31 of the fault-free run's 345 windows are over 1.189** (9.0%, against 2.7% on
  `val_normal`). That is a share of windows, not of alarms; Stage 9 checks the budget
  in alarms, over 27.7 days of normal running.

**On the free trial** it runs 6 evals of half a slice each and pools them
(`--pieces 2`, [above](#on-the-free-trial)): about 3 minutes.

**Writes:** `fit/out/test.json`, `fit/out/test-predictions.ndjson` and
`fit/out/test_state.json` (the ids, so a rerun resumes instead of testing again).

### Stage 8: deliver

```sh
python3 fit/deliver.py
```

1. **Package** the blueprint Stage 6 pinned and Stage 7 tested, as it is
   (`POST /api/agents/packages`, target `platform`): the encoder and the fitted
   detector are resolved once, so every run of it is the same. It runs at the
   optimized step 8, a score every 24 minutes, the same windows Stage 7's eval
   scored, with `output_score` on as Stage 4 pinned it and labels at Stage 6's
   threshold.
2. **Deploy** it as `batch` (`POST /api/agents/deployments`); a batch deployment
   is ready at once.
3. **Run** a session on it (`POST /api/agents/sessions`, the file as a source
   connector) over each of the 4 delivery files, all at once, each uploaded without
   labels (`val_normal`, also in `data/roles/delivery/`, was Stage 5's). Each session
   is a batch job, followed with `/sessions/{id}/events`.
4. **Download** each output from `/sessions/{id}/results`, checking it covers its
   input in full.
5. **With `--sensor-attribution` in Stage 4, check the split:** no `sensor attribution
   skipped` event in the session, every valid window with its 33 sensor scores, and the
   scores adding up to `anomaly_score − 1`. A split the agent can't make doesn't fail
   the session, so a file that fails here is not kept, and a rerun delivers it again.

**Expect:** `package pkg_… on ad-tep-qs-otr_…`, `batch deployment dpl_…`, four `session ses_…` lines, four
`verified: output covers the full input (100.0%)`, then `4 outputs in
eval_out/delivery`. `sampling-rate variance` warnings in a run's log (about 5 windows
per run boundary) are expected: each file joins its runs with a one-day gap, and the
platform marks any window across a gap invalid on purpose. Don't raise
`sample_rate_interval_tolerance` to silence them: the platform would then score windows
that span two separate runs. **Writes:** `eval_out/delivery/ad-output-*.csv` (with
`--sensor-attribution` in Stage 4, a `sensor_score_<tag>` column per tag after
`anomaly_score`) and `fit/out/deliver_state.json`.

**On the free trial** it runs 3 files at a time (`--parallel 3`,
[above](#on-the-free-trial)).

### Stage 9: score the delivery, and check the budget

```sh
python3 fit/score_delivery.py
```

- **Pairing:** each window is paired with the held-back label of its last row;
  windows the platform marked invalid (100 per file at step 8, the windows that
  span two runs) are left out.
- **At the agent's own operating point:** its threshold (1.189) and Stage 6's
  windows in a row (3), the rule applied to its labels here. `--windows-in-a-row`
  tries another count.
- **Reported, per fault type:** detection rate (share of post-onset windows over
  the threshold), runs detected (3 consecutive windows over it, 48 minutes apart
  end to end at step 8, so one spike does not count), delay to the first of those
  windows, and AUROC; overall, the false-alarm rate on normal windows and how many
  sustained false alarms would have rung during normal running.
- **The budget check:** those false alarms a week (or a day), against Stage 6's budget, in
  the unit it was set in.

**Expect** (ours):

```
=== AD agent — its own threshold 1.189, 3 windows in a row ===
  idv_01 step  A/C feed ratio             100.0       4/4     0.00  1.000
  …
  false-alarm rate on normal windows: 5.12%  (85 / 1,660)   sustained false alarms: 1 in 27.7 days of normal running
  mean detection rate: 79.8%  (excl. 3/9/15: 93.3%)   sims detected: 71/80   macro AUROC: 0.903

budget: 1 false alarm(s) in 27.7 days of normal running = 0.25 a week, against 1 a week set on val_normal: held
```

- **The budget held:** 1 false alarm in 27.7 days of normal running, set from
  `val_normal` alone. The window rate, 5.12%, is twice `val_normal`'s 2.70%, but
  three windows in a row rarely happen: that is why the budget counts alarms.
- **Every detectable fault type is caught in all 4 of its runs**, 17 of 17. IDV 3,
  9 and 15 are the misses (3–4% of windows, near-chance AUROC); a "detection" there
  is a false alarm that happens to fall after onset.
- **Step faults are caught at the first window after onset** (IDV 1, 4, 5, 6, 7
  and 14 at 0.00 h; delays are counted in 24-minute steps). The slow ones take
  hours (IDV 13's drift 2.2 h, IDV 16 4.0 h, IDV 10 5.8 h).
- **The delivery reads like the test:** 79.8% mean window detection, against
  79.1% on the test.
- **Against Stage 4's 1.215:** 78.7% detection, the same 71 of 80 runs, and no false
  alarm. 1.189 adds 1.1 points of window detection, for one alarm in four weeks: the
  budget allowed it.
- **Against a step-1 delivery** (one score every 3 minutes, which the bundle version
  of this quickstart made with a per-run override): the same label in every shared window and the same
  detection rate and AUROC within 0.5 points; slow faults' delays read up to a
  few hours longer, because each is timed in 24-minute steps.

**Writes:** `eval_out/delivery/evaluation.json`.

#### What other budgets would have done (optional)

```sh
python3 fit/tune_threshold.py                              # 0.5, 1, 2 and 5 a week; 1, 2, 3 and 5 in a row
python3 fit/tune_threshold.py --false-alarms-per-day 0.25 0.5
```

For each budget and number of windows in a row, it picks the threshold exactly as
Stage 6 would, from `val_normal` alone, then scores the delivery at it as Stage 9
does: the false alarms that would have rung, whether the budget **held**, the runs
detected, and the time to the alarm. It reads the delivery's labels, so it shows the
trade-off after the fact; Stage 6 chooses before the test.

**Expect** (ours; an excerpt):

```
        budget in a row threshold window FAR  false alarms per week  held  runs detected  time to alarm h
    0.5 a week        3     1.243      0.48%             0     0.00   yes       69/80           1.2 / 7.3
      1 a week        1     1.251      0.24%             4     1.01    NO       71/80           0.4 / 4.8
      1 a week        3     1.189      5.12%             1     0.25   yes       71/80           1.2 / 5.2   <- Stage 6
      1 a week        5     1.132     20.30%            23     5.82    NO       72/80           2.0 / 5.9
      2 a week        3     1.175      7.95%             2     0.51   yes       71/80           1.2 / 5.2
      5 a week        3     1.130     20.42%            50    12.65    NO       74/80           1.2 / 6.9
```

- **Up to 2 a week, at 3 in a row, the budget held;** above that it didn't, for the
  reason under Stage 6: `val_normal` scores lower than the delivery's normal running.
- **The windows in a row matter as much as the threshold.** At 1 in a row, a single
  noisy window rings, and 1 a week rang 4 times in four weeks. At 5 in a row,
  `val_normal` almost never alarms, so its budget is met only once the threshold is
  down where a fifth of the delivery's normal windows cross it, and the delivery rang
  23 times.
  3 in a row is where a budget set on 19 days carried over.
- **A lower threshold buys speed here, not detections.** All 17 detectable fault types
  are caught in every run in every row above (68 runs); the rows differ only in
  IDV 3, 9 and 15, whose AUROC is 0.48–0.50, where a "detection" is a false alarm
  that fell after onset. Check the AUROC column before lowering the threshold to chase
  one. What a lower threshold buys is time: the slowest faults alarm sooner.
- **Time to alarm runs to the window that rings it**, as Stage 10 times it. Stage 9's
  delay column times the first window of the run, (windows in a row − 1) × 24 minutes
  earlier.

To try a point without a new agent, apply it to the score: every output row carries
`anomaly_score`, so `python3 fit/evaluate_detection.py --platform-output
eval_out/delivery/ad-output-full_chunk_*.csv --threshold 1.200 --windows-in-a-row 2` scores the
delivery at another threshold and sustain. To make it the agent's, rerun Stage 6. The
sustain is never part of the agent: count windows in a row where you read its labels,
as Stage 9, Stage 10 and the app do (the app's is `SUSTAIN` in
`app-serving/src/lib/stores/tep.svelte.js`).

### Stage 9b: which sensors drove each fault

```sh
python3 fit/attribution.py            # a root sensor counts when among the agent's top 3
python3 fit/attribution.py --top 5
```

Offline, from Stage 8's outputs of an agent fitted with `--sensor-attribution`.

1. **Check every output:** each valid window has its 33 sensor scores, and they add up to
   `anomaly_score − 1`. It stops on the first that doesn't.
2. **Rank the sensors per faulty run:** over the windows of the run the agent flagged (over
   Stage 6's threshold, after onset), each sensor's scores are added up, as shares.
3. **Against what each fault acts on.** Eight faults have a known cause among the 33 tags,
   by the Downs & Vogel variable list:

   | fault | what changes | root sensors |
   |---|---|---|
   | IDV 1 | A/C feed ratio | `xmeas_1` (A feed), `xmeas_4` (A and C feed), `xmv_3`, `xmv_4` (their valves) |
   | IDV 4, 11, 14 | reactor cooling water | `xmeas_9` (reactor temperature), `xmeas_21` (its cooling water outlet), `xmv_10` (its valve) |
   | IDV 5, 12 | condenser cooling water | `xmeas_11` (separator temperature), `xmeas_22` (its cooling water outlet), `xmv_11` (its valve) |
   | IDV 6 | A feed loss | `xmeas_1`, `xmv_3` |
   | IDV 7 | C header pressure | `xmeas_4`, `xmv_4` |

   For each, how many flagged runs have a root sensor in the agent's top 3. The other
   faults (random variation, sticking valves, unknown causes) are listed with the sensor
   the agent most often puts first, unchecked.

**Expect** (our run with `--sensor-attribution`, 2026-12-14, on a deployment whose `ad`
has it; threshold 1.176; an excerpt):

```
ad-output-full_chunk_001.csv: 2,415 valid windows; sensor scores add up to anomaly_score - 1 within 4e-06
…
  IDV    type                             runs  most often first        root sensor in top 3
  idv_01 step  A/C feed ratio                4  xmv_3 (4)                             4 of 4
  idv_04 step  reactor coolant temp          4  xmv_10 (4)                            4 of 4
  idv_05 step  condenser coolant temp        4  xmv_11 (4)                            4 of 4
  idv_06 step  A feed loss                   4  xmv_10 (4)                            0 of 4
  idv_07 step  C header pressure             4  xmv_4 (4)                             4 of 4
  idv_10 rand  C feed temp                   4  xmeas_18 (4)
  idv_11 rand  reactor coolant temp          4  xmv_10 (4)                            4 of 4
  idv_12 rand  condenser coolant temp        4  xmeas_22 (3), xmv_10 (1)                3 of 4
  idv_14 stick reactor coolant valve         4  xmv_10 (4)                            4 of 4
  …
faults with a known root: a root sensor in the agent's top 3 in 27 of 32 flagged runs
```

- **Where the cause is a feed or a cooling loop, the agent names it.** IDV 1 splits its
  score between the A feed valve and flow (`xmv_3` 41%, `xmeas_1` 41%); the reactor
  cooling faults (IDV 4, 11, 14) put the reactor cooling valve `xmv_10` first in every
  run, IDV 4 almost all of its score.
- **The sensor that moved most can be the controllers' answer, not the cause.** IDV 6
  (A feed loss) puts `xmv_10` first, 55–70% of the score, then the condenser cooling
  valve: the plant's control loops react hardest in the reactor's cooling. The A feed
  valve `xmv_3` comes 4th to 6th, the A feed flow `xmeas_1` about 17th. Read the split
  as where the plant moved away from normal running, then trace it back.
- **The faults without a known cause still point one way.** Each detected one puts the
  same sensor first in all 4 runs (IDV 2 `xmeas_10`, IDV 10 `xmeas_18`, IDV 13
  `xmeas_16`, IDV 16 `xmeas_19`, IDV 17 `xmeas_21`, IDV 19 `xmeas_5`, IDV 20 `xmv_5`);
  the undetectable IDV 3, 9 and 15 don't.

The same run's Stage 9: 80.2% mean detection (93.5% without IDV 3, 9 and 15), macro
AUROC 0.905, 71 of 80 runs, and 3 false alarms in 27.7 days (0.76 a week): the budget
held. Attribution costs no detection: without it, 79.8%, 0.903, 71 of 80.

**Writes:** `eval_out/delivery/attribution.json`.

### Stage 10: serve it, one window per query

```sh
python3 fit/serve.py                          # delivery file 1's fault-free run and IDV 5
python3 fit/serve.py --faults idv_01 idv_19   # other runs of the file; --file full_chunk_002 for another file
python3 fit/serve.py --windows-per-query 16   # up to 16 consecutive windows per query
```

Stage 8 delivers in batch: upload a file, run an agent over it, download the output
when the run is done. **Agent serving** keeps an agent loaded and answers a window
of samples in one round trip, with no upload, queue or polling: what a plant
historian would call every 24 minutes (8 samples) with the latest 48 samples.
Free-trial accounts serve on CPU only, so expect slower answers there than the
times below.

1. **A package of Stage 6's blueprint, as it is** (`POST /api/agents/packages`):
   the same detector, encoder and values. A package carries no values: the agent
   is exactly what Stage 6 promoted. For serving, the platform supplies the
   serving connectors itself: an `atai-records` endpoint that answers one named
   record per window.
2. **A serving deployment and a session on it**: `POST /api/agents/deployments`
   with `kind: "serving"` places the agent on a worker and loads it (ready within
   seconds); `POST /api/agents/sessions` opens a session on it, which answers over
   `POST /api/agents/sessions/{id}/query` once it is `running`. The deployment
   holds the agent; a session is a client's handle on it, and several can share
   one deployment.
3. **Each run replayed at the optimized step,** a query every 8 samples, so the
   served windows are exactly Stage 8's. Every query carries the latest 48
   samples of the 33 tags, one list per tag, and gets one record back:
   `{"anomaly_score": …, "predicted_label": "normal", "invalid": "false",
   "start_timestamp": 0, "finish_timestamp": 47}`. A served agent keeps nothing
   between queries, so a query holds the whole window, and the timestamps are
   sample positions within it.
4. **Every answer against Stage 8:** the label, the score (to within 10⁻⁴
   relative), each run's first sustained alarm (3 consecutive anomaly
   windows), and with `--sensor-attribution` every sensor score (to within 10⁻⁴). Our
   run with it: `all 33 sensor scores within 1e-4 in 230/230`, median 242 ms a query.
5. **Cleanup:** the session is cancelled, the deployment stopped, and the session,
   deployment and package deleted, however the replay ends (Ctrl-C, SIGTERM and SIGHUP included; a second signal waits for it).
   Each is tried even if one before it fails; anything left stays in
   `fit/out/serve_state.json` for `fit/cleanup.py`.

**Expect** (ours, 2026-12-02), delivery file 1's fault-free run (sim 96) and its
IDV 5 run (sim 26), 115 windows each:

```
Stage 10: 230 windows of 2 run(s) served in 230 queries, 60 s
  against Stage 8 (batch): predicted_label identical in 230/230, anomaly_score within 1e-4 in 230/230 (max relative difference 1.8e-07); invalid 0
  latency per query: median 234 ms, p95 251 ms, max 648 ms
  idv_00 sim 96: first sustained alarm, served none; batch none
  idv_05 sim 26: first sustained alarm, served 1.20 h after onset; batch 1.20 h after onset
```

- **The served agent gives the delivery's answers:** every label and score, and
  both runs' first alarms. A median answer comes back in under a second, for a window
  due every 24 minutes.
- **The alarm time is when the third window over the threshold ends:** 1.20 h
  after onset here. Stage 9 times the first of the three, so it reports IDV 5 at
  0.00 h; the two are 48 minutes apart at step 8.
- **A score can now and then differ by a step.** Serving and batch embeddings
  differ by about 2×10⁻⁴, and with k = 5 that is occasionally enough to change
  which reference window is the 5th nearest. This run had none. The labels and
  the alarm times are what should match.
- **One window per query is the way to serve it.** `--windows-per-query 16` sends
  16 consecutive windows (168 samples) and gets 16 answers, but each query took
  about 11 s, and in a live plant it would mean waiting 6 hours of samples before
  asking.

**Writes:** `eval_out/serving/serve_<file>_<runs>_wpq<N>.{csv,json}` (a row per
window; a summary).

### Stage 11 (optional): watch it live, served from the platform

```sh
python3 fit/app_blueprint.py          # after each Stage 6: its blueprint with embeddings on (seconds)
python3 fit/library_embeddings.py     # optional: the embedding view, already committed (~10–15 min)
cd app-serving && npm install
npm run dev                           # broker + serving bridge + replayer + web
open http://localhost:5180
```

[`app-serving/`](app-serving/README.md) replays Stage 8's delivery runs, one at a
time, as if the plant were running now, and sends every window to a **serving
session** on a serving deployment of Stage 6's configuration: an agent that stays loaded on the platform and
answers a window in one round trip, under a second, every 8 samples, the step
Stage 4 chose. A flowsheet, the 33 tags, the anomaly score and an embedding space
show the answers as they come. The app holds a serving deployment while it runs and
gives it back on `npm run stop`.

- **A small Node bridge** keeps the latest 48 samples, sends each window as one
  query, and publishes the answer to the browser. It holds the API key, which never
  reaches the browser.
- **The embedding space** needs the windows the detector was fitted on, but the
  promoted detector can't be downloaded and the APIs return no embeddings. So
  `fit/library_embeddings.py` recomputes them through the app's blueprint: a
  package, one batch deployment, a session per library run (40), 2,280 windows,
  then PCA 1–2. The result,
  `app-serving/static/detector-view.{json,bin}`, is committed and depends only on
  the configuration, so it needs rerunning only if Stage 4 picks a different window
  or step.
- **The app's own blueprint, and why it is a second one.** The app and the library
  view need each window's embeddings, which an agent returns only when its
  blueprint has `output_embeddings: true`. Stages 4–10 keep it off (on, every
  delivery file would grow to hundreds of MB: one delivery file's output was 327
  MB). A bundle could switch it on for one run; a package has no values, so an
  output is on or off in the blueprint itself, from the moment it is promoted.
  Copying Stage 6's blueprint with `output_embeddings: true` as an override is
  refused (a blueprint with a fitted detector takes no value override), so
  `fit/app_blueprint.py` creates a blueprint from its promoted document with
  `output_embeddings: true`, as Stage 6 does with the threshold: Stage 6's own fitted
  detector and threshold, nothing refitted, in seconds. (Where creating blueprints is
  refused, as on the free trial, it refits in a 1-trial optimization instead, ~5
  min.) See
  [app-serving/README.md](app-serving/README.md#the-apps-blueprint-the-winning-configuration-with-embeddings-on).
- **It belongs to one Stage 6 blueprint.** `fit/app_blueprint.py` records which
  promoted blueprint it copied (`source` in `fit/out/app_blueprint_state.json`),
  and `fit/library_embeddings.py` and the bridge use it only while that is still
  the blueprint in `fit/out/test_state.json`, so the view and the live answers
  never come from a different configuration than the delivery's. After a new Stage
  5, run `fit/app_blueprint.py` again: `fit/library_embeddings.py` stops with
  `no app-serving blueprint for this promoted blueprint` until you do, and the
  bridge serves Stage 6's blueprint without embeddings.
- **Which sensors:** with `--sensor-attribution` in Stage 4, the **Sensors** view shows
  the agent's own split of the score by tag, for the open episode and the latest
  window, and the Detections log names each episode's top two
  ([app-serving/README.md](app-serving/README.md#which-sensors-the-agents-own-split)).
- **Pace:** a window every 8 samples, the optimized step that every stage uses,
  so the app's alarms are Stage 8's, window for window; a run takes about 2
  minutes.

The reference library comes out at 2,280 windows scored 0.949–1.108, all under the
1.189 threshold, as the detector's own normal data should be. Stopping the app
(`npm run stop`, or Ctrl-C once) cancels the bridge's session, stops its deployment,
and deletes them and the package.
Without `fit/app_blueprint.py`'s blueprint, the bridge serves Stage 6's, which has
no embeddings, and the page's live embedding trail stays empty.

### Try the lifecycle by hand

Stages 8 and 10 do this in Python; here it is with `curl`, one object at a time,
from Stage 6's promoted blueprint. Run it from the repo root after Stage 7, with
`jq` installed.

```sh
set -a; source .env; set +a                                  # the key and endpoint into the shell
A="${ATAI_API_ENDPOINT%/api}/api/agents"; H="Authorization: Bearer $ATAI_API_KEY"; J="Content-Type: application/json"
BP=$(jq -r .blueprint.id fit/out/test_state.json)            # Stage 6's promoted blueprint (blp_…)
```

1. **Package it.** The package lands in the blueprint's project, and
   `resolved_models` shows the encoder (`mdl_…`) and the fitted detector (`aar_…`)
   pinned for every run.

   ```sh
   PKG=$(curl -s -X POST "$A/packages" -H "$H" -H "$J" \
     -d "{\"blueprint_ids\":[\"$BP\"],\"target\":{\"kind\":\"platform\"},\"name\":\"by hand\"}" | jq -r .id)
   curl -s "$A/packages/$PKG" -H "$H" | jq '{status, project_id, blueprints}'    # until "ready"
   ```

2. **Batch: a deployment, and a session over one file.** The session runs as a
   job; follow it, then download its output.

   ```sh
   DB=$(curl -s -X POST "$A/deployments" -H "$H" -H "$J" -d "{\"package_id\":\"$PKG\",\"kind\":\"batch\"}" | jq -r .id)
   FID=$(curl -s -X POST "${ATAI_API_ENDPOINT%/api}/api/files" -H "$H" -F "file=@data/roles/delivery/tep_val_normal.csv" | jq -r .file_id)
   SB=$(curl -s -X POST "$A/sessions" -H "$H" -H "$J" \
     -d "{\"deployment_id\":\"$DB\",\"connectors\":{\"source\":[{\"type\":\"file\",\"id\":\"$FID\",\"format\":\"csv\"}]}}" | jq -r .id)
   curl -s "$A/sessions/$SB" -H "$H" | jq '{status, error}'                     # until "completed", about a minute
   curl -s "$A/sessions/$SB/events" -H "$H" | jq -r '.data[].message'
   REF=$(curl -s "$A/sessions/$SB/results" -H "$H" | jq -r '.data[0].data.ref')
   curl -s "${ATAI_API_ENDPOINT%/api}$REF" -H "$H" | head -5                   # the ref already starts with /api
   ```

3. **Serving: a deployment, and a session you query.** The deployment loads the
   agent on a worker; the session is your handle on it. A query carries one
   whole window, 48 samples of the 33 tags, one list per tag.

   ```sh
   DS=$(curl -s -X POST "$A/deployments" -H "$H" -H "$J" -d "{\"package_id\":\"$PKG\",\"kind\":\"serving\"}" | jq -r .id)
   curl -s "$A/deployments/$DS" -H "$H" | jq .status                          # until "ready", seconds
   SS=$(curl -s -X POST "$A/sessions" -H "$H" -H "$J" -d "{\"deployment_id\":\"$DS\"}" | jq -r .id)
   curl -s "$A/sessions/$SS" -H "$H" | jq .status                             # until "running"
   Q=$(mktemp)
   python3 -c "
   import csv, json
   rows = list(csv.DictReader(open('data/roles/delivery/tep_val_normal.csv')))[:48]
   tags = json.load(open('data/roles/manifest.json'))['channels']
   print(json.dumps({'model': 'tep-ad', 'query': '', 'events': [{'type': 'data.numeric_array',
         'event_data': {'contents': [[float(r[t]) for r in rows] for t in tags]}}]}))" > "$Q"
   curl -s -X POST "$A/sessions/$SS/query" -H "$H" -H "$J" -d @"$Q" | jq '{status, query_response_time_ms, response}'
   ```

   A second session on the same `$DS` shares the same loaded agent. Cancelling a
   session leaves the deployment `ready`, holding its worker, until it is stopped.

4. **Clean up:** sessions, then deployments, then the package; each holds the next.

   ```sh
   curl -s -X POST "$A/sessions/$SS/cancel" -H "$H" -H "$J" -d '{}' > /dev/null
   for s in $SS $SB; do curl -s -X DELETE "$A/sessions/$s" -H "$H"; done
   for d in $DS $DB; do
     curl -s -X POST "$A/deployments/$d/stop" -H "$H" -H "$J" -d '{}' > /dev/null
     curl -s -X DELETE "$A/deployments/$d" -H "$H"
   done
   curl -s -X DELETE "$A/packages/$PKG" -H "$H"
   ```

### Clean up the platform

```sh
python3 fit/cleanup.py           # list what would be deleted, and what stays
python3 fit/cleanup.py --yes     # delete it
```

[`fit/cleanup.py`](fit/cleanup.py) deletes the sessions, deployments and packages this
quickstart left on the platform, starting from the packages the stages recorded in
`fit/out/`: Stage 5's and Stage 6's runs on `val_normal`; Stage 8's delivery; Stage 10's if `fit/serve.py` was killed before its own
cleanup; and Stage 11's serving bridge leftovers and `fit/library_embeddings.py`'s.
For each package it lists the deployments and their sessions, so ones a stage never
recorded are found too. The project, its copy of `ad`, the promoted blueprints, the
optimizations and the eval stay. Don't run it while `fit/serve.py` or `app-serving/`
is running. To check that no serving deployment of yours is still holding a worker:

```sh
set -a; source .env; set +a
curl -s "${ATAI_API_ENDPOINT%/api}/api/agents/deployments?status=ready&limit=100" -H "Authorization: Bearer $ATAI_API_KEY" \
  | jq -c '.data[] | select(.kind=="serving") | {id, package_id, project_id, created_at}'
```

## Results, and they reproduce

The numbers above are our run on production through Agent Lifecycle 2.0
(project, packages, deployments, sessions) at step 8, on 2026-12-02, with a
member (developer) key: no step makes an admin-only call (choosing a promoted
blueprint's key, say). Stage 6 refitted then; it now creates the blueprint. `fit/out/` and
`eval_out/` hold that run's ids and outputs. The library view in
`app-serving/static/` was recomputed for this configuration and threshold (1.189) on
the free trial the same day; production gave the same 2,280 scores (0.949–1.108,
none over 1.189). [MIGRATION.md](MIGRATION.md) covers the move from bundles and
instances.

Earlier runs (2026-11-12 and before, when the agent kept Stage 4's 1.215), with an
org-admin key and with a member key, each in its own project, gave the same Stage 4
numbers and the same delivery scores, byte for byte: the threshold changes only the
labels.

| stage | measure | result |
|---|---|---|
| 1–3 | delivery rows; runs in a role; role checks | 80,640; 218; 180,835 passed |
| 4 | validation macro-F1, k 5 / k 10 | 0.8547 / 0.8540 |
| 5 | `val_normal` windows over Stage 4's 1.215 | 1.48% |
| 6 | threshold for at most 1 false alarm a week (3 windows in a row); refit's scores | 1.189; identical |
| 7 | test macro-F1 | 0.7390 |
| 8 | delivery outputs | 4 files, full coverage, step 8 |
| 9 | detection / AUROC; runs detected | 79.8% / 0.903; 71 of 80 (all 68 detectable) |
| 9 | false alarms (3 in a row) in 27.7 days of normal running | 1 (0.25 a week): the budget held |
| 10 | served against batch, 230 windows | every label and score; median 234 ms a query |

Some runs differ in a few scores' last digits, enough to flip IDV 9's one borderline
"detection" (a false alarm after onset). On bundles with a step-1 delivery, the same
prep scores 78.0% / 1.41% / 0.901 at Stage 4's threshold.

So the prep, the platform and the scoring are deterministic here, up to those
near-tie score differences. If your run gives different numbers, something
differs in your data or setup, and the expected outputs above show at which stage.

## Repo layout

| path | what it is |
|---|---|
| `setup.sh`, `requirements.txt`, `.env.example` | setup: the data, a Python 3.10+ environment, the key and endpoint check |
| `prep/download.py`, `requirements-download.txt` | Stage 0: the Dataverse download, MD5-checked, and RData → CSV |
| `prep/run_preflight.py`, `prep/preflight_tep.py`, `prep/preflight_static.py` | Stages 1a and 1c |
| `prep/prepare_tep.py`, `prep/prepare_full_eval.py` | Stage 1b: library, validation and test files; the delivery files |
| `prep/build_roles.py`, `prep/preflight_roles.py` | Stages 2 and 3 |
| `ad_api.py`, `fit/atai.py` | stdlib platform helpers: the project, packages, deployments and sessions, uploads, polling, resume state |
| `fit/optimize.py` | Stage 4 |
| `fit/calibrate.py` | Stage 5: promote, and score `val_normal` |
| `fit/operating_point.py` | Stage 6: the threshold for a false-alarm budget, pinned in the agent |
| `fit/test.py` | Stage 7 |
| `fit/deliver.py` | Stage 8 |
| `fit/score_delivery.py`, `fit/evaluate_detection.py`, `fit/tep_common.py` | Stage 9 |
| `fit/tune_threshold.py` | Stage 9, optional: what other budgets would have done, and whether each held |
| `fit/attribution.py` | Stage 9b: which sensors the agent puts first per fault, against each fault's root sensors |
| `fit/serve.py` | Stage 10: the tested blueprint served, delivery runs replayed one window per query, every answer checked against Stage 8 |
| `fit/app_blueprint.py`, `fit/library_embeddings.py`, `app-serving/` | Stage 11: the app's blueprint (embeddings on); the reference library's embeddings; the live app, served from the platform ([README](app-serving/README.md)) |
| `fit/cleanup.py` | delete the sessions, deployments and packages Stages 5 to 11 left on the platform (`--yes`) |
| `MIGRATION.md` | moving from bundles and instances to projects, packages, deployments and sessions |
| `eval_out/calibration/` | Stages 5 and 6: the agent's outputs on `val_normal`, before and after the threshold was pinned |
| `eval_out/serving/` | Stage 10's replay: a row per window, served against batch, and a summary |
| `data/prepared/` | Stage 1's output: library, validation, test and delivery files with their label sidecars (Git LFS) |
| `data/roles/` | Stage 2's output: the role files and label sidecars Stages 3–9 read (Git LFS) |
| `fit/out/`, `eval_out/delivery/` | this repo's run: state, results and the delivered outputs |

## Licence

The code is under the [Apache License 2.0](LICENSE). The data is the Rieth et al.
release, dedicated to the public domain: see [Data attribution](#data-attribution).

## Data attribution

All process data used here comes from **Additional Tennessee Eastman Process
Simulation Data for Anomaly Detection Evaluation**:

- **Authors:** Cory A. Rieth, Ben D. Amsel, Randy Tran, Maia B. Cook.
- **Dataset:** Harvard Dataverse, 2017,
  [doi:10.7910/DVN/6C3JR1](https://doi.org/10.7910/DVN/6C3JR1).
- **Original process:** Downs, J. J., & Vogel, E. F. (1993). *A plant-wide
  industrial process control problem.* Computers & Chemical Engineering, 17(3),
  245–255.
- **Terms:** a public-domain dedication; the dataset's user agreement allows
  copying, modifying and distributing the work without permission.
- **No endorsement:** neither the authors nor Pacific Science & Engineering
  Group, Inc. are involved in this example or endorse it.

**What was changed** (the files in `data/prepared/` and `data/roles/`): a subset of runs was selected; 33 of the 52 variables were
kept; every channel was z-scored with the library runs' statistics; timestamps
were added (180 s per sample, a day's gap between runs); runs were joined into
the files described above, with labels derived from the documented fault onset.
