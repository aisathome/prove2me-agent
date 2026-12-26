<!-- SPDX-License-Identifier: Apache-2.0 -->
# Runtime rules: posting a trial

Part of the [rules](../../RULES.md), which list every area's file.

## Posting a trial (`post/`)

- a plan is posted only when the trial's settings file (`trials/tN.json`, or the selection's own settings
  file) carries an approval line (`approved`) and the plan is made from it: the plan's settings as the file's
  `plan`, its scaffold, case cap and pins the default lane's (or a split's arm's, its blocks marked with the arm) or the
  moderate-hard leaves'; no block or lane entry may set an approved setting to another value, and a block's own case cap
  may only be tighter; a trial numbered below 21 (which has no settings file) and any bench but a paired run's (next
  row) are refused

  Why: what runs is what was approved; a plan made before the settings changed would run something else under the same
  approval

- a paired run's bench `bench-t<N>-<scaffold>` (`paired_with` t<N>) is posted under trial N's settings file when it is
  approved and its default lane names a pairing of benches (`lanes.default.paired`: `control` the lane's scaffold; the
  candidate arms as `candidate`, one scaffold, or `candidates`, a list of one or more, exactly one of the two, each
  another scaffold this runtime runs and none twice; `benches` exactly the arms' ids, bench-t<N>-<control> and
  bench-t<N>-<each candidate>); each arm's plan is the trial's `plan` settings with `submit` "off", its own ledger
  (`ledger_isolate`), its arm's scaffold and pins (the lane's, or the candidate scaffold's own), the lane's case cap as
  written (a scaffold with a token budget reads it in its budget-minutes), no setting of its own (in a block neither: a
  block names its leaves, their place and a tighter cap) and no calibration block, and its blocks are those of every
  other arm's plan, each of which must be beside it (`plans/<other bench>.json`) and pass the same check; N is at most
  999 (the band).
  Its tasks take trial N's band, so all arms' tasks of a leaf share an order

  Why: the approval of the trial is the approval of every arm it names; the same leaves in the same orders, interleaved
  in the claim order, are what makes the arms comparable, and no arm reads another's or any trial's proofs

- a bench's plan (trial `bench...`) or one with `ledger_isolate` never has `submit` "auto"

  Why: a bench's proofs are a measurement in a ledger of its own; one worth submitting is submitted by hand

- a plan must validate against `data/plan.schema.json` (unknown keys refused, `_` keys are notes), name a scaffold this
  runtime runs, and each block a selection and leaves the leaf registry knows

  Why: a setting the poster does not read would be silently dropped; a leaf without its registered id would get another
  task id

- a leaf's first task is `<trial>-<leaf id>-s1`, claimed as its scaffold's `claim_kind`; a trial t<N>'s tasks take the
  orders N × 1000 + 1 + the block's order

  Why: the same plan always gives the same ids, so a repeat post finds its tasks ("exists") instead of making new ones;
  a new trial's tasks are claimed after every earlier trial's

