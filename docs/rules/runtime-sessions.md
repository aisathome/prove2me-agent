<!-- SPDX-License-Identifier: Apache-2.0 -->
# Runtime rules: sessions, tasks and rounds

Part of the [rules](../../RULES.md), which list every area's file.

## Every model session (`session.py`, `watches.py`)

- round 1 runs at the spec's `caps.steps` and `caps.minutes` (110 and 110 in the default lane)

  Why: one long round gives a model room to build a proof; the caps bound what a try costs

- `model_options`: medium reasoning effort and the model card's sampling

  Why: the settings the model is meant to run with; the chat template's default effort is not

- the thinking budget is the node's own unless the spec's `thinking_budget` sets one

  Why: a plan can compare budgets without a new scaffold

- opencode 2.4.x only, compaction keeping `opencode.keep_tokens` (15,000) tokens

  Why: the session's context handling is part of the experiment; another version changes what the model sees after a
  compaction

- no write to the solution file by step `session.first_edit_step` (8): the first-edit nudge

  Why: a model that only reads and plans uses its round without leaving anything our check can judge

- a hole or in-place round with no `sorry` closed in `session.progress_steps` (20) steps: the progress nudge

  Why: proved parts close their first gap early; a round that has closed none by then has most of its steps left to
  change course

- the same tool call repeated: the loop message (the harness's guard)

  Why: a model in a loop spends the round without new information

- the same file read `reread_nudge.repeats` (3) times with no edit between: the re-read nudge

  Why: rereading a file the model already has is a loop the tool-call guard does not see

- a hole or in-place round whose context falls by `drop_switch.fall` (25 %) after at least `drop_switch.min_tokens`
  (60,000): the drop-switch message (write the state down, split the step)

  Why: after a compaction the model has lost its working state; writing it down keeps the round useful

- a preempted model request is a pause, up to `preempt_pause.wait_cap_min` (120) minutes per round; then the task is
  checkpointed and given back

  Why: a shared gateway preempts requests under load; that is not the model failing, and the task can resume elsewhere

- a resumed session gets the resume text, which says whether a machine stop or a model-gateway error interrupted it

  Why: the model must know its work is still in the files and why it stopped

- the sandbox resolves code hosts and prove2me's own site (`prove2.me`, `www.prove2.me`, and the `prove2me.com`
  names) to nothing (`session.SINKHOLE`)

  Why: the model must not look up a submitted proof; the sandbox's only way out is the forwarder to the model gateway,
  so this is defence in depth

