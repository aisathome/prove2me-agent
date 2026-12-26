<!-- SPDX-License-Identifier: Apache-2.0 -->
# Runtime rules: release safety and messages

Part of the [rules](../../RULES.md), which list every area's file.

## Release safety (`budget_table.py`, `tests/snapshots/test_budget_table.py`, `tests/runtime_scaffold_oracle.py`)

A scaffold decides what a task reads and what time and rounds it gets.
The texts have their snapshots; these rules give the time and rounds the same review.

- the budget table (`p2m-runtime budget-table`, `budget_table.py`) is made by the runtime's own code at a trial's
  settings (the plan's round 1 and fix rounds, the lane's case cap): for each kind of task (the first outline, the
  riskiest step, the other steps, the in-place task alone and beside lemma steps, the second try, the repair outline,
  the assembly repair, the assembly) at several levels of the leaf's free budget, the minutes funded, round 1's minutes
  (its wall cap), the rounds after it and when they run, the most minutes those rounds can use, and the funded minutes
  they never can (`idle`).
  Each task comes from the leaf's own decision and its gates: a task the runtime would not create (a stop) is a row that
  says the leaf ends

  Why: a budget rule is read in its effect on a task, at the numbers a trial runs, not at a unit test's

- every registered scaffold's table at the production settings (`examples/settings.json`, moderate-hard lane) is a
  committed snapshot; `post --dry-run` prints the table of each scaffold and caps a plan runs

  Why: a change to a budget, round or stop rule shows in review as the minutes a task now gets

- an invariant holds for every running scaffold (`tests/unit/test_runtime_budget_table.py`): no minutes funded for
  rounds the task's round plan never runs

  Why: minutes kept for rounds that never run are taken from the leaf's budget and buy nothing

- every running scaffold decides the recorded tasks as the committed digests say
  (`tests/expected/runtime-after-decisions.json`, `tests/expected/runtime-rounds.json`); a later scaffold's tasks funded
  otherwise than the scaffold before it, in their caps, their reserve or the rounds they give, are in a committed report
  (`tests/expected/runtime-budget-<from>-<to>.txt`), not explained away

  Why: a change that moves a running scaffold's decisions shows in review, task by task, instead of being counted as
  explained

- no recorded proving task may go uncreated where the scaffold before created it, or get fewer usable minutes, a shorter
  round 1 or fewer rounds than its proof used (`proof_losses`), and no new stop may end the path of a recorded leaf
  proved by its assembly or by a task of its own (`new_stops`)

  Why: a recorded proof is the evidence a step can be proved in that budget; a rule that would have lost it loses proofs

- every scaffold with a predecessor (its base; one written against the root is a baseline, with its reason in
  `data/simulate.json`) is simulated on moderate-hard leaves at the production caps (`simulate.py`, `p2m-runtime
  simulate`, `tests/unit/test_runtime_simulate.py`): each leaf runs through the holes' own stage (`holes.after`: the
  decisions, stops, gates and reserve) with each task's own round plan and fix-round rule, and only what a model would
  do is drawn, from an outcome model fitted on the recorded trials (`data/outcome-model.json`, counts only, refitted by
  `tools/fit_outcome_model.py`): whether a round proves at the minutes it has, by step position and leaf class, how a
  failed round ended, whether a fix round rescues it, the outline's acceptance and steps.
  It fails when the posterior probability that the scaffold is worse than its predecessor by 10 % or more, in proofs per
  GPU-h or in proofs per leaf, is above 0.9 (the same posterior draws and random numbers for both); a failing verdict
  stands only with a reasoned override in `simulate.json`

  Why: the budget table shows the minutes a task gets, not what they buy; the recorded rates (first steps at 40 minutes
  or less proved 1 in 6, fix rounds after a compile error 1 in 2) show that a shorter round 1 or fewer fix rounds loses
  first tries.
  The simulator cannot see a text or a model change: those still need a trial

## Messages (`prompts.py`, `data/prompts/`)

- every message is rendered from its templates with exactly their fields, and carries the id its scaffold gives that
  kind (`messages`)

  Why: the record of a session says which text the model read

- every message kind of every role has a committed snapshot (`tests/snapshots/__snapshots__/test_runtime_prompts/`)

  Why: a change to a text shows in review as the words the model will read

- v22's prompts are byte-identical to the texts its recorded tasks in the test corpus read
  (`tests/regression/test_runtime_v22.py`)

  Why: a scaffold runs the experiment it was measured with; an intended change is a new text in a new scaffold

- the prompts say that a recursive helper must be `noncomputable def`, and that `omega` and `decide` need no import

  Why: our kernel replay refuses a compiled `_unsafe_rec` and imports outside its roots; a refusal at the check costs a
  round
