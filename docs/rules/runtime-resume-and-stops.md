<!-- SPDX-License-Identifier: Apache-2.0 -->
# Runtime rules: resuming a leaf, and the stop rules

Part of the [rules](../../RULES.md), which list every area's file.

## Resuming a retried leaf (`resume`, `holes/resume.py`)

From v27: v22 declares `resume` null, so none of this section runs there.

- resume from the ledger (`resume`, `holes/resume.py`): a leaf's first outline starts from the earlier trial's outline
  with the most steps a model proved.
  With at least `min_proved` of them, no false step and the same statement and environment it is **adopted**: no failed
  step, no model (the stored text first passes the pre-compile scan a model's outline meets, then it is extracted again
  under this trial, the dry assembly included, and its open steps start; a refusal by either falls back to a fresh
  outline); failed steps, a **repair** of it (the failed steps replaced, the proved ones kept with their proofs).
  Else a **fresh** outline, told which steps failed and why (each one's notes and Lean's first errors, or why it is
  false).
  Every outline carries what earlier trials found (`carry`).
  The leaf (`v24_resume`, a field name kept from the scaffold that first had it), its manifest (`resume`,
  `statement_sha256`) and the rule line `resume` record what was adopted

  Why: a retried leaf that starts from nothing pays again for the steps it proved; one told nothing repeats the step
  that failed

- a failed step's try keeps Lean's first errors (`resume.errors_max` characters)

  Why: the next trial's outline is told why the step failed, not only that it did

- an earlier trial's proof of a step counts as progress for the extension (`budget.task_proved`)

  Why: an adopted outline's proved steps are this leaf's progress

## Stop rules for moderate-hard leaves (`first_step_stop`, `step_floors`, `first_outline_stop`)

From v27: v22 declares the three keys of this section off.
Each rule acts on a moderate-hard leaf only (the spec's `rubric_class`; never a probe); an easy or moderate leaf runs as
without them.
On the recorded tasks they keep every recorded proof and end only leaves that failed
(`tests/regression/test_runtime_after.py`).

- rule E, the first-step stop (`first_step_stop`, `decide.first_step_rule`): when the leaf's first step of the trial (a
  hole or the in-place task) failed its first try, with no step proved by a task of this trial, any decision that starts
  new work (a second try, an A/B arm, a plan or in-place repair, a disproof, a new outline) becomes the leaf's end
  (`first_step_failed`); a decision that starts nothing (wait, done) stays

  Why: the recorded moderate-hard leaves whose first step failed its full first try were, but for the cases below, never
  proved by the work after it

- except: a step shown false, claimed false or said false in its notes (`said_false`, claims counted; for the in-place
  task its NOTES.md's head, kept in its try), with at least `falsity_min` (30) free minutes, gets one plan repair with
  the step in `false` (the in-place task: a new outline); after it the leaf's decisions are as without the rule

  Why: the two recorded leaves proved after a failed first step were proved by that repair

- except: a try whose round 1 had under `fair_min` (45) minutes, or that the awake ceiling cut under `ceiling_min` (5)
  model minutes, keeps its second try; with another task of the leaf running (or the reserve unknown), the decision
  waits for it; a sibling whose end the ledger holds is not waited for (the reserve was listed before this task recorded
  its own)

  Why: a short or cut first try is no evidence the step cannot be proved; a running sibling may still prove a step

- first step only: the rule reads the first scored step try of the trial (an end our check or the infrastructure failed
  is none), and an in-place task that closed its gaps counts as a proved step; a later step, a second try and a repair
  outline's own steps decide as without the rule.
  Each firing writes a `first_step` rule line (what it would do, why, the try's round 1, model minutes, errors and holes
  left, the cap it hit, the falsity signal, a counterexample, the pre-check's verdict, the free minutes)

  Why: a repair outline's step that failed was followed by the leaf's proof in the recording

- step floors (`step_floors`, `budget.clamp`): when the plan's fix rounds would leave a step's round 1 at least the task
  minimum but under the floor (60 minutes for the leaf's first step, 30 for a later one), round 1 gets the floor and
  keeps only the fix rounds that still fit, taking what is left; in a decision that funds several steps, only the first
  is the first step; every other cut is as without the floors

  Why: without the floors, at 76 free minutes round 1 got 16 minutes and three fix rounds, at 74 all 74: with them round
  1 only ever goes up, and no funded minute is idle

- first-outline stop (`first_outline_stop`): no new outline starts once the leaf's outlines of this trial used 60 model
  minutes and none was accepted; read at an outline's end, never cutting one that runs

  Why: an outline that has not come in an hour rarely comes; the recorded second outline accepted after a first that
  ended at 51 minutes is kept
