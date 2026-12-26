<!-- SPDX-License-Identifier: Apache-2.0 -->
# Runtime rules: the check

Part of the [rules](../../RULES.md), which list every area's file.

## The check (`check/lean.py`, `check/scan.py`, `check/verdict.py`)

- a round's file is scanned before Lean runs: `sorry`, `admit`, `native_decide`, an `axiom`, `implemented_by`/`extern`,
  `unsafe`, `debug.skipKernelTC`, meta-level commands and elaborator extensions, and an import of a platform theorem
  (other than one of the task's proved Formalpedia imports) or of another solution are refused; so are the allow-list's
  low-level declarations and options (`check/scan.py`)

  Why: a file that changes what Lean checks, or proves nothing, must not reach a verdict of proved; a forbidden word is
  cheaper to refuse than to compile

- the solution compiles in a fresh workspace with the leaf's definitions, under `check.build_timeout_s` (1,200 s) and
  the task's CPU limit when it has one

  Why: a fresh workspace keeps one round's files out of the next; a run over its limits is a verdict, not a hang

- a file that compiles is replayed in the kernel against the target statement, by the leaf's mark, with only `propext`,
  `Classical.choice` and `Quot.sound` (and the axioms of a given platform theorem) allowed

  Why: the compiled statement must be the leaf's, and an axiom the kernel would accept is not a proof

- a refused file gets Lean's first five errors, and a file refused only for `sorry` the goal at each hole

  Why: the fix message needs what failed and where; a goal tells the model what each gap must show

- a hole or in-place round's negation file (`_neg`) is checked the same way; one that passes disproves the step

  Why: a false step must be shown false by our check, not by the model's word

- a declaration Lean completed with `sorry` although its text shows none (`declaration uses 'sorry'`, or an `apply?`
  left in) is refused with the declaration named

  Why: a gap behind a suggestion tactic is still a gap

- a round whose own file did not end the task is proved by a scratch file of the tree that passes the full check as the
  solution

  Why: the model often finishes the proof in a scratch file; a proof checked the same way counts

## The outline's check (`check/outline.py`, `holes/extract.py`, `holes/assemble.py`)

- the outline's steps are cut out as hole statements, each compiled alone with its context (definitions, `open`,
  `variable`, universes)

  Why: a step that does not compile alone cannot be a task

- every step first gets the pre-pass, CPU-limited: a fixed tactic list (`rfl` to `aesop` and `exact?`, with `nlinarith`,
  `grind` and `try?`, and unfolding the leaf's definitions); a step it does not close gets `plausible`

  Why: a step closed by a tactic needs no model, and a step shown false must not become a task

- a step the ledger proved for the same statement and environment is reused; a step it holds false refuses the outline

  Why: proved work carries over, and a false step comes back only by mistake

- fewer open steps than the spec's `outline_min_holes`, or a step that restates the theorem, refuses the outline (the
  gate)

  Why: an outline of one step is the theorem again

- an outline whose every step closed in the pre-pass is assembled and checked at once

  Why: the leaf may be proved without a hole task

- the dry assembly (each step's `sorry` kept) must compile with the outline's `solution` unchanged

  Why: the steps must fit together before their tasks run

- From v27 (off in v22): a step whose printed statement does not compile alone, or whose lemma application fails in the
  dry assembly, is cut out by its source text: the outline's own binders (with the `variable`s it uses) and type,
  `private` dropped from the copied context (`source_extract`)

  Why: the printer loses casts, set-builder notation and outline-local names; a step that falls back in place waits for
  the slowest task of the outline
