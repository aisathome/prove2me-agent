<!-- SPDX-License-Identifier: Apache-2.0 -->
# The runtime

What the runtime package holds, its prompt texts, the running scaffolds, the statement index and the files it shares
with operators.
The overview, the commands and the configuration are in the [README](../README.md); every rule and its reason is in
[RULES.md](../RULES.md).

## What the package holds

- the **task spec** contract, `data/task-spec.schema.json` (version 2, and version 3 for a task that names the release
  that runs it) with the running scaffolds' names filled in from the registry (`p2m-runtime spec schema` prints it,
  `p2m-runtime spec check` checks a spec): a poster checks a spec with it before posting, and the runtime refuses one
  that does not validate;
- the **scaffold declaration**, validated at load: every key required, no defaults, and every text it sends pinned by
  file and sha256, so a text cannot change under a shipped scaffold;
- every **message** a model reads (first prompts, fix rounds, nudges, the resume text), as templates under
  `data/prompts/`, rendered by `prompts.py`.
  Each has a snapshot (`tests/snapshots/test_runtime_prompts.py`), and v22's are byte-identical to the texts every
  recorded task in the test corpus read (`tests/regression/test_runtime_v22.py`);
- the **worker** on a runner: it claims tasks from the AIs@home gateway (the kinds its lane table claims, `p2m-submit`
  for the submit worker), skips what this release cannot run (pins, selection, trial bundle), runs each task in a child
  (`run-task`, under the lane's image and index, and the lane's own release when the table names one, or the task's own
  when its spec names one: "A task on a release of its own" below), checkpoints it and gives it back on a stop;
- the **store**: checkpoints (`ckpt/<trial>/<task>/latest|previous`), evidence (`evidence/<task>/`) and trial bundles
  (`env/trial/sha256-<hex>/bundle.tar`) in an S3 bucket, or a folder for dry runs;
- the **submit task**: our checks, the POST to prove2me, the verdict, the result on the gateway, a retry of a transient
  verdict; and the hourly reconcile of the gateway's results against the submit tasks' records.
  A leaf our check disproves is submitted as a disproof (`proof_type=disprove`) only when the plan and its approved
  settings say `"submit_disproofs": true` (off by default);
- the **release**: `RELEASE.json` (the claim rule, the eligibility) and the runner package;
- the **poster** (`post/`, `p2m-runtime post`): a trial's plan (`data/plan.schema.json`) made into each leaf's first
  task, only under the trial's approved settings file, from the scaffold's declaration (its `post` block), every spec
  checked against the contract before anything is sent, the selections published as trial bundles; the tasks and the
  bundles are held byte for byte to committed expected output (`tests/unit/test_runtime_post.py`).
  The plan, the settings file, the selections and the leaf registry are read from the folder given (`--root`), never
  from this repository.
  A leaf that another open trial holds refuses the whole post before anything is written (no bundle, task or
  campaign), naming each leaf and the trial; a dry run refuses the same way (`post/busy.py`). A trial is open while it
  has a queued or leased task of a leaf (a `p2m-submit` task is no leaf's), and it holds every leaf it has a task of,
  by the `trial` and `leaf` labels, as read from the gateway's public task list; the plan's own trial, a trial with no
  open task and the plan's calibration leaf (its calibration block's, whatever the id) are exempt.
  `--allow-shared-leaves` posts them anyway, for a paired design (a `note:` line names each). Known gap: the list is a
  cached snapshot and the check is not one step with the creates, so two posts within a few seconds can both pass;
  closing it needs the gateway to refuse the second;