- the model's own `p2m-check` may build its file without Lake's walk over Mathlib (`P2M_CHECK_DIRECT`, unset: as
  `P2M_LEAN_DIRECT`; the knowledge mount's `bin/p2m-build`, `lib/p2m_direct.py`), only where that is known to give `lake
  build`'s log and files: a plain header, the task's own files as its base commit has them, every import built, nothing
  with `error` in Lake's lines before Lean's own.
  Anything else is `lake build`.
  As Lake does, it replays the log of a build that passed while the file and its outputs are unchanged, and keeps
  nothing of a failed one.
  Lean runs under `lake env`, so it holds a build slot as any `lake` call does

  Why: most of a build's CPU time is Lake finding ~8,700 modules up to date; the lines the model reads must not depend
  on the switch (`tests/unit/test_knowledge_direct.py` runs the script both ways on the recorded builds), so the mount
  keeps its name and a task's `p2m_check_sha256` tells the scripts apart

- the awake ceiling (`active_ceiling`, `session.awake_ceiling`): v22: the harness's ceiling on awake time is 3 x the
  round's time cap (`factor` 3), queue wait included.
  v27+: the queue wait before each step's first chunk is left out (`exclude_queue`), so the time cap, which counts the
  session's step time (model and tools), binds first and queue wait never ends a round; the harness's raw awake ceiling
  is only a hang guard, `backstop` x the cap: 8 in v27, 4 in v28 and v29 (the same 8 x the budget-minutes, on top of
  their 2 x time backstop)

  Why: most of a task's wall time is the model queue at trial load; a ceiling that counts the queue cuts rounds with
  most of their minutes unused

## The outline task (`watches.py`, `session.py`, `check/outline.py`)

- `PLAN.md` first, by step `outline.plan_step` (8): the plan nudge

  Why: an outline written without a plan tends to restate the theorem as one step

- until the solution file is first written, the write nudge again every `write_nudge.every` (4) steps

  Why: most outline time went into reading before the first write; a file that compiles is what the task is for

- `write_nudge.churn.turns` (2) turns in a row of at least `write_nudge.churn.tokens` (8,000) completion tokens that
  only read: a firm write-now message, at most `write_nudge.churn.max` (4) times

  Why: long thinking turns that change nothing are the most expensive way to not write; messages only, nothing is cut

- round 1 ends at the first `p2m-check` that passes as an outline (builds, refused only for `sorry`, within the limits)

  Why: once the outline is valid, more outline time proves nothing; the steps are other tasks' work

- when round 1 ends there and the model wrote no `NOTES.md`, the scaffold writes a short report (never over the model's
  own)

  Why: the next tasks and the summaries read the report; the model had no turn left to write it

- `solution` at most `outline.main_max_lines` (60) lines, a helper at most `outline.helper_max_lines` (3), the file at
  most `outline.max_lines` (300), at most `outline.max_holes` (12) holes

  Why: an outline is a plan, not a proof: long bodies are proofs in disguise, and too many holes cost more tasks than
  the leaf is worth

- an outline that does not compile has its failing proofs replaced by `sorry`, up to `outline.salvage_tries` (3) times

  Why: a nearly right outline is worth keeping; the replaced proofs become holes

- refused: an outline whose salvage replaced `solution`'s whole proof, whose step restates the theorem, with `sorry` in
  a definition, or that re-proposes a step shown false

  Why: each is an outline that cannot lead to a proof, and refusing it in its round is cheaper than failing after its
  holes ran

- an outline proved outright (no `sorry`) ends the leaf

  Why: there is nothing left to split

- v27+ (off in v22): each lemma must restate every leaf hypothesis on its variables, and every `set ... with`
  equation it depends on; one that drops one sends the outline back for one fix round naming them (`hyp_carry`, once per
  outline task).
  A text sent back and resubmitted unchanged in a later round, and any text in the task's last round, is accepted
  instead, with a rule line

  Why: most false steps were true lemmas with a hypothesis dropped; a fix round costs minutes, a false step costs a
  task.
  The rule flags some true lemmas too: a model that keeps its statements after the fix message, or has no round left,
  keeps its outline instead of losing the task

## Hole and in-place tasks (`watches.py`, `rounds.py`)

- one gap at a time in the solution file; `Scratch.lean` only for questions

  Why: work in a scratch file counts for nothing at the check

- a model that thinks its step false writes `FALSE:` and why in `NOTES.md` at once

  Why: the next outline needs the reason, and a false step cannot be proved however long the try runs

- a structured false claim (with a negation file) gets `false_exit.steps` (25) steps and `false_exit.minutes` (20) more
  for the disproof to check, then the session ends; a hedged claim does not count

  Why: a claim with a counterexample usually comes early; the rest of the round would be spent on a step the model
  believes false.
  The claim never marks the step false: only our check does

- the false-claim exit once per statement

  Why: a statement claimed false before needs a full try, not a second quick exit

- a hole try refused with `sorry` left gets a short disproof attempt of `disproof_after_refusal.steps` (40) and
  `.minutes` (40) before a second try

  Why: refused holes are often false; finding that after a second full try costs a whole round

- a hole statement with universe variables gets the `ULift` hint

  Why: a counterexample in `Type` must be lifted, and a new type in the negation file is refused by our check

- v27+ (off in v22): a hole task's `FALSE:` claim is read anywhere in NOTES.md (a `Verdict: FALSE` line, a bold
  `**FALSE**`), not only on its first line (`false_claim_notes`)

  Why: a compaction rewrites the notes and buries the first-line claim; the false-exit then never fires

## Rounds (`rounds.py`)

- one fix round of `caps.fix_steps` (20) steps and `caps.fix_minutes` (20) after a fixable verdict

  Why: a short fix round often rescues a nearly right file; a second one rarely did

- a hole or in-place task gets up to `fix_while_falling.extra` (2) fix rounds more while Lean's errors plus `sorry`s
  fall

  Why: a file that is getting better is worth a few more minutes

- no fix round after one that left the holes unchanged

  Why: the model is stuck on the same gaps

- a hole or in-place task whose last verdict is our check's error is not scored, even after an unchanged fix round

  Why: our check failed, not the model

- a round that ended far below its caps (under `short_round_unscored.frac`, a third) with at least
  `short_round_unscored.errors` (2) gateway errors is unscored and run again

  Why: the gateway ended it, not the model

- round 1 that ended on the endpoint's context-overflow error is unscored and starts again from its file

  Why: the endpoint ended it, not the model

- a compile error in every round ends the hole try, after a last fix round that did not lower the errors

  Why: the leaf goes to a new or repaired outline sooner; retries after a stalled compile error did not prove
