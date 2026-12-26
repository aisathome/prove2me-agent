<!-- SPDX-License-Identifier: Apache-2.0 -->
# Runtime rules: the leaf's decisions

Part of the [rules](../../RULES.md), which list every area's file.

## The leaf's decisions (`holes/after.py`, `holes/decide.py`, `holes/precheck.py`, `holes/budget.py`, `holes/assemble.py`)

- each accepted outline gets one short model call judging its steps (`step_precheck`: 6,144 tokens with 3,072 thinking,
  600 s, at most 12 steps); only the order of its first tasks changes

  Why: the step most likely to fail runs first, so a failing outline is found early; no step is dropped on a guess

- the riskiest step first while the slots are full; with free slots, every step at once

  Why: holding steps back only saves when they would wait anyway

- a failed or false step: the next outline repairs the outline, up to `plan_repair.depth` (2) repairs in a row and
  `plan_repair.max` (2) per leaf

  Why: an outline with proved steps is worth repairing; leaves that needed more repairs than that did not prove

- every outline after the first is offered the leaf's proved steps (up to `offer_proved.max`, 12), its false steps with
  their evidence and the reports of the others

  Why: a proved lemma is reusable work, and a false one must not come back

- one more try of a failed step when at most `almost_done.gaps` (2) gaps are left

  Why: a leaf that close is the cheapest to finish

- the lemma budget: a leaf stops after `lemma_budget.outlines` (2) accepted outlines in a row with no step proved by a
  model, or `lemma_budget.hours` (4) GPU-hours since its last proved step

  Why: one stopping rule over repairs and retries, so a leaf that is not moving does not keep the runners

- each new task's minute cap is at most what the leaf's case cap leaves after its recorded minutes and its live
  siblings' caps; a task the reserve cannot give `reserve_caps.min_task_min` (15) waits

  Why: a leaf's total must not pass its case cap, whatever runs in parallel

- the live siblings are read leased, queued, leased again, so one that is claimed or gives its lease back meanwhile is
  still counted (research v22 read queued, then leased: an intended difference)

  Why: a sibling missed by both reads would have its cap given out twice

- a task whose caps the reserve cut keeps the plan's caps in `leaf_caps`, and its children start from those (research
  v22 passed the cut caps on: an intended difference)

  Why: the cut is what the budget held at that moment; a child gets what the budget holds when it is made

- every step proved but the assembly fails on Lean errors: a short glue-only task on the assembled file,
  `asm_repair.steps` (30) and `.minutes` (30), at most `asm_repair.tries` (2)

  Why: the parts are proved; what fails is usually the glue between them

- a glue task may answer `RESTATE: step <n>: why` in its NOTES.md: that step goes back alone as a repair outline

  Why: a statement that cannot be glued is a step to rewrite, not a glue error

- a failed assembly runs again only when the assembled text changed (at most 2 assemblies per outline)

  Why: the same check is never run twice on the same text

- a step our check could not judge (`check_error`), or a round the gateway consumed (`infra`), is a free retry once; the
  files our check judged are kept with it.
  The in-place task's free retry is not added when the decision asked for it already or ended the leaf (research v22
  added it whatever the decision: an intended difference)

  Why: infrastructure is not the model's failure; a retry is funded once, and a leaf that ended stays ended

- a leaf proved (or disproved) by an outline or in-place task ends there; the open tasks of all its outlines are
  cancelled, a newer outline's too, and an outline that ends after the leaf's result starts nothing (research v22
  cancelled up to the proving task's outline only: an intended difference)

  Why: nothing that follows can add to a proof

- the ledger's write-once objects (a step's statement and first proof, an outline's manifest, an assembly attempt, the
  leaf's result) are written in one atomic store call: S3's conditional put (`If-None-Match: *`), a folder's exclusive
  create.
  Of tasks writing one object at once, exactly one writes it; the others read it back and follow it (research v22
  checks, then writes: an intended difference)

  Why: a check-then-write lets two tasks both report a result after another task has acted on the first

- an outline's manifest is written once; a resumed outline task whose manifest is there already starts its first tasks
  from that one (research v22 used the one it had just made: an intended difference)

  Why: every decision of the leaf must read the same outline and pre-check order

- a task a decision makes is created with a fixed id; a create the gateway cannot take now (unreachable, 429, 5xx) is
  tried again for about 6.5 minutes, and one that never lands is named in the task's record (`create_failed`) (research
  v22 tried once: an intended difference)

  Why: the task may be the leaf's only next step, and no later decision would make it

- a statement's pinned platform imports (`platform_imports`) travel with its holes and are never dropped from an
  assembly

  Why: the statement needs them; the index's imports may be pruned, the statement's may not

- From v27 (off in v22): lemma steps start beside the in-place task instead of behind it (`lemmas_beside_inplace`)

  Why: a lemma never needs the in-place task's result to start

- From v27 (off in v22): a step the pre-check rates `false` or `doubtful` goes back to the outline as a patch round with
  the pre-check's reason, once (`precheck_patch`); under v27's class rule a moderate leaf's steps are not sent back
  ([scaffolds](scaffolds.md))

  Why: the pre-check finds false steps; reordering them only lets them fail first

- From v27 (off in v22): past the leaf's case cap, up to `extension.total_gpu_h` (3.5) in all for the newest outline's
  open steps only, when exactly one step is open, at least `proved_frac` of the steps are proved, or the riskiest step
  is proved; never for a new outline (`extension`).
  Only a step this trial's hole or in-place task proved counts as proved; a step the outline's pre-pass closed (or a
  reused proof) is neither proved nor open, so no extension holds at an outline's end.
  The lemmas arm A cuts a step into count as that one step

  Why: a leaf that close is the cheapest to finish; a blanket cap raise funds leaves that are not moving.
  A step the pre-pass closed costs no task and says nothing about how hard the rest is.
  The cut is the same step's second try: the extension that funded it funds its lemmas

- From v27 (off in v22): a step's second try is chosen by a seeded coin per step (`second_try`): arm A, a short repair
  outline that cuts the step into smaller lemmas with the first try's notes; arm B, a fresh task that starts from the
  first try's last file and notes; both capped at `second_try.minutes` (15), arm A without a pre-check; arm B pins the
  try it continues (`seed_from`).
  The other arm runs, recorded as forced, when the coin's cannot (A: no room for a repair, another step's split repair
  pending, or a step an accepted repair kept; B: the first try kept no file); with neither, a plain retry

  Why: a blank second try repeats the first; the coin makes the two arms comparable across trials

- From v27 (off in v22): a first outline that took under `depth_gate.minutes` (13) with at most `max_lemmas` (2) lemmas
  is logged (`depth_gate`, measurement only)

  Why: shallow outlines may predict failure; measured before any rule acts on it

- From v27 (off in v22): depth-first (`depth_first`, `tasks.child_order`): a leaf's follow-up tasks are created at its
  trial's band

  Why: a started leaf otherwise queues behind the whole trial

## The rule log (`rule_log`, `holes/rules.py`)

From v27 (off in v22): every rule that fires writes one JSON line under `holes/leaves/<trial>/<leaf>/rules/`
(`rule_log`, `holes/rules.py`): rule, task, step, inputs, outcome; each leaf's end writes a `leaf_stop` line with why it
stopped.
