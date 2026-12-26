<!-- SPDX-License-Identifier: Apache-2.0 -->
# Selection rules: writing the plan and closing a trial

Part of the [rules](../../RULES.md), which list every area's file.

## Writing the plan (`proposal.py`)

A plan is written only when every chosen leaf's status, submissions and decompositions were fetched live by one
shortlist refresh in the last 120 minutes and still show it open, unsubmitted and unreduced: the plan never rests on a
cached fact.
The trial's leaves go into two plans, by class: the easy and moderate leaves with the calibration leaf (the default
lane), and the moderate-hard leaves (the moderate-hard lane).
The first runs the calibration leaf first, then its leaves, harder class first: the run order is not the fill order.
A trial with no default-lane leaf gets only the calibration block in the first plan: no default-lane selection is
written for it, and the poster reads the selection of every block, an empty one too.
Writing a proposal removes a plan file an earlier write left that the proposal no longer has.
A saved choice that takes more from a source than the settings allow now is refused: the plan would state a limit its
leaves do not keep.
A trial short of its size, or a run whose request budget ran out before every leaf in hand was rechecked (those leaves
were dropped unchecked, not found wanting), gets no proposal unless `--allow-short` is given: a short trial is a
decision, not something a full one turns into quietly.
A shortlist refresh that finds a chosen leaf no longer clean exits non-zero, so a script does not go on to `write`.

The proposal states the trial's compute for the approval (`runtime/compute.py`): each part (the calibration leaf, the
default lane, the moderate-hard leaves) with its scaffold and case cap, and the totals, about every leaf at its case cap
expected and every leaf at its extension at most, against the bench budget (2,700,000 completion tokens, the same as 15
GPU-h at 3,000 a model-minute).
A scaffold that counts completion tokens (`budget_unit`) gets its caps in tokens: the case cap, still written in GPU-h,
is read as GPU-h x 60 budget-minutes of its tokens a minute, with the extension and the time backstop on the model's own
time (2.0 GPU-h under v28: 360,000 tokens, 630,000 with the extension, at most 4.0 GPU-h of model time, 7.0 with the
extension), and a trial with such a lane is compared with the bench budget in tokens.
The approval would otherwise be read in GPU-h while the leaves spend tokens.
A minute scaffold keeps its GPU-h wording; `p2m-runtime post --dry-run` prints the same compute for a plan.

## Closing a trial (`state.py`, `cli.py`)

- `close` folds a trial's run into the state once: the fold is recorded (`folded` in `yields.json`: trial, time, the
  digest of the run's result file, lookups and leaves added), and a trial with a record is refused before anything is
  written, whether it is the same run or another

  Why: the state is one lasting folder; a second fold would count every lookup of the run twice in the creator counts,
  which order the next trial's lookups

- the record is in the file of the creator counts, and that file is written last

  Why: the counts are the one part a repeated fold changes; a fold interrupted before that file left no record and
  unchanged counts, so it can be run again, and one with a record is complete

- a leaf the trial took from the catalog's backlog keeps, in the state, its row (in the pool) and the reading it was
  taken with (`backlog.json`); the run's own readings win.
  A run also takes from the catalog the rows of the settings' leaves in hand that the pool lacks

  Why: a later trial may hold it in hand as a previously-failed leaf, and a leaf in hand is not read again

- only the trial's own leaves are recorded as taken, not its reserves

  Why: a reserve was not run: "taken" means a trial ran it, and a later trial may have it in hand

- a run with no proposal (`proposal/selection.json` from `write` without `--dry-run`, of the settings' trial, written
  from the run's current result) is refused before anything is written

  Why: a fold without one would record the trial as folded with no leaf taken, and a trial is folded once

- one `close` at a time on a state (a file lock), reading the state again under the lock; a proposal whose trial is not
  the settings' is not folded

  Why: two closes started together would both pass the check and overwrite each other's counts; settings paired with
  another trial's run would fold the wrong trial and block the right one

- a state with no record (written before the record existed) takes the next fold and starts the record with it; trials
  folded into it earlier are not guarded

  Why: an existing state must keep working, and its earlier folds cannot be reconstructed reliably
