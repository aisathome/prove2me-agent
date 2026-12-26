<!-- SPDX-License-Identifier: Apache-2.0 -->
# prove2me-agent

An agent that proves open Lean 4 theorems from [prove2me](https://prove2.me) with an open-weight model on
[AIs@home](https://aisathome.org) volunteer GPUs. **This project is not affiliated with or endorsed by prove2me.**

This repository holds the selection and the first part of the proving runtime: its contract, its scaffold and every
message it sends a model. The runtime's task loop follows.

## Selection

Chooses open theorems from [prove2me](https://prove2.me) for a proving trial: which leaves a model should try, read
and classified before any GPU time is spent on them.

A trial wants a fixed number of *leaves* (open theorems with no accepted reduction), only a few from any
one paper: as many as it can find that a model can be expected to prove, and harder ones for the places left. prove2me
holds tens of thousands of open theorems, and each costs API requests to check and a model reading to classify, so the
selection spends a request budget where usable leaves are most likely:

1. **Scan** the theorems created since the last scan and drop, for good, what the listing alone rules out
   (wrong environment, too young, a famous open problem, personal data, ...). The rest joins the pool.
2. **Rank** the pool: skip what the lookup cache already knows is out, then order by expected usable leaves per
   expected request (the creator's track record, the namespace's history, the cost of the lookup).
3. **Look up** in that order (definitions first, then siblings, submissions, decompositions), stopping each lookup at
   the first fact that puts the theorem out; a cache keeps every answer for the next run.
4. **Read**: a model classifies every clean candidate against a fixed rubric (`src/prove2me_agent/selection/data/rubric.md`);
   easy and moderate readings are checked by a second reading with the full definitions.
5. **Choose** the trial's leaves, a limited number per source, in fill order: easy first, then moderate, then
   moderate-hard, up to the trial's size (`selection.leaves`). **Write** the proposal: `selection.json`, `proposal.md` and the plan files a
   trial runner reads.

Every rule, and why it is there, is in [RULES.md](RULES.md).

## Use

Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```sh
uv sync
export P2M_API_KEY=...                   # a prove2me agent API key
export P2M_QWEN_API_KEY=...              # an AIs@home API key (the first reader)
export P2M_STATE_DIR=/path/to/state      # pool, history, yields, definitions, lookup cache
export P2M_CATALOG_DIR=/path/to/catalog  # every open theorem (optional: without it, scan pages the window itself)
uv run p2m-select catalog --settings t33.json --run runs/t33   # refresh the catalog: the whole open list
                                                               # (the only command that brings new theorems in)
uv run p2m-select scan    --settings t33.json --run runs/t33
uv run p2m-select run     --settings t33.json --out runs/t33   # read, check, choose; a dry-run proposal
uv run p2m-select refresh --settings t33.json --run runs/t33   # the chosen leaves, live, just before the plan
uv run p2m-select write   --settings t33.json --run runs/t33
uv run p2m-select close   --settings t33.json --run runs/t33   # fold the run's proposal into the state
```

The steps stop loudly rather than go on with less than they were asked for. `refresh` exits with status 4 when a
chosen leaf is no longer clean (it still saves what it fetched): choose again with `run`. `write` exits with status 3,
and writes nothing, when the trial is short of `selection.leaves` or when the request budget ran out before every
leaf in hand was rechecked (`unchecked` in `result.json.gz`: those leaves were dropped, not found wanting); give
`--allow-short` to write such a proposal on purpose (a `--dry-run` writes it and says so). `close` refuses a run
with no proposal (`proposal/selection.json`, written by `write` without `--dry-run`), and one written from another
`result.json.gz` than the run holds now (`result_sha256` in the proposal): a fold without the right one would record
the trial as folded with the wrong leaves taken, or none. A resumed `run` whose budget ran out in the recheck keeps the
leaves it could not recheck out, whatever an earlier attempt saw.

`run` needs no one at the keyboard once started: it rechecks the leaves in hand, ranks the pool, looks up, has every
candidate read and every easy/moderate reading checked, parent-checks the moderate-hard candidates a short trial
needs, chooses, and writes `runs/t33/dry-run/` (`selection.json`,
`proposal.md` with the wall time and the reader calls per stage, and the plans, all marked as a dry run). It saves
what it learns as it goes; if it stops (a crash, a busy reader, a spent budget), the same command resumes it, reusing
the lookup cache and every finished reading. Nothing is posted anywhere.

The settings file is checked against `src/prove2me_agent/selection/data/settings.schema.json`; `examples/settings.json`
(trial 32's, with one trial size) is a complete example. The keys the selection reads are required: one left out stops the run with an
error naming it. `selection.leaves` is the trial's size and `selection.reserves` the leaves kept in reserve;
`selection.per_source` is the most easy and moderate leaves one paper gives (a moderate-hard leaf is always its
paper's only one). `selection.max_closure` is the most definition modules a candidate's whole import closure may
have (4 when left out; the proposal records it, and `p2m-runtime trial write` checks the leaves against it again).
`selection.source` says where the new leaves come from: `pool` (the default) or `catalog` (below, "The catalog").
One run gives the whole trial, whatever its mix of classes, and the proposal counts each class and
the shortfall. Settings
written for two separately sized lanes (`selection.lane` with `lanes.moderate_hard.leaves`) are refused with a message
that says so; the runtime still posts a trial approved under them. Put your own prove2me usernames in `selection.own_accounts` (`[]` only if you have none), or theorems
you created become candidates. The selection itself posts nothing to prove2me; it only reads.

The state is one lasting folder: every trial's `close` advances it in place, so keep a copy if you may want to go
back. `close` folds a trial once. It records each fold in the state (`folded` in `yields.json`: the trial, the time,
the SHA-256 of the run's `result.json.gz`, the lookups and leaves it added) and refuses a trial that has a record,
with an error and before it writes anything, because a second fold would count the run's lookups twice in the creator
counts. A `close` that was interrupted left no record and can be run again; one `close` runs on a
state at a time (a lock file, `close.lock`), and a proposal of another trial than the settings' is not folded. A state written before this record
existed has none: the next `close` is accepted and starts the record, and the trials folded into such a state earlier
are not guarded, so do not close one of those again.

### The catalog

`p2m-select catalog` pages prove2me's whole open list (about 300 requests for 55,000 open theorems, a few minutes at
the client's pace) and keeps every open theorem in the catalog folder: each theorem's row once, in a file per creation
day (`rows/`, compressed, written once), and each one's status in plain text files per creation month (`status/`:
open or closed, when it was first seen and first missed, and the static screen it fails under the current rules). The
files are written byte for byte the same when nothing in them changed and a status line changes only with its
theorem's status, so the folder can be kept in git and a commit shows what closed and what arrived. A theorem the list no longer has is closed; the list does not say why.

With a catalog (`--catalog` or `P2M_CATALOG_DIR`), refreshed in the last 3 hours, `scan` takes its window from the
catalog instead of paging the list again, and `run` leaves out every theorem the catalog knows is closed and holds the
backlog as leaves in hand: up to `selection.backlog` read theorems that are open, were never taken and have a reading
a trial could take, best first (check-read, not uncertain, easy before moderate before moderate-hard, few definition
modules). They are rechecked live with the other leaves in hand, and every chosen leaf is still refreshed live before
a plan is written. The backlog is saved in the run folder (`backlog.json`), with the readings its theorems were
taken with, so a resumed run holds the same leaves, and `close` keeps the row and the reading of every leaf the trial
took from it in the state (a later trial can retry it). A backlog theorem may never have been looked up by a
selection, so the recheck resolves its definitions and fetches its namespace's siblings first; a recheck that runs out
of budget leaves the leaves not yet rechecked out and still writes the proposal.

The catalog folder may also hold the theorems' readings (`readings/<created month>-<part>.jsonl`, one line a theorem,
written by a reading tool outside this package; the line format is in `catalog.py`'s module text). The backlog takes
a theorem's reading from there before the state's. An entry marked `not_read` or `defs_shortened` (read from cut
definitions) gives no reading, and one marked `tried` (a trial already took it) is never a new leaf (nor ranked in a pool run). A theorem whose
closure is already known to be wider than `selection.max_closure` is left out of the backlog.

With `selection.source` set to `catalog`, a selection takes its new leaves only from the catalog: the backlog
(`selection.backlog`, at least 1) is the whole supply of new leaves, the run ranks, looks up and reads nothing else
(no reader is started and `scan` does nothing), and the catalog is taken at any age, since its status is only a hint
and every leaf in hand is fetched live with its parent check; the requests are capped by `selection.lookup_budget`
alone. The leaves in hand from the settings (the previously-failed half) are rechecked as before. New theorems reach
the catalog only through `p2m-select catalog` and the reading tool; the proposal records the source (`rules.source`)
and stops on `catalog`.

`selection.disproof_lane: true` (with `source` "catalog", a `backlog` and no leaves in hand) makes a disproof
selection: its backlog is the catalog's shortlist of open theorems whose reading has false-statement risk and whose
check in the readings store (`false_risk_check`) judged the statement false with a counterexample, the shortest disproof
(`effort`) first, then not uncertain first; it takes only those, rechecked live like any leaf in hand. Left out or false, every selection leaves such
readings out as before. RULES.md, "The disproof lane", has the rules.

### Readers

A first reading and a check can use different backends (`--reader-first`, `--reader-check`, or `P2M_READER_FIRST`,
`P2M_READER_CHECK`):

- `qwen` (the default first reader): our own model through an OpenAI-compatible chat API, one candidate a request,
  with a thinking budget of 1,024 tokens. A busy gateway is waited out up to a cap; an answer that does not parse
  gets one repair re-ask, then the candidate is recorded as unreadable (never given a default reading).
- `claude-code` (the default checker): the `claude` command line in headless mode (`claude -p`, JSON output, no
  tools), with the account it is logged in with; no API key is used. It is meant for a person running a selection on
  their own computer: it refuses to start when a CI variable is set or no terminal is attached, unless `--local` is
  given.
- `anthropic`: the Claude API (`uv sync --extra anthropic`, `ANTHROPIC_API_KEY`); not a default.
- `recorded`: saved readings (`--readings FILE`), for replays.

A reader is any object with `read(kind, batch_text, names) -> {name: reading}` (`readers.ReaderBackend`).

### Configuration

All from the environment (`config.py` lists every variable).

| variable | meaning |
|---|---|
| `P2M_API_KEY` | prove2me agent API key (any live request) |
| `P2M_API_BASE` | prove2me API base URL (default `https://prove2.me/api/v1`) |
| `P2M_STATE_DIR` | the state folder (or `--state`) |
| `P2M_LOOKUP_CACHE` | the lookup cache folder (default: the state folder) |
| `P2M_CATALOG_DIR` | the catalog folder (or `--catalog`; scan and run read it when given; a run from the catalog needs it) |
| `P2M_READER_FIRST`, `P2M_READER_CHECK` | the readers per role (default `qwen`, `claude-code`) |
| `P2M_QWEN_BASE_URL`, `P2M_QWEN_MODEL` | the Qwen reader's API (default `https://api.aisathome.org/v1`, `qwen3.8-27b-q3`) |
| `P2M_QWEN_KEY_ENV` | the variable that holds its key (default `P2M_QWEN_API_KEY`) |
| `P2M_QWEN_THINKING_FIRST`, `P2M_QWEN_THINKING_CHECK` | `default`, `low`, `budget1k` or `off` (default `budget1k`, `default`) |
| `P2M_QWEN_BUSY_WAIT_S`, `P2M_QWEN_JOBS` | the busy-gateway wait cap per request (1800 s), requests at once (1) |
| `P2M_CLAUDE_CODE_BIN`, `P2M_CLAUDE_CODE_MODEL`, `P2M_CLAUDE_CODE_EFFORT` | the checker's command, model, effort (`claude`, `claude-opus-5-5`, `high`) |
| `ANTHROPIC_API_KEY`, `P2M_READER_MODEL` | the Claude API reader's key and model |

### Moving from the research code

`p2m-select migrate-state --settings t33.json --state DIR [--from RESEARCH] [--lookup-cache FILE]` builds a state
folder from the research files that ran the earlier selections (read-only there): the pool from every saved scan
through this package's screens, the lookups, the leaves taken, the readings, the creator counts, the definitions and
the lookup cache. `migration.json` in the state folder records the counts. `work/` is git-ignored: keep the state
there or anywhere outside the repository.

### Earlier runs, for the previously-failed half

`p2m-select failed-pool --tasks tasks.json.gz --trials t21-t45 --run DIR` writes `DIR/leaf-runs.json`: one record per
(trial, leaf) from a saved task list (`p2m-runtime tasks list --public --json`), offline, with how far each run got
and whether it proved the leaf. A run proved its leaf when its outline, an in-place `rest` task or its assembly ended
`proved` (`proved_by`, `proved_role`); a proved hole is one step only. `--trials` takes names and `tA-tB` ranges,
comma-separated.

### Automatic selection

One command selects a whole trial from the catalog, with no refresh, no new readings and no git writes, and writes a
root that `p2m-runtime post` reads:

```sh
p2m-select fetch-tasks tasks.json.gz            # the gateway's public task list (no key)
p2m-select auto --rules examples/auto-rules.json --catalog CATALOG --tasks tasks.json.gz --out ROOT \
    --registry leaves.jsonl --selections RAW [--cache DIR] [--taken-seed taken.json] [--trial N]
p2m-runtime post ROOT/plans/tN-mh.json --root ROOT --dry-run
```

The rules file (`p2m-auto-rules/1`, `src/prove2me_agent/selection/data/auto-rules.schema.json`) holds every number:
the size and its new/retry split, reserves, the per-source limit, the retry cap, the scaffold, claim kind and pins (checked
against the scaffold's own declaration: a stale pin is refused), the case caps per class, the calibration leaf, and the
recheck's request budget. `auto` derives what is taken each time: the leaves of every task on the gateway, the
catalog's `tried` marks, the leaf register, and the old selection state's `taken` (`--state DIR`, read only, or a frozen
`p2m-select export-taken --state DIR taken.json`). Nothing is folded. The new half is the catalog's usable easy leaves,
then moderate, then moderate-hard (`choose.fill`); the retry half is the register's leaves ranked by the chance of a proof. Each
candidate is rechecked live in order (`P2M_API_KEY`), and one that fails is replaced by the next. `--recheck-from` uses
recorded results instead and writes only `auto.json`, unless `--replay` asks for the root too (a replay of an earlier
selection); `--dry-run` asks nothing and writes only `auto.json`. Choosing needs no harness (`--dry-run` runs after a
plain `uv sync`); writing the root does.

A half the candidates cannot fill is a failure, not a smaller trial: `auto` exits 3 and writes only `auto.json`, with
the reason and the supply left. `auto.json` also records the picks, the reserves, every exclusion and its reason, each
retry's class source, the requests and the rules file's sha256. The settings file it writes has no approval line unless
`--approved` gives one. A local replay (`tests/regression/test_auto_replay.py`, `P2M_REPLAY_ROOT`) runs `auto` on
earlier trials' inputs and compares the result with what their hand-run selections chose.

### Replenisher

`p2m-replenish run` posts the next trial when the queue needs one, under a standing policy instead of a per-trial
approval line. A scheduled job runs it; one run does, in order:

```sh
p2m-replenish run --policy POLICY.json --catalog CATALOG --out DIR --registry leaves.jsonl --selections RAW \
    [--taken-seed taken.json | --state DIR] [--cache DIR] [--hold TEXT] [--dry-run] [--trigger-only] \
    [--release ID]
```

1. **Hold.** `--hold` (or `P2M_REPLENISH_HOLD`) holds with a reason and an optional `until=<ISO time>`.
2. **Policy.** `POLICY.json` (`p2m-replenish-policy/1`, `src/prove2me_agent/replenish/data/replenish-policy.schema.json`;
   `examples/replenish-policy.json`) is an approval (`approved`, null until given; `by`, not blank once it is;
   `expires`), limits (`lead_h` 12, `max_open_trials`, `max_posts_per_day`, `fallback_factor` 2) and the selection
   rules (`p2m-auto-rules/1`). A null, unbounded or expired approval posts nothing (`unapproved`).
3. **Resume.** A campaign the replenisher made (`posted_by=replenisher`) that is still `preparing` comes first: with no
   task after 2 hours it is voided, never deleted: once a fresh GET shows it still preparing, empty and the same run's,
   it is set `finished` with the label `voided=<run id>` (its number is burned); with tasks, its plans are posted
   again from its bundle (the tasks there answer `exists`), checked against the copy of the policy they were posted
   under (in the bundle) while the approval is the current policy's, read back and set running.
4. **Trigger.** Open leaves (by the `trial`/`leaf` labels: a retried outline is the same leaf; `p2m-submit` tasks are
   not leaves), the leaves finished per hour over the last 6 hours, and the GPU slots online now times a per-slot rate
   learned over the last 72 hours (`/v1/stats/pressure`; a prior of 0.2 with too little data). The rate is the larger of the two, so more nodes count
   at once; it posts when the open leaves would last less than `lead_h`, never above `max_open_trials` unfinished
   trials or `max_posts_per_day` posts. A queue bound by capacity is reported, not a reason to post sooner. An
   explicit `science_slots: 0` is no science capacity (the total slots count only when the field is absent).
5. **Select.** `p2m-select auto` in the same run, under the policy's rules, into `root-tN-<run id>`; a short
   selection is `short`.
6. **Post.** Nothing is written before the whole root passed the personal-data screen (`common/pii.py`, every file)
   and the poster's dry run, and the campaigns read again still allow a post under `max_posts_per_day` and
   `max_open_trials`. Then the campaign, `preparing`, labelled with the run, the plans' sha256 and the bundle's key, created
   after a GET and with `If-None-Match: *` (a number another poster took ends the run with `wait`: the next run
   selects on fresh data); its priority below every running trial's; then the bundle (the whole root, plans included,
   by content, under `env/replenish/`); then the tasks through `p2m-runtime post --policy`, which checks the plans
   against the policy (every block: its lane, group, selection, one leaf, its class's case cap, no key the rules never
   write such as `probe`; and the rules' sha256 in `auto.json` and the settings file must be the policy's) and writes
   the trial file's line as `standing approval <policy sha256[:12]>: <approved>` only once every check passed; then
   the read-back (each task's own GET with a key, else the public list read again for up to 60 s); then, still `preparing`, each item labelled with its leaf's register fields
   (`selection/campaignreg.py`: theorem id, name, alias, group, first selection, date, source, class, orphan; no
   creator), and only then the campaign running. A failed label write is `error` and the next run's resume finishes
   it.
7. **Report.** One line on stdout and in `$GITHUB_STEP_SUMMARY`:
   `decision=<post|wait|hold|unapproved|resume|short|error> trial=<tN|-> lead_h=.. unfinished=.. rate_measured=..
   rate_projected=.. slots=.. reason="..."`, `replenish.json` in `--out`, and a heartbeat to the gateway when a key
   is set (not from a dry or trigger-only run). A bundle under `env/replenish/` that does not unpack is `error`.
   Exit 0 for post, wait, hold and resume; 2 for unapproved; 3 for short; 1 for error.

No git file is written, so the gateway keeps the register of what the replenisher posted: `p2m-select auto
--campaigns FILE` (a saved `p2m-select fetch-campaigns`) adds the items' register lines to `--registry` where it has no
line for that leaf or theorem, and the replenisher passes it its campaigns, with the selections of its earlier trials
unpacked from their bundles (a retry whose selection is in neither is passed over, with the reason).

`--trigger-only` stops after step 4 and reads only the gateway's public endpoints (no key, no `--catalog`, and the
harness is not imported; an unapproved policy is reported, exit 0). `--dry-run` does everything but the gateway's and
the store's writes; with `--recheck-from` it writes the root and runs the poster's dry run on it. `--recheck-from` is
refused without `--dry-run`: a run that posts rechecks live. Environment: `P2M_GATEWAY`, `P2M_QUEUE_PROJECT`, `P2M_QUEUE_KEY`
(the key file), `P2M_S3_BUCKET`, `P2M_S3_REGION`, `P2M_API_KEY` (the live recheck), `GITHUB_RUN_ID`,
`GITHUB_STEP_SUMMARY`.

### Requests

The prove2me client waits 0.2 s before every request, backs off 60 s on a 429 or 5xx (longer when a 429's Retry-After
asks for it) and stops the run on a second one, counts every request (token refreshes included) against a hard cap,
and redacts credential-like fields from what it returns.

## Runtime

Runs one prove2me task from the queue: an outline, a hole, the in-place steps, an assembly or a submit. Its running
scaffolds are the files of `src/prove2me_agent/runtime/data/scaffolds/`, each its base and the keys it changes
(`p2m-runtime scaffold show NAME` prints the complete declaration; [CONTRIBUTING.md, Adding a scaffold](CONTRIBUTING.md#adding-a-scaffold)): v22; v27, which is v22 with the
features first declared in the retired v23, v25 and v26
([RULES.md, Scaffold v23](RULES.md#scaffold-v23-declared-features-v22-declares-each-one-off) and the sections after
it) and a step's tries counted per trial and the earlier trials' outline records in the outline's prompt
([RULES.md, Scaffold v27](RULES.md#scaffold-v27-v26-with-a-steps-tries-scoped-to-the-trial-and-the-earlier-trials-outline-records)); v28,
which is v27 with its caps counted in completion tokens
([RULES.md, Scaffold v28](RULES.md#scaffold-v28-v27-with-its-caps-counted-in-completion-tokens)); and v29, which is
v28 with opencode's compaction requests counted in its caps and a retried round's minutes counted once
([RULES.md, Scaffold v29](RULES.md#scaffold-v29-v28-with-compactions-counted-and-a-retried-rounds-minutes-counted-once)).
A task runs the scaffold its spec names; one that names a retired scaffold (v23 to v26) is refused as retired, and
old records naming one are still read ([CONTRIBUTING.md, Retiring a scaffold](CONTRIBUTING.md#retiring-a-scaffold)).
Every rule and its reason is in [RULES.md](RULES.md#runtime-rules). This package holds so far:

- the **task spec** contract, `data/task-spec.schema.json` (version 2, and version 3 for a task that names the
  release that runs it) with the running scaffolds' names filled in
  from the registry (`p2m-runtime spec schema` prints it, `p2m-runtime spec check` checks a spec): a poster checks a
  spec with it before posting, and the runtime refuses one that does not validate;
- the **scaffold declaration**, validated at load: every key required, no defaults, and every text it sends pinned by
  file and sha256, so a text cannot change under a shipped scaffold;
- every **message** a model reads (first prompts, fix rounds, nudges, the resume text), as templates under
  `data/prompts/`, rendered by `prompts.py`. Each has a snapshot (`tests/snapshots/test_runtime_prompts.py`), and
  they are byte-identical to the research runtime's v22 texts for every recorded task in the test corpus
  (`tests/regression/test_runtime_v22.py`);
- the **worker** on a runner: it claims tasks from the AIs@home gateway (the kinds its lane table claims, `p2m-submit`
  for the submit worker), skips what this release cannot run (pins, selection, trial bundle), runs each task in a
  child (`run-task`, under the lane's image and index, and the lane's own release when the table names one, or the
  task's own when its spec names one: "A task on a release of its own" below), checkpoints it and gives it back on a
  stop;
- the **store**: checkpoints (`ckpt/<trial>/<task>/latest|previous`), evidence (`evidence/<task>/`) and trial
  bundles (`env/trial/sha256-<hex>/bundle.tar`) in an S3 bucket, or a folder for dry runs;
- the **submit task**: our checks, the POST to prove2me, the verdict, the result on the gateway, a retry of a
  transient verdict; and the hourly reconcile of the gateway's results against the submit tasks' records. A leaf our
  check disproves is submitted as a disproof (`proof_type=disprove`) only when the plan and its approved settings say
  `"submit_disproofs": true` (off by default);
- the **release**: `RELEASE.json` (the claim rule, the eligibility) and the runner package;
- the **poster** (`post/`, `p2m-runtime post`): a trial's plan (`data/plan.schema.json`) made into each leaf's first
  task, only under the trial's approved settings file, from the scaffold's declaration (its `post` block), every spec
  checked against the contract before anything is sent, the selections published as trial bundles; the tasks and the
  bundles are byte for byte the research poster's (`tests/unit/test_runtime_post.py`). The plan, the settings file,
  the selections and the leaf registry are read from the folder given (`--root`), never from this repository;
- the **trial writer** (`post/trialwrite.py`, `p2m-runtime trial write`): a trial's posting files written into that
  folder from a write file (`data/trial-write.schema.json`): the selection of its new leaves (`raw/<folder>/
  selection.json` and the `mirror/` of their statements and definition closures), its settings file and plans as
  given, and the new leaves' lines in the leaf registry (`leaves.jsonl`, under its lock), after every check
  (closure, personal data, leaf ids and aliases, the preregistration, the plans and settings against their schemas);
  the files are byte for byte what the research runtime's selection helpers and `p2m_ids.py sync` wrote
  (`tests/unit/test_runtime_trialwrite.py`; `tests/regression/test_trialwrite_records.py` checks a real trial's
  records locally). `p2m-runtime trial sync-ids` is the registry step alone;
- the **budget table** (`budget_table.py`, `p2m-runtime budget-table`, printed by `post --dry-run` too): the minutes
  and rounds each kind of task gets under a scaffold at a trial's settings, made by the runtime's own code, with an
  invariant (no minutes funded for rounds that never run); every running scaffold's table
  is a committed snapshot ([RULES.md, Release safety](RULES.md#release-safety-budget_tablepy-testssnapshotstest_budget_tablepy-testsruntime_scaffold_oraclepy));
- the **outcome simulator** (`simulate.py`, `outcome.py`, `p2m-runtime simulate`): a scaffold's expected proofs and
  GPU-h per 20 moderate-hard leaves at the production caps, with their posterior intervals. Each leaf runs through
  the holes' own stage and each task's own rounds (no model, no Lean, no GPU); only what a model would do is drawn
  from an outcome model fitted on the recorded trials (`data/outcome-model.json`, counts only;
  `tools/fit_outcome_model.py` refits it from the gateway's task list, the round records and the test corpus). CI
  fails a scaffold that is clearly worse than its predecessor (`data/simulate.json`; the rule is in RULES.md, Release
  safety). It sees budgets, rounds and stops, not texts, models or queue order;
- the **check** (`check/`, the outline's part of `holes/`): the file scan, the compile and kernel replay, the verdict,
  holes and disproof, and for an outline the extraction, pre-pass, `plausible`, ledger reuse, the gate, salvage and
  the dry assembly. Lean is behind one interface (`check.lean.Lean`); the tests answer it from rules
  (`tests/lean_fake.py`) or from the recorded runs, and the recorded rounds are judged as research v22 judged them
  (`tests/regression/test_runtime_check.py`, from corpus-v4).
- the **holes** (`holes/`): what follows each task, from the hole ledger alone: the step pre-check of an accepted
  outline, the decision per step (try, hold back behind the riskiest, retry, almost done, repair the outline,
  start over), the assembly and its glue repair, the lemma budget, the case cap and the reserve, and the tasks
  each decision creates. The gateway, the gateway's task record and Lean are injected (`holes/after.py`, `World`).

- the **stages** (`stages.py`): one task joined end to end (`task.Stages`): the leaf (`leaf.py`), the statement
  index (`statement_index.py`), the Lean environment and its jail (`lean_env.py`, `data/lean-env/`), prepare and the
  harness's session and rounds in the sandbox (`prepare.py`, `runner.py`, the knowledge mount in `data/sandbox/`), our
  check as each round's verdict, the holes after the run, and the records (`leafrow.py`).
  `tests/unit/test_runtime_stages.py` runs one leaf from its outline through its holes and assembly to its submit
  task, with a scripted model, the Lean fake and the gateway fake.

Behaviour matches the research runtime's v22 for claims, uploads, submit decisions and releases: its answers to a set
of synthetic cases are in `tests/expected/research-v22/`, and `tests/unit/test_runtime_research_v22.py` holds the
package to them (with the few intended differences named there). `tests/unit/test_runtime_gateway_contract.py` holds
every request to the gateway's request structs and public answers.

### Prompt texts

`data/prompts/` holds exactly the texts the shipped scaffolds send, under plain names: `first-edit.md`,
`prompt/<part>.md` for the parts of the first prompt, `fix/<part>.md` for the fix message's. A scaffold's `texts` pin
each one by file and sha256, and loading the scaffold fails when a file is missing or changed. A text is never edited
under a scaffold that shipped with it: a later scaffold that changes a text adds a sibling file
(`precheck.v27.md`) and its own declaration pointing at it. When a scaffold retires, the files no shipped
scaffold pins are deleted (a test fails on such a file); history is in git and in the research runtime's records.
[data/prompts/README.md](src/prove2me_agent/runtime/data/prompts/README.md) has the steps.

### Scaffold v27

v27 is v22 with the features of the retired v23, v25 and v26 (the step extraction and pre-check patch, the
extension, the second try's coin, resume, the depth-first order, the first-step and first-outline stops and the step
floors), and two keys of its own, each for every leaf. `try_scope: trial`: a leaf's decisions count this trial's tries of a
step, so a step an earlier trial failed is open again on a full first try; proofs, steps shown or claimed false and
the free retry stay shared by every trial, and a resume still reads what the earlier trial's steps did. Each step
with tries set aside writes a `try_scope` rule line. `earlier_outlines`: an outline's first prompt says what the
earlier trials' outline tasks of the leaf recorded (accepted or not, our check's reasons, the task's notes), newest
first, at most 4 tasks and 2,500 characters. It is claimed as `p2m-v17`, and a plan posts it alone or as the A/B arm
of a v22 plan.
The rules are in
[RULES.md, Scaffold v27](RULES.md#scaffold-v27-v26-with-a-steps-tries-scoped-to-the-trial-and-the-earlier-trials-outline-records).

### Scaffold v28

v28 is v27 with its caps counted in completion tokens (`budget_unit`): every cap keeps its number, read as
budget-minutes of 3,000 completion tokens (round 1 of 110 minutes: 330,000 tokens; a 2.5 GPU-h case cap: 450,000).
A round ends at the end of the step that reaches its token cap; the model's own time still ends a round at 2 x its
budget-minutes and a leaf at 2 x its case cap. The texts state the budget in tokens. Its budget table is v27's with a
unit line (`p2m-runtime budget-table --settings S --scaffold v28 --against v27` prints no delta), and it simulates as
v27. Its status records carry token fields that a gateway accepts from aisathome/aisathome#295 on. The rules are in
[RULES.md, Scaffold v28](RULES.md#scaffold-v28-v27-with-its-caps-counted-in-completion-tokens).

### Scaffold v29

v29 is v28 with every completion token counted: the summary request opencode sends at a compaction, which no step
event reports, counts in the token watch (read live from opencode's session database in the sandbox HOME) and in a
round's `metered_tokens` (from the session export). A round the endpoint consumed and the harness ran again records
the minutes of its retry only. Its budget table is v28's. The rules are in
[RULES.md, Scaffold v29](RULES.md#scaffold-v29-v28-with-compactions-counted-and-a-retried-rounds-minutes-counted-once).

### Use

```sh
p2m-runtime scaffold show                 # the declaration, as loaded and checked
p2m-runtime spec check spec.json          # check a task spec against the contract
p2m-runtime trial write write.json --root ROOT --dry-run   # a trial's posting files, built and checked, not written
p2m-runtime trial write write.json --root ROOT   # write them: raw/<folder>/, trials/, plans/, leaves.jsonl lines
p2m-runtime trial sync-ids --root ROOT    # register every selection under ROOT/raw not yet in leaves.jsonl
p2m-runtime post ROOT/plans/t35.json --dry-run   # a plan's tasks, built and checked, nothing posted
p2m-runtime post ROOT/plans/t35.json      # post them (configuration parts gateway and store)
p2m-runtime post ROOT/plans/t36.json --kind p2m-v18   # the whole plan on the canary lane
p2m-runtime post ROOT/plans/t36.json --release ID   # every task on the release the runners list under ID
p2m-runtime budget-table --settings ROOT/trials/t35.json   # the minutes and rounds each task gets, per scaffold
p2m-runtime budget-table --settings S --scaffold v27 --against v22   # what one scaffold's budget changes
p2m-runtime simulate [--scaffold v28] [--against v27] [--leaves N] [--draws N] [--seed N]   # proofs and GPU-h, the gate
p2m-runtime simulate --scaffold-file draft.json --strict   # a draft declaration against its predecessor
p2m-runtime render prompt leaf.json       # a task's first prompt (the input format: prompts.leaf_from_json)
p2m-runtime render fix fix.json           # a fix-round message
p2m-runtime render nudge resume-gateway   # a nudge, with sample values
p2m-runtime env                           # which variables are set (never their values)
p2m-runtime worker [--submit] [--once]    # the queue worker (runner)
p2m-runtime reconcile [--since DAY]       # the submit tasks' results against the gateway's
p2m-runtime release claims --claim-kinds p2m-v17   # or p2m-v18, the canary kind
p2m-runtime release package --tree T --out O --commit C   # the env key from the tree's own data/lean-env/
p2m-runtime statement-index build --src ENV --commit C --date DAY --out DIR   # the statement index of an export
```

The operator's commands (`runtime/ops/`) run on the operator's machine. Each reads only the configuration it needs:
`P2M_GATEWAY`, `P2M_QUEUE_PROJECT` and the queue key file `P2M_QUEUE_KEY` for the queue and campaigns (`--public`
reads the gateway's public task list with no key, and without per-round scores), `P2M_S3_BUCKET` and `P2M_S3_REGION`
(or `P2M_S3_DIR`) for the store, with the caller's AWS credentials.

```sh
p2m-runtime tasks list --trial t39 [--state failed] [--lane hard] [--scaffold v28] [--kind p2m-submit] [--public]
p2m-runtime tasks summary --trial t39 [--trial-file ROOT/trials/t39.json] [--out DIR]   # the results table
p2m-runtime tasks cancel ID... [--reason R]      # what it would cancel; --yes cancels the open ones
p2m-runtime tasks resubmit ID...                 # a failed submit task's proof once more as <id>-r<n>; --yes creates it
p2m-runtime tasks resubmit --failed-since DAY    # every failed submit task since DAY (after a key expiry); --yes
p2m-runtime tasks order ID N                     # an open task's order (lower first)
p2m-runtime campaign finish t39 [--at TIME]      # the campaign finished (the gateway finishes it by itself)
p2m-runtime campaign priority t39 [N|trial|bench|probe|default|clear]   # show or set its claim priority
p2m-runtime key check --key-file F               # or --ssm [NAME]: ok, expired or revoked, or error; never the key
p2m-runtime evidence fetch --trial t39 --to ROOT/raw   # or task ids; --ledger holes/... --ledger-to DIR
```

After a prove2me key expiry: put the new key in place, `key check` both copies (the file and `--ssm`), then
`tasks resubmit --failed-since <the day it expired>` shows the submit tasks it would resubmit and why any is refused;
add `--yes` to create them. Resubmit reads every attempt of the proof on the queue and the failed ones' evidence in the
store (so it needs the store's configuration too), and refuses while an attempt is queued or running, or reached
prove2me or may have; so running it twice creates nothing the second time.

`run-task`, `cleanup-task` and `checkpoint-task` are the worker's child (the harness's child protocol). The worker
needs the AIs@home harness (`aisathome_harness`, 0.4.1 or later) on the Python path, and the package's own
dependencies: `jsonschema` and what it pulls in (one of them, `rpds-py`, is a compiled wheel). The Lean environment
and the sandbox's knowledge mount ship in the package (`runtime/data/`).

### The statement index

A task asks the statement index whether its statement is already stated or proved on prove2me, and what it may
import (`runtime/statement_index.py`). The index is one SQLite file per commit of Formalpedia, prove2me's public
Apache-2.0 export, and this package builds it (`runtime/statement_index_build.py`):

```sh
p2m-runtime statement-index inputs        # the export's repository, branch, environment folder and sparse paths
p2m-runtime statement-index build --src CHECKOUT/envs/0df444a --commit SHA --date YYYY-MM-DD --out DIR
p2m-runtime statement-index digest DIR/index.sqlite   # a content digest: equal for two builds of one export
```

`build` reads a checkout of the export (statements and definitions, no proofs: `inputs` lists the paths), takes about
an hour on one core per half million theorems, needs no Lean, model or harness, and writes `DIR/index.sqlite` and
`DIR/build.json`. Cloning the export, the schedule and publishing the file to the runners are the operator's. The
builder and the reader compute a statement's keys with the same functions (`runtime/statement_keys.py`), a test
builds an index and looks it up with the reader, and another pins the keys of known statements: a change that would
make a published index stop matching fails there. The export's two layouts are both read, by the builder and by a
task: the flat one (`Theorems/Thm_<slug>.lean`) and the sharded one (`Theorems/hex_XX/hex_YY/Thm_<slug>.lean`, with
module names to match). A leaf's text and a workspace keep the platform's flat module names, so a statement has the
same keys under either layout and a file fetched from a sharded export is written with flat imports. The rules are in
[RULES.md, The statement index's builder](RULES.md#the-statement-indexs-builder-statement_index_buildpy-statement_keyspy).

### Configuration

Every address and path is the operator's, from the environment; only prove2me's public API base has a default. A part
is read where it is needed and fails with every missing variable named.

| part | variables |
|---|---|
| gateway | `P2M_GATEWAY`, `P2M_QUEUE_PROJECT`, `P2M_QUEUE_KEY` (key file), `P2M_MODEL_KEY` (key file), `P2M_BASE_URL`, `P2M_MODEL` |
| store | `P2M_S3_BUCKET`, `P2M_S3_REGION` |
| submit | `P2M_API_BASE` (default `https://prove2.me/api/v1`), `P2M_SUBMIT_KEY_SSM`, `P2M_SUBMIT_STATUS_SSM`, `P2M_SUBMIT_AGREEMENT_SSM` |
| host | `P2M_WORK`, `P2M_IMAGE`, `P2M_ELAN_HOME` |
| lanes | `P2M_STATEMENT_INDEX`, `P2M_LANE_TABLE` (a model worker and its children only; the submit worker starts without them) |

The submit switch: before each POST the submit task reads two SSM parameters (in `P2M_S3_REGION`, with the instance
role's credentials): `P2M_SUBMIT_STATUS_SSM` (`active`, `paused`, `local-only` or `ended`) and
`P2M_SUBMIT_AGREEMENT_SSM` (where and when the project's maintainers agreed to agent submissions). It posts only when
the status is `active` and the agreement is not empty; a missing parameter, an SSM error, any other status or an empty
agreement ends the task `refused`. Setting the status to `paused` stops submissions at the next one, without a release
or a restart.

The worker's and the Lean host's tuning have defaults and are checked when they are read (a malformed value is named,
never ignored):

| variable | default | |
|---|---|---|
| `P2M_WORKER`, `P2M_WORKER_INSTANCE` | `<host>-1`, `1` | the worker's name (a submit worker, by instance or `--submit`: `<host>-submit`); instance `submit` is the submit worker |
| `P2M_MIN_FREE_GB` | 8 | no claim below this much free disk under `P2M_WORK` |
| `P2M_HOLD_S` | the gateway's | how long a given-back task waits for this worker |
| `P2M_BUSY_FILE` | none | holds the task id while a child runs |
| `P2M_RELEASES` | none | the runner's list of unpacked releases, for tasks that name their release (below) |
| `P2M_WORKERS_PER_SLOT` | no limit | model tasks per model slot online (the slot gate) |
| `P2M_SLOT_IDLE_S`, `P2M_SLOT_STARTUP_S`, `P2M_SLOT_MAX_PER_SLOT` | off, 300, 2 | the slot gate's idle release |
| `P2M_SESSION_GB`, `P2M_CACHE_RESERVE_GB` | 0 (off), 6 | the memory gate |
| `P2M_RECONCILE_EVERY_S` | 3600 | the idle submit worker's reconcile; 0: never |
| `P2M_SPOT_WATCH`, `P2M_SPOT_EVERY_S` | on with a bucket, 5 | spot interruption notices |
| `P2M_QUEUE_POLL_S` | 60 | an idle worker's wait before it asks again |
| `P2M_BUILD_SLOTS` | unset | the host's Lean build slots (1-8) |
| `P2M_WARM_EVERY_S` | 300 | the first model worker's Mathlib warm-up; 0: off |
| `P2M_WARM` | 1 | the Mathlib warm-up (before a session, and the periodic one); 0: off |
| `P2M_OPEN_CHECK_S` | 1800 | a model task's check at its start that its leaf is still open on prove2me (public search, no key): how long one answer per leaf is kept; 0: off |
| `P2M_BUILD_MIN_FREE_GB` | the harness's | a Lean build waits for this much available memory |
| `P2M_JAIL_IMAGE`, `P2M_JAIL_USER` | `P2M_IMAGE`, the harness's | the jail every Lean run on a model's text uses: its image, its uid:gid |
| `P2M_JAIL_MEMORY_GB` | 3/4 of memory, at least 8 | the jail's memory limit |
| `P2M_DEFS_CACHE` | 1 (in `P2M_WORK/defs-cache`) | the check workspaces' definitions cache: 1, 0 (off) or a folder |
| `P2M_LEAN_DIRECT` | 0 | the check's builds without Lake's walk over Mathlib, with Lake's output rebuilt (same verdicts); 1: on |
| `P2M_CHECK_DIRECT` | as `P2M_LEAN_DIRECT` | the same for the model's own `p2m-check` in its sandbox (same printed lines); 1, 0 |
| `P2M_S3_ENDPOINT`, `P2M_S3_DIR` | the region's, none | an S3 endpoint; a folder that stands in for the bucket |

### Contracts for operators

Two files pass between this package and whoever runs its runners. Each has a JSON Schema in the package
(`runtime/data/`) and commands that read and check it, so an operator's tooling does not import the package's code or
copy its key lists:

| file | written by | read by | schema |
|---|---|---|---|
| `RELEASE.json` of a runner package | `p2m-runtime release package` | the operator (publishing, which runners to keep), a worker whose lane names the package | `release.schema.json` |
| the lane table (`P2M_LANE_TABLE`) | the runner's set-up | the model worker | `lane-table.schema.json` |

```sh
p2m-runtime release schema                # the schema, as JSON (also: lane-table schema)
p2m-runtime release check OUT/RELEASE.json     # exit 0, or 1 with every broken rule on standard error
p2m-runtime lane-table check lane-table.json   # the same for a lane table, before a worker is started on it
p2m-runtime release eligible OUT/RELEASE.json --tasks tasks.json --claim-kinds p2m-v17   # which tasks a runner takes
```

- `release package` checks the RELEASE.json it is about to write and writes none that breaks the schema.
  `release check` adds the rules between the keys (the kinds the eligibility and the scaffolds name are kinds the
  release claims). It does not open the package's files: comparing `RELEASE-FILES` with what was shipped stays the
  publisher's check.
- `release eligible` answers, for each task of a gateway task list (`--tasks FILE`, or `-` for standard input; the
  list or the object that holds it under `tasks`), why a runner of the release would not take it, with the release's
  own rule: `{"eligible": N, "tasks": [{"id", "kind", "why"}]}`, `why` null for a task it takes. `--claim-kinds` is a
  lane's `P2M_CLAIM_KINDS`; `--no-model-workers` and `--no-submit-worker` describe a runner without them. Without a
  RELEASE.json it uses the installed code's own eligibility. It reads only the file's `eligibility`, so it also
  answers for an older release.
- The worker reads a lane table with its own checks, not the schema, so a runner treats a given table as it did
  before the schema existed. The tests hold the two together over a list of tables: one the worker refuses breaks
  the schema, and one it reads keeps it, except a `format` of `true`, which the worker reads as 1.
- Both schemas allow keys they do not name. A new key is added to the schema with the code that writes it (a test
  compares the two); a key that changes meaning gets a new `manifest` or `format` number. Check a RELEASE.json with
  the commands of the release that wrote it: a later release's schema requires the keys added since.

### A task on a release of its own

A lane runs one release for every task of its kinds. A task may instead name the release that runs it, so a new
release can be tried, or put to use, on runners that are already up, without a new lane or a restart:

- **The id.** A release id is opaque: 3 to 63 of `a-z`, `0-9` and `-`. This package never parses it; the runners'
  set-up decides what an id names (today a runner package) and gives each id a tree on the host. Another kind of
  artifact needs no new spec version.
- **The poster.** `p2m-runtime post PLAN --release ID` (`p2m-replenish run --release ID`, or
  `P2M_REPLENISH_RELEASE`, passes it on) writes `"release": ID` into every task's spec, makes the spec version 3
  (`v`, and `spec` in its pins) and gives the task the public label `release`. Every later task of the leaf copies
  all three, and the leaf's submit task records the id (spec and label). It changes where a task runs, not what the
  approval covers. Without the option a task is what it was: spec version 2, no label. The id is public, so the
  poster refuses one the gateway would take for a key (a prefix such as `sk-` or `nt-`), in a dry run too. A
  replenisher run that finishes a partly posted trial posts the rest with the release the trial's tasks already
  name (or none), whatever it was started with, and says so.
- **The runner.** The set-up unpacks the releases it wants to offer and lists them in a JSON file, `P2M_RELEASES`,
  which it replaces as a whole (a new file moved into place):
  `{"v": 1, "releases": {"<id>": {"dir": "<the unpacked tree>", "commit": "<40 hex>", "sha256": "<64 hex of the
  archive>"}}}`. An entry may instead be `{"refused": "<why>"}`, for a release the set-up could not accept. The
  worker only reads the file, again whenever it changed, so a release can be added while it runs; it fetches and
  verifies nothing itself, and an entry it cannot read is left out.
- **Before the claim.** A worker with a slot gate reads the public task list, and a task's `release` label tells it
  which release the task needs. Such a task is runnable only while that release is in the list and usable; its
  scaffold and kind are then checked against that release's `RELEASE.json`, not the lane's. A task whose release is
  not here is passed over without a claim: a claim that is given back counts against the task at the gateway. With
  a list configured the worker claims only what the gate picked, by id: when the gate saw nothing queued it does
  not claim by kind, and looks again at its next poll.
- **Usable.** The tree's `RELEASE.json` must load as a lane's `code` does, name the commit the list names, read spec
  version 3, need no newer harness than the runner's, use the Lean environment of the task's lane and the bundle
  format the worker fetches, and its own libraries (`deploy/site`) must be built for the running interpreter: each
  library's own record (`*.dist-info/WHEEL`) is matched by Python version, ABI, machine and, for `manylinux` tags,
  the C library's version; a library without the record is not judged. An entry that points at the worker's own
  tree must name that tree's commit like any other.
- **Not listed yet, or needs a new runner.** A release that is not in the list heals when the set-up lists it; its
  tasks are looked at again at every pass. A release that is listed but fails the check above, or that the list
  marks `refused`, will not become usable on this runner: the worker says so once (`RELEASE UNUSABLE: ...`, with the
  id and the reason), remembers it until it restarts and never checks it again.
- **The claim.** The release is resolved again, before the pins are checked. The task then runs as on a lane of
  that release (its children import that tree and its libraries first) with the image, statement index and name of
  the lane of its kind, for as long as the worker has it: its checkpoint, its cleanup and a resume after a give-back
  or a restart included. The lane's release never stands in. The claim's log line names the id, the commit and the
  archive's sha256, and the run's record (`provenance.json`, the result's provenance) has that release's commit
  with `release_id` and `archive_sha256`. The worker tells each child which release it resolved the task to
  (`P2M_RELEASE_ID`), and a child gives a task that names another release, or one started by a worker that says
  nothing, back before it reads or starts anything. Only a list that changed between the gate's look and the claim gives a
  claimed task back for its release (passed over for ten minutes). A claimed task whose label and spec name
  different releases, or only one of them names one, is a bad task: not run, logged, passed over for 12 hours.
- **The submit task** runs on the release of whichever runner's submit worker claims it. Its spec stays version 2,
  and the submit path reads the proof's files and the leaf, never the scaffold's declaration, so a proof made under
  a scaffold the submit worker's release does not know is still submitted.
- **Older workers.** A worker from before version 3 gives a version 3 task back at its pin check ("spec version 3
  unknown to this release") and passes it over for an hour; it never runs it on its lane's release. When such a
  worker has a lane on a release that does read version 3, that release's child refuses the task as above, and it
  is given back. So tasks that
  name a release should be posted once the runners' workers read version 3: a release says so with the feature
  `task_release` and `3` in `spec_versions` of its `RELEASE.json`. A release without them cannot be named by a task
  either. Tasks that name no release run on every worker as before.

What a task's release can change is the package's own code and data: scaffolds, prompts, the rounds, the checks'
logic. These still need a new runner: another Lean environment, another sandbox image or statement index (they are
the lane's), a newer harness, another interpreter version or platform than the release's libraries were built for,
the worker loop itself (claims, gates, checkpoints and give-backs are the running worker's), the submit step, a
kind no lane of the runner claims, and spec fields or versions the worker's own release cannot read.

## Development

```sh
uv run pytest          # no prove2me, no model API, no keys
uv run ruff check . && uv run ruff format --check .
uv run basedpyright
```

[CONTRIBUTING.md](CONTRIBUTING.md) has the code standard (exhaustive choices over closed sets, no hidden defaults,
snapshots of everything sent to a model) and every check CI runs. `tests/snapshots/test_prompts.py` holds the exact
requests the reader backends send, as files under `tests/snapshots/__snapshots__/`;
`tests/snapshots/test_runtime_prompts.py` holds every message the runtime sends, rendered from invented inputs.

`tests/regression/` replays the test corpus: two recorded selections (trials 31 and 32), which must reach the
decisions summed up in `tests/expected/`, the research runtime's v22 messages, which the runtime must render byte
for byte, and its check's recorded rounds, which the runtime must judge the same way. The corpus is not in git: the tests download it once from a release of this repository and skip without
the network. `tests/regression/README.md` says what it holds and how a new version is made; CONTRIBUTING.md has the
test data policy.

## Layout

```
src/prove2me_agent/selection/
  api.py        the endpoint paths (the client is common/prove2me.py)
  config.py     configuration from the environment
  settings.py   a trial's settings (data/settings.schema.json)
  screens.py    static screens and the pre-rank
  lean.py       Lean text helpers: imports, the definition closure
  facts.py      facts that put a theorem out (submissions, status, reductions)
  cache.py      the lookup cache
  lookups.py    the lookups (batched definitions), the parent check, the shortlist refresh
  checks.py     the candidate record and its flags
  ranking.py    pre-screen, creator yields, the lookup order
  rubric.py     the reading rubric in code (data/rubric.md)
  readers.py    readings: batch text, validation, merging, reader backends (Qwen, Claude Code, Claude API)
  pipeline.py   one run: recheck, rank, look up, read
  headless.py   the whole run unattended and resumable, with the dry-run proposal
  migrate.py    a state folder from the research code's files
  choose.py     the trial's leaves in fill order: easy, moderate, moderate-hard
  proposal.py   selection.json, proposal.md, plan files (the poster's format, runtime/data/plan.schema.json)
  scan.py       the window scan
  state.py      what carries from one trial to the next
  failed_pool.py  leaf-runs from a saved task list
  tasklist.py   the gateway's public task list: fetched, and which leaves and trials are running
  taken.py      what is taken, derived from the tasks, the catalog, the register and the old state
  campaignreg.py  register lines kept in campaign items' labels: written by the replenisher, read by auto
  retry.py      the retry half's ranking and each leaf's progress
  recheck.py    the live recheck before a leaf is chosen (live, recorded, or none in a dry run)
  autorules.py  the rules of an automatic selection (data/auto-rules.schema.json)
  auto.py       one automatic selection: pools, picks, the post-ready root, auto.json
  auto_cli.py   p2m-select auto, fetch-tasks, export-taken
  cli.py        p2m-select

src/prove2me_agent/runtime/
  config.py     configuration from the environment, by part
  spec.py       the task spec contract (data/task-spec.schema.json)
  spec_types.py the task spec's shape as types (TypedDicts held to the schema by a test)
  scaffold.py   the scaffold registry and declarations (data/scaffolds/, data/scaffold-root.json, the schemas)
  templates.py  message kinds, the pinned text loader, strict fill
  prompts.py    every message: first prompts, fix rounds, nudges, resume (data/prompts/)
  session.py    a task's model session: the harness's settings, the round-1 watch, the segment's watches
  watches.py    the watches: first edit, progress, context drop, plan and outline, false claim, re-read
  rounds.py     a round's record and verdict, the fix message or the stop, the task's final adjustments
  lean_text.py  Lean text helpers: the lexer, comment and literal masking, namespaces, the target's name, the skeleton
  records.py    JSON record helpers
  safefs.py     reading a model's files without following links out of the tree
  index.py      the statement index's interface and its import helpers
  statement_keys.py         a statement's index keys, constants and full-text body (builder and reader)
  statement_index_build.py  the statement index's builder (data/statement-index-inputs.json)
  check/
    lean.py     the Lean interface (workspace, build, kernel replay), the kernel's verdict, Lean's errors
    scan.py     the file scan: forbidden words, options, imports
    verdict.py  one round's check: compile, replay, holes, disproof, scratch rescue
    outline.py  the outline's check: shape, size, salvage, the gate; a round by role
  holes/
    text.py     hole statements: scopes, context, signatures
    ledger.py   the hole ledger (format unchanged)
    extract.py  extraction, pre-pass, plausible, reuse, the gate
    assemble.py the assembly (dry, real) and the assembly repair's seed
    state.py    the steps' statuses and the plain decision, from the ledger
    decide.py   the leaf's decision after each task: riskiest first, repairs, almost done, the budget gates
    tasks.py    the tasks a decision asks for (child specs, fixed ids)
    budget.py   the lemma budget, the case cap, the reserve
    precheck.py the step pre-check (one model call on an accepted outline)
    record.py   a task's end into the ledger
    explain.py  the submission's explanation.md
    seed.py     what the holes add to a task's leaf
    after.py    the stages: after a model task, the assembly, a hole closed at its start
  worker.py     the queue worker: lanes, claim checks, the slot gate, the child per task
  task.py       one task in the child: the route by role, checkpoints, the result, the stages interface
  store.py      checkpoints, evidence and trial bundles in the store
  gateway.py    the task queue: the records the runtime creates, the slot log
  submit.py     the submit task: checks, the POST, the verdict, its retry; the submit key from SSM
  results.py    results on the gateway; the reconcile
  release.py    RELEASE.json, the claim rule, the runner package, provenance
  contracts.py  RELEASE.json and the lane table as schemas (data/release.schema.json, data/lane-table.schema.json)
  post/
    plan.py     a plan's tasks (data/plan.schema.json): caps, pins, the band, the reserve's first cut
    approval.py the trial's settings file: the approval line, the plan made from it
    registry.py the leaf registry (leaves.jsonl): the id rule, the append-only sync under its lock
    trialwrite.py a trial's posting files (`trial write`): the selection, its mirror, settings, plans, registry
    bundle.py   a selection's trial bundle, built and published
    campaign.py the trial's campaign on the gateway
    command.py  the steps of `p2m-runtime post`, in order
  ops/          the operator's commands: tasks (list, cancel, resubmit, order), summary, campaigns, key, evidence
  cli.py        p2m-runtime

src/prove2me_agent/replenish/
  policy.py     the standing policy (data/replenish-policy.schema.json) and the poster's --policy check
  trigger.py    when to post: open leaves, the measured and projected rates, the lead, the limits
  gw.py         the gateway as the replenisher reads and writes it
  run.py        one run: hold, policy, resume, trigger, select, post, report
  cli.py        p2m-replenish

src/prove2me_agent/common/
  prove2me.py   the prove2me client the selection and the submit task share (two retry policies)
  pii.py        the personal-data filter (the selection's texts, a task's prompt and definitions)
```

## License

Apache-2.0; see [LICENSE](LICENSE).
