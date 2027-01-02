<!-- SPDX-License-Identifier: Apache-2.0 -->
# prove2me-agent

An agent that proves open Lean 4 theorems from [prove2me](https://prove2.me) with an open-weight model on
[AIs@home](https://aisathome.org) volunteer GPUs.
**This project is not affiliated with or endorsed by prove2me.**

This repository holds the selection, the proving runtime (its contract, its scaffolds, every message it sends a model,
the queue worker and the submit task) and the replenisher, which posts the next trial under a standing policy.

## Selection

Chooses open theorems from [prove2me](https://prove2.me) for a proving trial: which leaves a model should try, read and
classified before any GPU time is spent on them.

A trial wants a fixed number of *leaves* (open theorems with no accepted reduction), only a few from any one paper: as
many as it can find that a model can be expected to prove, and harder ones for the places left. prove2me holds tens of
thousands of open theorems, and each costs API requests to check and a model reading to classify, so the selection
spends a request budget where usable leaves are most likely:

1. **Scan** the theorems created since the last scan and drop, for good, what the listing alone rules out (wrong
   environment, too young, a famous open problem, personal data, ...).
   The rest joins the pool.
2. **Rank** the pool: skip what the lookup cache already knows is out, then order by expected usable leaves per expected
   request (the creator's track record, the namespace's history, the cost of the lookup).
3. **Look up** in that order (definitions first, then siblings, submissions, decompositions), stopping each lookup at
   the first fact that puts the theorem out; a cache keeps every answer for the next run.
4. **Read**: a model classifies every clean candidate against a fixed rubric
   (`src/prove2me_agent/selection/data/rubric.md`); easy and moderate readings are checked by a second reading with the
   full definitions.
5. **Choose** the trial's leaves, a limited number per source, in fill order: easy first, then moderate, then
   moderate-hard, up to the trial's size (`selection.leaves`).
   **Write** the proposal: `selection.json`, `proposal.md` and the plan files a trial runner reads.

Every rule, and why it is there, is in [RULES.md](RULES.md).

## Use

Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```sh
uv sync
export P2M_API_KEY=...                   # a prove2me agent API key
export P2M_QWEN_API_KEY=...              # an AIs@home API key (the first reader)
export P2M_STATE_DIR=/path/to/state      # pool, history, yields, definitions, lookup cache
export P2M_CATALOG_DIR=/path/to/catalog  # every open theorem (optional: without it, scan pages the window itself)
uv run p2m-select catalog --settings tN.json --run runs/tN   # refresh the catalog: the whole open list
                                                               # (the only command that brings new theorems in)
uv run p2m-select scan    --settings tN.json --run runs/tN
uv run p2m-select run     --settings tN.json --out runs/tN   # read, check, choose; a dry-run proposal
uv run p2m-select refresh --settings tN.json --run runs/tN   # the chosen leaves, live, just before the plan
uv run p2m-select write   --settings tN.json --run runs/tN
uv run p2m-select close   --settings tN.json --run runs/tN   # fold the run's proposal into the state
```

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

## Runtime

Runs one prove2me task from the queue: an outline, a hole, the in-place steps, an assembly or a submit.
Its running scaffolds are the files of `src/prove2me_agent/runtime/data/scaffolds/`, each its base and the keys it
changes (`p2m-runtime scaffold show NAME` prints the complete declaration; [CONTRIBUTING.md, Adding a
scaffold](CONTRIBUTING.md#adding-a-scaffold)):

- v22: the root declaration, unchanged;
- v27: v22 with the outline, decision, resume and stop-rule features turned on (marked "v27+" in the
  [rules](RULES.md#runtime) where they act), a step's tries counted per trial, the earlier trials' outline records in
  the outline's prompt, and the pre-check's class rule and definitions;
- v28: v27 with its caps counted in completion tokens;
- v29: v28 with opencode's compaction requests counted in its caps and a retried round's minutes counted once.

[The running scaffolds](docs/rules/scaffolds.md) has a table of every key that differs between them.
A task runs the scaffold its spec names; one that names a retired scaffold is refused as retired, and old records
naming one are still read ([CONTRIBUTING.md, Retiring a scaffold](CONTRIBUTING.md#retiring-a-scaffold)).
Every rule and its reason is in [RULES.md](RULES.md#runtime).
What this package holds is in [docs/runtime.md](docs/runtime.md).

### Use

```sh
p2m-runtime scaffold show                 # the declaration, as loaded and checked
p2m-runtime spec check spec.json          # check a task spec against the contract
p2m-runtime trial write write.json --root ROOT --dry-run   # a trial's posting files, built and checked, not written
p2m-runtime trial write write.json --root ROOT   # write them: raw/<folder>/, trials/, plans/, leaves.jsonl lines
p2m-runtime trial sync-ids --root ROOT    # register every selection under ROOT/raw not yet in leaves.jsonl
p2m-runtime post ROOT/plans/tN.json --dry-run   # a plan's tasks, built and checked, nothing posted
p2m-runtime post ROOT/plans/tN.json      # post them (configuration parts gateway and store)
p2m-runtime post ROOT/plans/tN.json --kind p2m-v18   # the whole plan on the canary lane
p2m-runtime post ROOT/plans/tN.json --release ID   # every task on the release the runners list under ID
p2m-runtime budget-table --settings ROOT/trials/tN.json   # the minutes and rounds each task gets, per scaffold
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

The operator's commands (`runtime/ops/`) run on the operator's machine.
Each reads only the configuration it needs: `P2M_GATEWAY`, `P2M_QUEUE_PROJECT` and the queue key file `P2M_QUEUE_KEY`
for the queue and campaigns (`--public` reads the gateway's public task list with no key, and without per-round scores),
`P2M_S3_BUCKET` and `P2M_S3_REGION` (or `P2M_S3_DIR`) for the store, with the caller's AWS credentials.

```sh
p2m-runtime tasks list --trial tN [--state failed] [--lane hard] [--scaffold v28] [--kind p2m-submit] [--public]
p2m-runtime tasks summary --trial tN [--trial-file ROOT/trials/tN.json] [--out DIR]   # the results table
p2m-runtime tasks cancel ID... [--reason R]      # what it would cancel; --yes cancels the open ones
p2m-runtime tasks resubmit ID...                 # a failed submit task's proof once more as <id>-r<n>; --yes creates it
p2m-runtime tasks resubmit --failed-since DAY    # every failed submit task since DAY (after a key expiry); --yes
p2m-runtime tasks order ID N                     # an open task's order (lower first)
p2m-runtime campaign finish tN [--at TIME]      # the campaign finished (the gateway finishes it by itself)
p2m-runtime campaign priority tN [N|trial|bench|probe|default|clear]   # show or set its claim priority
p2m-runtime key check --key-file F               # or --ssm [NAME]: ok, expired or revoked, or error; never the key
p2m-runtime evidence fetch --trial tN --to ROOT/raw   # or task ids; --ledger holes/... --ledger-to DIR
```

`run-task`, `cleanup-task` and `checkpoint-task` are the worker's child (the harness's child protocol).
The worker needs the AIs@home harness (`aisathome_harness`, 0.4.1 or later) on the Python path, and the package's own
dependencies: `jsonschema` and what it pulls in (one of them, `rpds-py`, is a compiled wheel).
The Lean environment and the sandbox's knowledge mount ship in the package (`runtime/data/`).

### Configuration

Every address and path is the operator's, from the environment; only prove2me's public API base has a default.
A part is read where it is needed and fails with every missing variable named.

| part | variables |
|---|---|
| gateway | `P2M_GATEWAY`, `P2M_QUEUE_PROJECT`, `P2M_QUEUE_KEY` (key file), `P2M_MODEL_KEY` (key file), `P2M_BASE_URL`, `P2M_MODEL` |
| store | `P2M_S3_BUCKET`, `P2M_S3_REGION` |
| submit | `P2M_API_BASE` (default `https://prove2.me/api/v1`), `P2M_SUBMIT_KEY_SSM`, `P2M_SUBMIT_STATUS_SSM`, `P2M_SUBMIT_AGREEMENT_SSM` |
| host | `P2M_WORK`, `P2M_IMAGE`, `P2M_ELAN_HOME` |
| lanes | `P2M_STATEMENT_INDEX`, `P2M_LANE_TABLE` (a model worker and its children only; the submit worker starts without them) |

The submit switch: before each POST the submit task reads two SSM parameters (in `P2M_S3_REGION`, with the instance
role's credentials): `P2M_SUBMIT_STATUS_SSM` (`active`, `paused`, `local-only` or `ended`) and
`P2M_SUBMIT_AGREEMENT_SSM` (where and when the project's maintainers agreed to agent submissions).
It posts only when the status is `active` and the agreement is not empty; a missing parameter, an SSM error, any other
status or an empty agreement ends the task `refused`.
Setting the status to `paused` stops submissions at the next one, without a release or a restart.

The worker's and the Lean host's tuning have defaults and are checked when they are read (a malformed value is named,
never ignored):

| variable | default | |
|---|---|---|
| `P2M_WORKER`, `P2M_WORKER_INSTANCE` | `<host>-1`, `1` | the worker's name (a submit worker, by instance or `--submit`: `<host>-submit`); instance `submit` is the submit worker |
| `P2M_MIN_FREE_GB` | 8 | no claim below this much free disk under `P2M_WORK` |
| `P2M_HOLD_S` | the gateway's | how long a given-back task waits for this worker |
| `P2M_BUSY_FILE` | none | holds the task id while a child runs |
| `P2M_RELEASES` | none | the runner's list of unpacked releases, for tasks that name their release (below) |
| `P2M_BOOT_RELEASE` | none | the runner's boot release file: an idle worker with no task held exits with status 75 when it names another commit as current, for the unit to start it on that release ([docs/runtime.md](docs/runtime.md)) |
| `P2M_MODEL_EITHER` | off | model roles (comma-separated, two or more, e.g. `agent,agent-muse`) that a task whose spec names no model may run on: the role with the most free slots is chosen at the task's first start and kept by it and every later task of its leaf (`runtime/model_pick.py`) |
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

## Reference

- [RULES.md](RULES.md): every rule the selection and the runtime apply, with its reason, one file per area.
- [docs/selection.md](docs/selection.md): running a selection, its settings and state, the catalog, the readers and the
  automatic selection.
- [docs/replenisher.md](docs/replenisher.md): the replenisher, which posts the next trial under a standing policy.
- [docs/runtime.md](docs/runtime.md): what the runtime package holds, its prompt texts, the running scaffolds, the
  statement index and the files it shares with operators.

## Development

```sh
uv run pytest          # no prove2me, no model API, no keys
uv run ruff check . && uv run ruff format --check .
uv run basedpyright
```

[CONTRIBUTING.md](CONTRIBUTING.md) has the code standard (exhaustive choices over closed sets, no hidden defaults,
snapshots of everything sent to a model) and every check CI runs.
`tests/snapshots/test_prompts.py` holds the exact requests the reader backends send, as files under
`tests/snapshots/__snapshots__/`; `tests/snapshots/test_runtime_prompts.py` holds every message the runtime sends,
rendered from invented inputs.

`tests/regression/` replays the test corpus: two recorded selections, which must reach the decisions
summed up in `tests/expected/`, the research runtime's v22 messages, which the runtime must render byte for byte, and
its check's recorded rounds, which the runtime must judge the same way.
The corpus is not in git: the tests download it once from a release of this repository and skip without the network.
`tests/regression/README.md` says what it holds and how a new version is made; CONTRIBUTING.md has the test data policy.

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
  auto_cli.py   p2m-select auto, fetch-tasks, export-taken, catalog-publish, writeback
  catalog_store.py  the catalog as a content-addressed snapshot in the store: packed, published, fetched, checked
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
    ledger.py   the hole ledger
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
  writeback.py  a posted trial's records from its bundle into a records folder (p2m-select writeback)
  cli.py        p2m-replenish

src/prove2me_agent/common/
  prove2me.py   the prove2me client the selection and the submit task share (two retry policies)
  pii.py        the personal-data filter (the selection's texts, a task's prompt and definitions)
  mem.py        one line of the process's memory at a phase boundary (the replenisher's run)
```

## License

Apache-2.0; see [LICENSE](LICENSE).