- round 1 and the fix rounds come from the plan (block, then the plan's `lanes` entry, then the plan), else from the
  scaffold's `post` block; the index is on unless both the plan and `post.index` leave it off, and then the plan must
  pin the statement index export the scaffold runs on (`post.statement_index`)

  Why: the caps and the index a task runs with are frozen at posting, and a pin no runner of the scaffold can meet would
  only be given back

- a case-capped leaf's first outline is cut to the budget: its caps plus the step pre-check's timeout within the cap,
  the fix round dropped when round 1 would get under `reserve_caps.min_task_min`; `reserve_min` records the cap

  Why: the reserve would refuse to fund more than the cap; posting a task it cannot fund wastes a claim

- the cut is the runtime's own (`holes.budget.clamp`), so the poster and the runtime cut a task alike; with
  `post.cut_keeps_plan_caps` on, it keeps the plan's caps in `leaf_caps`, and the outline's children start from those;
  off (v22 to v29), they start from the cut caps; the first outline's own caps are the same either way

  Why: a child of a cut outline would otherwise inherit the cut, and at a 2.0 GPU-h cap a step task loses round-1
  minutes it would have had as the child of an uncut outline

- a leaf whose first prompt or definitions the gateway would take for personal data is left out (unless `--allow-pii`),
  and a selection that holds such a leaf is not published while another of its leaves is posted

  Why: the gateway sends such a session to trusted nodes only, and the runners have none; a bundle carries its whole
  selection to every runner

- a plan's A/B (`ab`: another scaffold, a seed, `strata`) splits its leaves but the calibration lane's between its
  scaffold (arm `main`) and the other (arm `ab`): within each stratum (e.g. new or retried, earlier progress, closure)
  in the order of a seeded hash, the arms in turn, so they differ by at most one leaf in each stratum and in all; an
  `ab` leaf gets the other scaffold's pins and caps, and every task of a leaf records its arm (`ab` in the spec).
  The A/B must be the lane's approved one (`lanes.<lane>.ab.scaffold`; a split's candidate-arm plan is the default
  lane's), and a lane with one gets no plan without it

  Why: a comparison of two scaffolds within one trial, on leaves drawn alike; the split is part of what was approved,
  and the same plan always gives the same split

- under a scaffold whose caps count tokens (v28+), every model task gets the public label `budget_tokens`: its funded
  cap (round 1, the fix rounds that fit in its reserve, an outline's pre-check) in completion tokens, set at creation
  and again when the leaf's reserve cuts a child's caps (`budget_label.py`); v22 and v27 tasks get none, and a refusal
  states a case cap in GPU-h with its tokens beside it

  Why: a public view sets the task's live completion tokens against its cap; the value depends on the spec alone, so a
  repeated create carries the same labels

- every task's spec passes `spec.check` before anything is sent; one failure posts nothing

  Why: a poster can never queue a task the runners would refuse

- a leaf that another open trial holds (a trial with a queued or leased task of a leaf, by the `trial` and `leaf`
  labels of the gateway's public task list; `p2m-submit` tasks are no leaf's) refuses the whole post, dry run included,
  before anything is written; the plan's own trial, trials with no open task and the plan's calibration leaf are
  exempt, and `--allow-shared-leaves` posts them anyway for a paired design, with a note for each

  Why: a leaf runs in one trial at a time; in two running trials it takes compute twice and counts in both, while the
  first trial's failure is not final yet. Refusing only part of a plan would leave a trial with holes.
  Known gap: two posts within the list's few seconds of caching can both pass; closing it needs the gateway

- each selection the tasks use goes to the store as a trial bundle (id = sha256 of the tar; the manifest written last,
  never rewritten) before the tasks

  Why: a runner fetches the leaf's files by hash, so it runs the selection the task was posted with

- the statement index is not read at posting: the worker that claims a leaf's first task gates it

  Why: the poster needs no index, and the gate runs with the export the task pins

- after the tasks, the trial's campaign is put running with their leaves (merged onto the items it has; a plan's
  `campaign_part` adds a part), and its priority class set to `trial` unless an operator set one; a failure there is
  logged and never fails the post

  Why: the public page follows the queue, but the tasks are the record

## Writing a trial's posting files (`post/trialwrite.py`, `post/registry.py`)

- everything is built and checked before the first file is written; one failure writes nothing

  Why: a half-written trial (a selection without its registry lines, a plan naming leaves no selection holds) cannot be
  posted and is easy to post wrongly

- a leaf's definition closure must resolve, with no `sorry`, `opaque` or `axiom` and at most the selection's
  `rules.max_closure` modules (4 when the rules do not say), and no text a task will carry may trip the personal-data
  filter

  Why: the same rules as the selection's; such a leaf could not be proved or would be routed to trusted nodes only

- a leaf's id is `p2m-` and the first 6 hex of its theorem's id, 8 when those 6 are already another theorem's; an id in
  the registry never changes, and the registry is only appended to, under `leaves.jsonl.lock`

  Why: plans, task ids and the hole ledger name leaves by id for good; two writers must not interleave

- a new leaf's alias is `N` and the number after the registry's largest; a write again for the same leaves keeps their
  aliases and adds no registry line

  Why: the dry run before the approval and the approved write give the same files; an alias names one theorem in its
  selection

- the preregistration must hold: every new leaf in a lane its reading allows (default: easy or moderate; hard:
  moderate-hard or hard), no lane over the write file's cap, one calibration leaf at most, every leaf on the runners'
  Mathlib revision (the package's own Lean project)

  Why: the selection record is what was registered before any result; a leaf off the runners' environment cannot be
  checked there

- the plans must validate as plans and the settings file as a settings file with the write file's approval line; each
  plan block's leaves must be the new selection's or already registered in the block's selection

  Why: `p2m-runtime post` would refuse them later, after the registry was written

- a selection folder that holds other leaves is never replaced

  Why: a posted trial's record is not overwritten by another trial's write

- a row that is not public is refused; a selection folder is built beside the old one and renamed into its place, and
  each document is written to a new file and renamed over the old one

  Why: a selection goes whole to every runner in its bundle; a failed or interrupted write leaves the old files, never a
  part of the new ones