- the **trial writer** (`post/trialwrite.py`, `p2m-runtime trial write`): a trial's posting files written into that
  folder from a write file (`data/trial-write.schema.json`): the selection of its new leaves (`raw/<folder>/
  selection.json` and the `mirror/` of their statements and definition closures), its settings file and plans as given,
  and the new leaves' lines in the leaf registry (`leaves.jsonl`, under its lock), after every check (closure, personal
  data, leaf ids and aliases, the preregistration, the plans and settings against their schemas); the files are held
  byte for byte to committed expected output (`tests/unit/test_runtime_trialwrite.py`;
  `tests/regression/test_trialwrite_records.py` checks a real trial's records locally).
  `p2m-runtime trial sync-ids` is the registry step alone;
- the **budget table** (`budget_table.py`, `p2m-runtime budget-table`, printed by `post --dry-run` too): the minutes and
  rounds each kind of task gets under a scaffold at a trial's settings, made by the runtime's own code, with an
  invariant (no minutes funded for rounds that never run); every running scaffold's table is a committed snapshot
  ([RULES.md, Release
  safety](rules/release-safety.md#release-safety-budget_tablepy-testssnapshotstest_budget_tablepy-testsruntime_scaffold_oraclepy));
- the **outcome simulator** (`simulate.py`, `outcome.py`, `p2m-runtime simulate`): a scaffold's expected proofs and
  GPU-h per 20 moderate-hard leaves at the production caps, with their posterior intervals.
  Each leaf runs through the holes' own stage and each task's own rounds (no model, no Lean, no GPU); only what a model
  would do is drawn from an outcome model fitted on the recorded trials (`data/outcome-model.json`, counts only;
  `tools/fit_outcome_model.py` refits it from the gateway's task list, the round records and the test corpus).
  CI fails a scaffold that is clearly worse than its predecessor (`data/simulate.json`; the rule is in RULES.md, Release
  safety).
  It sees budgets, rounds and stops, not texts, models or queue order;
- the **check** (`check/`, the outline's part of `holes/`): the file scan, the compile and kernel replay, the verdict,
  holes and disproof, and for an outline the extraction, pre-pass, `plausible`, ledger reuse, the gate, salvage and the
  dry assembly.
  Lean is behind one interface (`check.lean.Lean`); the tests answer it from rules (`tests/lean_fake.py`) or from the
  recorded runs, and every recorded v22 round gets its recorded verdict (`tests/regression/test_runtime_check.py`).
- the **holes** (`holes/`): what follows each task, from the hole ledger alone: the step pre-check of an accepted
  outline, the decision per step (try, hold back behind the riskiest, retry, almost done, repair the outline, start
  over), the assembly and its glue repair, the lemma budget, the case cap and the reserve, and the tasks each decision
  creates.
  The gateway, the gateway's task record and Lean are injected (`holes/after.py`, `World`).

- the **stages** (`stages.py`): one task joined end to end (`task.Stages`): the leaf (`leaf.py`), the statement index
  (`statement_index.py`), the Lean environment and its jail (`lean_env.py`, `data/lean-env/`), prepare and the harness's
  session and rounds in the sandbox (`prepare.py`, `runner.py`, the knowledge mount in `data/sandbox/`), our check as
  each round's verdict, the holes after the run, and the records (`leafrow.py`).
  `tests/unit/test_runtime_stages.py` runs one leaf from its outline through its holes and assembly to its submit task,
  with a scripted model, the Lean fake and the gateway fake.

Claims, uploads, submit decisions and releases are held to fixed answers for a set of synthetic cases
(`tests/expected/research-v22/`, `tests/unit/test_runtime_research_v22.py`, with the intended differences named
there).
`tests/unit/test_runtime_gateway_contract.py` holds every request to the gateway's request structs and public answers.

## Prompt texts

`data/prompts/` holds exactly the texts the shipped scaffolds send, under plain names: `first-edit.md`,
`prompt/<part>.md` for the parts of the first prompt, `fix/<part>.md` for the fix message's.
A scaffold's `texts` pin each one by file and sha256, and loading the scaffold fails when a file is missing or changed.
A text is never edited under a scaffold that shipped with it: a later scaffold that changes a text adds a sibling file
(`precheck.v27.md`) and its own declaration pointing at it.
A file no shipped scaffold pins is deleted (a test fails on such a file).
[data/prompts/README.md](../src/prove2me_agent/runtime/data/prompts/README.md) has the steps.

## The running scaffolds

The running scaffolds are v22, v27, v28 and v29, each a file of `data/scaffolds/` that names its base and the keys it
changes (`p2m-runtime scaffold show <name>` prints the resolved declaration).
All are claimed as `p2m-v17`; a plan posts one alone or another as its A/B arm.

| scaffold | base | what it adds |
|---|---|---|
| v22 | the root | the root declaration, unchanged |
| v27 | v22 | the step extraction's source cut and hypothesis carry, the pre-check's patch round (not for moderate leaves) and its definitions, the awake ceiling as a hang guard, the extension, the second try's A/B, the rule log, resume, the depth-first order, the first-step and first-outline stops and the step floors; a step's tries scoped to the trial (`try_scope: trial`) and the earlier trials' outline records (`earlier_outlines`) |
| v28 | v27 | caps counted in completion tokens (`budget_unit`), the texts that state a budget in tokens, the awake backstop halved |
| v29 | v28 | compactions counted in the token cap, a retried round's minutes counted once |

v27's `try_scope: trial`: a leaf's decisions count this trial's tries of a step, so a step an earlier trial failed is
open again on a full first try; proofs, steps shown or claimed false and the free retry stay shared by every trial, and
a resume still reads what the earlier trial's steps did.
Each step with tries set aside writes a `try_scope` rule line.
`earlier_outlines`: an outline's first prompt says what the earlier trials' outline tasks of the leaf recorded (accepted
or not, our check's reasons, the task's notes), newest first, at most 4 tasks and 2,500 characters.

v28's caps keep their numbers, read as budget-minutes of 3,000 completion tokens (round 1 of 110 minutes: 330,000
tokens; a 2.5 GPU-h case cap: 450,000).
A round ends at the end of the step that reaches its token cap; the model's own time still ends a round at 2 x its
budget-minutes and a leaf at 2 x its case cap.
Its model tasks carry the public label `budget_tokens`, their funded cap in tokens.
Its budget table is v27's with a unit line (`p2m-runtime budget-table --settings S --scaffold v28 --against v27` prints
no delta), and it simulates as v27.

v29 counts the summary request opencode sends at a compaction, which no step event reports, in the token watch (read
live from opencode's session database in the sandbox HOME) and in a round's `metered_tokens` (from the session export).
A round the endpoint consumed and the harness ran again records the minutes of its retry only.
Its budget table is v28's.

The rules are in [RULES.md](../RULES.md#runtime), per scaffold in [scaffolds](rules/scaffolds.md).

## After a prove2me key expiry

After a prove2me key expiry: put the new key in place, `key check` both copies (the file and `--ssm`), then `tasks
resubmit --failed-since <the day it expired>` shows the submit tasks it would resubmit and why any is refused; add
`--yes` to create them.
Resubmit reads every attempt of the proof on the queue and the failed ones' evidence in the store (so it needs the
store's configuration too), and refuses while an attempt is queued or running, or reached prove2me or may have; so
running it twice creates nothing the second time.

## The statement index

A task asks the statement index whether its statement is already stated or proved on prove2me, and what it may import
(`runtime/statement_index.py`).
The index is one SQLite file per commit of Formalpedia, prove2me's public Apache-2.0 export, and this package builds it
(`runtime/statement_index_build.py`):

```sh
p2m-runtime statement-index inputs        # the export's repository, branch, environment folder and sparse paths
p2m-runtime statement-index build --src CHECKOUT/envs/0df444a --commit SHA --date YYYY-MM-DD --out DIR
p2m-runtime statement-index digest DIR/index.sqlite   # a content digest: equal for two builds of one export
```

`build` reads a checkout of the export (statements and definitions, no proofs: `inputs` lists the paths), takes about an
hour on one core per half million theorems, needs no Lean, model or harness, and writes `DIR/index.sqlite` and
`DIR/build.json`.
Cloning the export, the schedule and publishing the file to the runners are the operator's.
The builder and the reader compute a statement's keys with the same functions (`runtime/statement_keys.py`), a test
builds an index and looks it up with the reader, and another pins the keys of known statements: a change that would make
a published index stop matching fails there.
The export's two layouts are both read, by the builder and by a task: the flat one (`Theorems/Thm_<slug>.lean`) and the
sharded one (`Theorems/hex_XX/hex_YY/Thm_<slug>.lean`, with module names to match).
A leaf's text and a workspace keep the platform's flat module names, so a statement has the same keys under either
layout and a file fetched from a sharded export is written with flat imports.
The rules are in [RULES.md, The statement index's
builder](rules/statement-index.md#the-statement-indexs-builder-statement_index_buildpy-statement_keyspy).

## Contracts for operators

Two files pass between this package and whoever runs its runners.
Each has a JSON Schema in the package (`runtime/data/`) and commands that read and check it, so an operator's tooling
does not import the package's code or copy its key lists:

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
  release claims).
  It does not open the package's files: comparing `RELEASE-FILES` with what was shipped stays the publisher's check.
- `release eligible` answers, for each task of a gateway task list (`--tasks FILE`, or `-` for standard input; the list
  or the object that holds it under `tasks`), why a runner of the release would not take it, with the release's own
  rule: `{"eligible": N, "tasks": [{"id", "kind", "why"}]}`, `why` null for a task it takes.
  `--claim-kinds` is a lane's `P2M_CLAIM_KINDS`; `--no-model-workers` and `--no-submit-worker` describe a runner without
  them.
  Without a RELEASE.json it uses the installed code's own eligibility.
  It reads only the file's `eligibility`, so it answers for any release that has one.
- The worker reads a lane table with its own checks, not the schema.
  The tests hold the two together over a list of tables: one the worker refuses breaks the schema, and one it reads
  keeps it, except a `format` of `true`, which the worker reads as 1.
- Both schemas allow keys they do not name.
  A new key is added to the schema with the code that writes it (a test compares the two); a key that changes meaning
  gets a new `manifest` or `format` number.
  Check a RELEASE.json with the commands of the release that wrote it: a later release's schema requires the keys added
  since.

## A task on a release of its own

A lane runs one release for every task of its kinds.
A task may instead name the release that runs it, so a new release can be tried, or put to use, on runners that are
already up, without a new lane or a restart:

- **The id.** A release id is opaque: 3 to 63 of `a-z`, `0-9` and `-`.
  This package never parses it; the runners' set-up decides what an id names (today a runner package) and gives each id
  a tree on the host.
  Another kind of artifact needs no new spec version.
- **The poster.** `p2m-runtime post PLAN --release ID` (`p2m-replenish run --release ID`, or `P2M_REPLENISH_RELEASE`,
  passes it on) writes `"release": ID` into every task's spec, makes the spec version 3 (`v`, and `spec` in its pins)
  and gives the task the public label `release`.
  Every later task of the leaf copies all three, and the leaf's submit task records the id (spec and label).
  It changes where a task runs, not what the approval covers.
  Without the option a task is what it was: spec version 2, no label.
  The id is public, so the poster refuses one the gateway would take for a key (a prefix such as `sk-` or `nt-`), in a
  dry run too.
  A replenisher run that finishes a partly posted trial posts the rest with the release the trial's tasks already name
  (or none), whatever it was started with, and says so.
- **The runner.** The set-up unpacks the releases it wants to offer and lists them in a JSON file, `P2M_RELEASES`, which
  it replaces as a whole (a new file moved into place): `{"v": 1, "releases": {"<id>": {"dir": "<the unpacked tree>",
  "commit": "<40 hex>", "sha256": "<64 hex of the archive>"}}}`.
  An entry may instead be `{"refused": "<why>"}`, for a release the set-up could not accept.
  The worker only reads the file, again whenever it changed, so a release can be added while it runs; it fetches and
  verifies nothing itself, and an entry it cannot read is left out.
- **Before the claim.** A worker with a slot gate reads the public task list, and a task's `release` label tells it
  which release the task needs.
  Such a task is runnable only while that release is in the list and usable; its scaffold and kind are then checked
  against that release's `RELEASE.json`, not the lane's.
  A task whose release is not here is passed over without a claim: a claim that is given back counts against the task at
  the gateway.
  With a list configured the worker claims only what the gate picked, by id: when the gate saw nothing queued it does
  not claim by kind, and looks again at its next poll.
- **Usable.** The tree's `RELEASE.json` must load as a lane's `code` does, name the commit the list names, read spec
  version 3, need no newer harness than the runner's, use the Lean environment of the task's lane and the bundle format
  the worker fetches, and its own libraries (`deploy/site`) must be built for the running interpreter: each library's
  own record (`*.dist-info/WHEEL`) is matched by Python version, ABI, machine and, for `manylinux` tags, the C library's
  version; a library without the record is not judged.
  An entry that points at the worker's own tree must name that tree's commit like any other.
- **Not listed yet, or needs a new runner.**
  A release that is not in the list heals when the set-up lists it; its tasks are looked at again at every pass.
  A release that is listed but fails the check above, or that the list marks `refused`, will not become usable on this
  runner: the worker says so once (`RELEASE UNUSABLE: ...`, with the id and the reason), remembers it until it restarts
  and never checks it again.
- **The claim.** The release is resolved again, before the pins are checked.
  The task then runs as on a lane of that release (its children import that tree and its libraries first) with the
  image, statement index and name of the lane of its kind, for as long as the worker has it: its checkpoint, its cleanup
  and a resume after a give-back or a restart included.
  The lane's release never stands in.
  The claim's log line names the id, the commit and the archive's sha256, and the run's record (`provenance.json`, the
  result's provenance) has that release's commit with `release_id` and `archive_sha256`.
  The worker tells each child which release it resolved the task to (`P2M_RELEASE_ID`), and a child gives a task that
  names another release, or one started by a worker that says nothing, back before it reads or starts anything.
  Only a list that changed between the gate's look and the claim gives a claimed task back for its release (passed over
  for ten minutes).
  A claimed task whose label and spec name different releases, or only one of them names one, is a bad task: not run,
  logged, passed over for 12 hours.
- **The submit task** runs on the release of whichever runner's submit worker claims it.
  Its spec stays version 2, and the submit path reads the proof's files and the leaf, never the scaffold's declaration,
  so a proof made under a scaffold the submit worker's release does not know is still submitted.
- **Workers that do not read version 3.** A worker whose release does not read spec version 3 gives such a task back
  at its pin check ("spec version 3 unknown to this release") and passes it over for an hour; it never runs it on its
  lane's release.
  When such a worker has a lane on a release that does read version 3, that release's child refuses the task as above,
  and it is given back.
  So tasks that name a release are posted once the runners' workers read version 3: a release says so with the feature
  `task_release` and `3` in `spec_versions` of its `RELEASE.json`.
  A release without them cannot be named by a task either.
  Tasks that name no release run on every worker.

What a task's release can change is the package's own code and data: scaffolds, prompts, the rounds, the checks' logic.
These still need a new runner: another Lean environment, another sandbox image or statement index (they are the lane's),
a newer harness, another interpreter version or platform than the release's libraries were built for, the worker loop
itself (claims, gates, checkpoints and give-backs are the running worker's), the submit step, a kind no lane of the
runner claims, and spec fields or versions the worker's own release cannot read.

## A task on a model of its own

The runners name one model in every call (`P2M_MODEL`).
A task's spec may name another, `model` (the gateway's model or role name), so a few leaves can run on a new model while
every other task keeps the runners':

- **The plan.** A plan's top-level `model` goes into every task's spec, and every later task of the leaf copies it.
  The plan is posted with `--release ID`: the spec contract accepts `model` only beside `release`, and the poster
  refuses such a plan without the option, because a runtime from before the field would ignore it and run the
  runners' model.
  The release must read the field: its `RELEASE.json` lists the feature `task_model`.
  A worker from this change on gives a task with `model` back at its pin check when the release that would run it lacks
  the feature; an older worker cannot tell, and the poster cannot see what an id names, so naming a release with the
  feature is up to whoever posts.
  A run on an older release is still visible afterwards: its result's provenance has no `model`.
- **The label.** The gateway's public task list shows a task's labels, not its spec, so every model task whose spec
  names a model also gets the public label `model`, the spec's value (`gateway.labels`, the one place both come from);
  a task without a model gets none, and a submit task, which runs no model, gets none either.
  A worker gives back a claimed task whose `model` label names another model than its spec, or a model its spec does
  not name (`worker.label_misses`, as for `release`); a spec's model without the label is a task made by a release from
  before the label, and runs.
  The poster refuses a model the gateway would take for a key (a prefix such as `sk-` or `nt-`).
- **The slot gate.** With a harness whose slot gate counts slots per model (the gateway's `model_slots`), the worker's
  gate counts a task against the slots of the model its label names, and a task without the label against the
  runners' default model: `P2M_MODEL` when it is a role name (`a-z` first, then `a-z`, `0-9`, `_`, `-`; e.g.
  `agent`), else none (every model slot). The capacity an outline's first tasks would meet is counted the same way,
  for the spec's model. With an older harness both count every model slot, as before; the worker passes the new
  arguments only to a harness that takes them.
- **The runtime.** The child takes the spec's model in place of `P2M_MODEL` (`config.task_model`) for everything the
  task asks the model: the probe before round 1, the context it reads from `/v1/models`, every session and fix round,
  the step pre-check, and the records (the result's provenance `model`, the hole records). The choice is made in the
  task's child, so it runs from the task's release; the worker that claims the task only checks the field
  against the task's label (below).
- **The probe waits.** As for the runners' model, the child waits for the model to answer for as long as it takes, and
  holds the task meanwhile: a model no node serves keeps the worker's slot. Post such tasks only while the model is
  served, and with `--kind` when only some runners should take them.
- **The approval.** A trial's plan may not name a model. A paired run may (`lanes.default.paired.models` in the
  trial's settings: arm -> model, an arm 1-5 of `a-z` and `0-9`, a letter first): each model arm is the bench
  `bench-t<N>-<arm>`, runs the control's scaffold and pins on its model, and is posted with its control, the arm on the
  runners' own model, on the same leaves (`post/approval.py`). Post every arm with the same `--release`, so the arms
  differ only in the model: the approval reads the plans, not the option. For example, the settings' default lane
  `"paired": {"control": "v28", "models": {"mu": "new-model"}, "benches": ["bench-t60-v28", "bench-t60-mu"]}` and the
  arm's plan `{"trial": "bench-t60-mu", "scaffold": "v28", "model": "new-model", "paired_with": "t60", ...}`.
- **A control from earlier trials.** A model bench may skip the control arm and compare with the leaves' earlier
  production runs: the pairing names `control_results` (leaf -> the earlier trial `t<M>`, or a list of them) and
  `benches` lists only the model arms, for example
  `"paired": {"control": "v28", "control_results": {"p2m-0a1b2c": "t52", "p2m-3d4e5f": ["t49", "t54"]},
  "models": {"mu": "new-model"}, "benches": ["bench-t60-mu"]}`. Only a model bench may do this: a pairing with a
  candidate scaffold still posts its control beside it, and each named trial must come before trial N. Before anything
  is written the poster checks, from the plans beside the arm's and the gateway's public task list (the list it reads for
  shared leaves), that every leaf of the arm has an entry and every entry is a leaf of the arm, and that each named trial
  has a plan (`plans/t<M>.json` or `plans/t<M>-*.json`) that runs the leaf and names no model, and a finished task of
  the leaf on the control scaffold, none of them still open. A missing result refuses the post; a dry run says so in a
  note. The arm is a bench like any other: submit off, its own ledger, the still-open exemption.

## A task on either model

A runner may let a task whose spec names no model run on any of several interchangeable roles:
`P2M_MODEL_EITHER=agent,agent-muse` (two or more role names; unset, it is off and nothing above changes).
The child chooses at the task's first start, after its checkpoint is restored and before any model call or child task
(`runtime/model_pick.py`):

- **The choice.** The role of the list with the most free slots in the gateway's `/v1/stats` `model_slots` (slots minus
  busy); a tie, or stats that cannot be read, the first role listed. One function reads the counts, so the harness's
  own per-model count can take its place.
- **Kept.** The choice is written to `model-pick.json` in the task's evidence folder (every checkpoint and evidence
  sync carries it) and, write-once, to the store's `ckpt/<trial>/<task>/model-pick.json`, so a task given back before
  its first checkpoint reads the same role on another runner; of two writers the first stands. A resumed task reads it
  back and never chooses again, also on a runner without the setting. A store that cannot read or keep the choice
  gives the task back (as a failed checkpoint restore does) rather than risk a second choice.
- **The leaf's later tasks.** The run's spec names the role as `model`, with `model_chosen: true` (the contract accepts
  such a `model` without `release`). Each child's spec is its parent's, so every fix round, hole, rest and assembly
  repair of the leaf names the same role, in its spec and its public `model` label, and the slot gate counts it there.
  A worker whose release lacks the feature `task_model` gives those tasks back, as for any spec that names a model.
- **The records.** The result's provenance has `model` (the role) and `model_chosen`; the hole records have the role;
  `model-pick.json` has the choice and the free slots it was made on, a line per start with the model the gateway
  served (the engine's answer to the probe) and a line per round with the role its calls named. The gateway does not
  say which node served a call; its usage log has node and model per request with the task id each request named
  (`X-Aisathome-Task`), so a round joins it by the task id and the round's times.

## Switching the boot release

A runner's workers start from one release, the boot release.
The runner's set-up may switch it while they run and tell them so in a file, `P2M_BOOT_RELEASE`, which it replaces as a
whole: `{"v": 1, "desired": "<release id>", "commit": "<40 hex of the release now current>", "dir": "<its tree>",
"state": "current" | "refused", "reason": "<why, when refused>", "at": "<UTC time>"}`.
A release says its workers read the file with the feature `boot_switch` in its `RELEASE.json`.

- **When.** A worker looks at the file in its loop, before it would resume or claim anything, and only when it holds no
  task (its `held/` folder is empty) and no child of its own runs (the submit worker's reconcile included).
  A held task is resumed first, on the tree that claimed it, so a worker never leaves one behind for another release.
  The look is one small read; the file is parsed, and a refusal logged, only when its bytes changed.
- **What.** When the file says `current` with a commit other than the worker's own release's, the worker logs one line
  (`BOOT RELEASE CHANGED`), claims nothing more and exits with status 75.
  The runner's unit restarts it on that status, from the release now current.
  A missing or unreadable file, `refused`, an unknown format, the same commit, or a worker that does not run from a
  packaged release (no `RELEASE.json` beside its code, e.g. a checkout): it carries on.
  The submit worker does the same.
- **At most once per target.** Before it exits, the worker notes `{"target", "from"}` in `queue/<name>/boot-exit.json`.
  If it comes back on the same commit with the file still naming the same target (the restart did not start the new
  tree), it logs `BOOT RELEASE NOT TAKEN` once and carries on, claiming, on its own release, instead of exiting in a
  loop. A later switch to another commit is acted on again.
- **Status.** At start each worker writes `queue/<name>/release.json` under `P2M_WORK`, moved into place whole:
  `{"v": 1, "commit": "<its release's commit>", "pid": <its process>, "started": "<UTC time>", "submit": <bool>}`.
