<!-- SPDX-License-Identifier: Apache-2.0 -->
# Runtime rules: the worker, the store and the submit task

Part of the [rules](../../RULES.md), which list every area's file.

## The worker, the store and the submit task (`worker.py`, `task.py`, `store.py`, `submit.py`, `results.py`)

- a model worker claims only the kinds its lane table claims (`p2m-v17` and the canary kind `p2m-v18` are opt-in, each a
  kind of every scaffold), and runs each task's child under that lane's image and statement index; a task's follow-up
  tasks are queued under its pinned kind

  Why: a task runs with the environment it was posted for, and one lane never reads another's index; a leaf queued for
  the canary lanes stays on them

- a lane of the table may run another release (`code`: that release's tree): the worker claims for that lane what its
  RELEASE.json claims, checks the lane's tasks' pins against it, and starts their children with that tree's code on the
  path; a lane whose release does not load or needs a newer harness is left out, the others stay

  Why: a running trial keeps the release it started on while the next one is tried on its own kind beside it; a task
  never runs on a release it was not checked against

- the submit worker needs no lane part of the configuration (`P2M_STATEMENT_INDEX`, `P2M_LANE_TABLE`); its check before
  a post reads the host's Lean only

  Why: the submit worker has no lanes, and its recheck reads no index

- a claimed task whose pins, selection or trial bundle this release cannot meet is given back with the reason, and
  skipped here for a while (an hour; 12 h for a missing selection; 10 min for a bundle, or for a
  release not yet in this runner's list)

  Why: another runner may meet it; asking again at once only spins

- a stage this build lacks gives the task back; it never runs half of the route

  Why: a half-run task leaves evidence that looks like a result

- at its start a model task (an assembly too) asks prove2me's public search whether its theorem is still Open, and the
  gateway whether a submit task of ours on the leaf is queued or running; a leaf no longer open ends the task
  `closed_elsewhere` without the model and cancels the leaf's other queued tasks.
  One answer per leaf is kept on the host (`P2M_OPEN_CHECK_S`, 30 min; 0 turns the check off); a lookup that fails
  lets the task run; calibration leaves, probes, benches and resumed tasks (their model ran already) are not checked

  Why: other provers close leaves while ours wait in the queue, and a queued task's GPU time on a proved leaf buys
  nothing; the check is a saving, never a reason to stop work, and the submit task's own check before its POST stays the
  last guard

- a bench's task (trial `bench...`, or `ledger_isolate`) never adds a submit task, whatever its spec's `submit`; the
  statement index's gate treats an isolated bench's leaf that never submits as a calibration leaf: its first outline
  always runs (a leaf Proved on prove2me included) and it is offered none of its own statement's copies

  Why: a paired run measures the scaffolds on leaves that may be Proved already, by us or by others; the gate would end
  those tasks without the model, and an import of the leaf's own proof would end the measurement

- a task's checkpoint and evidence go to the store after each round and at its end, under `ckpt/<trial>/<task>/` and
  `evidence/<task>/`; a failed upload is logged and never stops the run

  Why: a stop or a lost host resumes from the last round; the evidence outlives the runner

- a submit task posts only a proof whose solution and explanation match the sha256 its task names, whose check verified
  it (`kernel-replay-v1`), and whose check, run again before the post, proves it

  Why: what reaches prove2me is exactly what our full check proved

- a leaf our full check disproves (the model's `solution_neg`, proved against the negated statement) gets a submit task
  only under a plan with `"submit": "auto"` and `"submit_disproofs": true`, whose trial settings file says
  `submit_disproofs` true too, and never for a calibration leaf (by its block or by the selection's group), a bench or
  the Codex control, nor without an explanation (below); its id is `<trial>-<leaf id>-submit-neg-<12 hex>`, never a
  proof's

  Why: submitting a disproof is a decision of its own, approved with the trial; off unless both say so

- a disproof's submit task posts only the model's disproof file whose sha256 the task names and whose check disproved
  the leaf by the verified replay with the negated statement's own expression; the file posted is that one with only its
  declaration renamed `solution_neg` -> `solution` (refused unless that name is declared exactly once and named nowhere
  else, and `solution` nowhere), our check is run again on the renamed file against the negated statement before the
  post, any `import Theorems.*` is refused (`Definitions.*` is allowed), an explanation is required, and the POST says
  `proof_type=disprove`; intent, never-twice and the verdict are a proof's.
  The explanation is a fixed line (the Lean statement as written is false) and the model's own reason: NOTES.md's
  `FALSE:`/`COUNTEREXAMPLE:` lines, else its section about the counterexample, else the note, else the disproof file's
  comments at its declaration; never the proof plan.
  No reason, no explanation and no submit task

  Why: prove2me wants `theorem solution : ¬ (∀ ...)` and takes no platform theorem in a disproof; what reaches prove2me
  is exactly what our check disproved, under prove2me's own rules, so it is not refused for a reason we could have seen

- a disproved leaf stays a failure for the scaffold's own decisions (the outcome model's `disproved`, the leaf's stop
  rules); its submit task's verdict is what counts as the contribution, and the summary counts disproof submissions
  apart from proofs (not in "leaves accepted"; a submit task whose proof reference or score says `proof_type:
  "disprove"`)

  Why: the scaffold was asked to prove the statement and did not; a disproof of the statement as written (often a
  formalisation slip) is a real result on prove2me, but not evidence that the scaffold proves better

- a proof whose check passed with `same_expr` false (the solution's type is the target's by the kernel's definitional
  equality, not the same expression) is posted only when the solution's top-level `theorem solution` states the leaf's
  statement in the same words: binders and type as text, comments blanked, whitespace normalised.
  The stored check and the one run again before the post follow the same rule; otherwise the task is refused and says so

  Why: a tactic block inside a statement (`Fin.castLE (by omega) j`, `⟨k, by simp⟩`) is elaborated once in the target's
  module and once in the solution's, so a faithful proof of such a statement never has the same expression, and refusing
  every `same_expr` false lost valid proofs.
  A solution that restates the theorem in other words gets the same answer from the check and stays refused: what we
  post states the leaf's theorem as written, not our reading of it

- a submit task writes its intent before the POST and never posts again after an intent without a submission id

  Why: a POST that may have reached prove2me is never repeated: a second submission of one proof is the platform's to
  sort out, not ours to cause

- a verdict prove2me gives for its own trouble (a timeout, no disk) is retried once, as a new submit task after 30 min

  Why: the proof was not judged; a fixed number keeps a broken platform from being flooded

- every submission's result goes to the gateway, retried on a network error, 429 or 5xx; a failed post leaves
  `result-post.json` in the evidence, and the idle submit worker's hourly reconcile posts what is missing

  Why: the public record of results must not depend on one request from a runner that may be gone
