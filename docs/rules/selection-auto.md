<!-- SPDX-License-Identifier: Apache-2.0 -->
# Selection rules: automatic selection

Part of the [rules](../../RULES.md), which list every area's file.

## Automatic selection (`auto.py`, `retry.py`, `recheck.py`, `taken.py`)

- the rules file holds every number, and a pin, kind or cap that the scaffold's declaration does not allow is refused
  before anything is read; the kind must be the scaffold's claim kind, and `fix_steps` and `fix_minutes` at least 1

  Why: the scheduled run has no person to notice a stale pin; a task no runner claims would sit in the queue; the
  written plans carry no kind (the poster queues them as the claim kind), and a plan with a zero fix budget is refused
  only after the recheck spent its requests

- taken is derived each run: the gateway's task leaves, the catalog's `tried`, the leaf register, the old state's
  `taken`; a theorem only the old state names is refused all the same and listed in `auto.json`

  Why: the old state's folds hold leaves no other record has (a leaf taken and never run); a derived set needs no fold,
  and nothing is written back

- the new half: the catalog only; out: the recorded static screen, not read, read from shortened definitions, trivial,
  false-statement risk, taken, `platform_broken`, a statement that declares its own definitions, one of our accounts (a
  theorem with no reading entry of its own still goes through taken, `platform_broken`, own definitions and our
  accounts: the backlog may find it a reading by its name); easy and moderate also need a check reading

  Why: the same exclusions as the hand-run catalog selections; the screen is the one the catalog recorded, so a run does
  not depend on the screens' current limits

- the retry half: the register's leaves; out: proved by a trial (a bench submits nothing), every leaf of a trial with an
  open task (a submission task not counted), not Open in either catalog, `platform_broken` or own definitions,
  research-level, run in `max_trials` trials from `first_trial` on, an earlier selection that is not under
  `--selections`, class trivial (the poster refuses that class; these two are passed over before the recheck windows and
  take no place under `retry_max`); ranked: best closed fraction at least `half_closed` first, then the class, the
  fraction, fewer trials, the id

  Why: a running trial's failures are not final; the ranking follows the trials' record (retries proved 38% after half
  the steps closed, 8% otherwise, none after a fourth attempt)

- a retry's class: the attempted catalog's re-reading, else the catalog's reading, else moderate-hard; `auto.json`
  records which

  Why: the re-reading saw the full definitions after a run; a leaf with neither is ranked as the common class rather
  than dropped

- every candidate is rechecked live in order before it is chosen: easy and moderate all, moderate-hard and retries by
  windows until the half and its reserves are full (and, for moderate-hard, a non-orphan may still come), within the
  request budget; a failure (not Open, a flag, a changed statement, an incomplete parent check, a likely reuse) is
  replaced by the next; a changed preamble is recorded (`preamble_same`) but is not a failure

  Why: a leaf that closed or changed since the catalog's refresh would waste its GPU time; the hand-run recheck failed a
  row only on a changed statement, and this keeps its rule

- a retry whose source (the name's first part) the trial already has is passed over

  Why: one source should not fill the trial

- with the rules' `hard_fallback` true (off when absent or false), hard is the last class of the new half, after
  moderate-hard and before the retries: the catalog summary's grade "hard" (two hard signals and an easy marker; not
  very hard, extremely hard or research-level), check-read, under the same exclusions as every class (so never from
  shortened definitions), not trivial, no false-statement risk, not too wide to check or re-read, in the backlog's
  moderate-hard order. It follows the moderate-hard rules: its candidates continue the moderate-hard recheck (the same
  windows, one `new_max` for both), the fill takes them after the moderate-hard ones with the same test and order, one
  a source and only from a source that gives no other leaf, and they run in the hard lane at the rules' `hard` cap.
  `auto.json` counts them as one more class (`pool.hard`, `new_half.pool.hard`, `new_half.chosen_hard`,
  `recheck.hard_rechecked`, `supply.hard`); a standing policy whose rules lack the flag covers no new hard leaf

  Why: the moderate-hard supply runs out; a check-read hard leaf is a better use of a new place than a further retry,
  and without the flag a run writes what it always wrote

- a new half that cannot be filled is filled with retries: the next ones in the retry order, under the same recheck
  windows and `retry_max`, the 5-trial cap and the one-per-source pass, up to the trial's size; a retry half that
  cannot be filled leaves the trial smaller (never more new leaves than `new`). The trial is written when it has a new
  leaf and at least half the size (rounded up); `auto.json` (`short`, `shortfall`, `reason`), the main plan's text and
  the settings file (`selection.chosen`) say how short it is

  Why: a short new half used to end every run with nothing, and the queue ran empty while retries were in supply; a
  mostly-retry trial keeps the network working, and every record says it is not the rules' mix

- with no new leaf, or fewer leaves than half the size, the run ends with exit 3 and writes only `auto.json`; nothing
  else is widened or lowered

  Why: the trial's own selection holds its new leaves, and a retries-only trial has none to write; under half the
  size, the trial's fixed costs (its number, the calibration leaf, one of the day's posts and of the open trials) buy
  less than half a trial, and the supply needs a person

- `auto.json` counts where the new half's candidates went (`new_half`): the pool by class, the ones rechecked, the
  failures by cause (no longer open, a changed statement, the definitions closure, a submission, the parent, a likely
  reuse), the ones that passed and were not taken, the ones never reached, and why the recheck stopped

  Why: the run's folder does not outlive a scheduled run; without the counts a short half cannot be told apart from a
  stale catalog, a spent budget or a recheck that stopped at `new_max`

- the root is written all or nothing: built beside `--out`, its `auto.json` written into it, and renamed into place when
  every step succeeded; a symbolic link under an earlier selection it copies is refused

  Why: a failed write leaves no half root for a poster to take, a root is never seen without its record, and the run can
  be started again; a link would bring a file from outside the selection into the bundle the runners get

- recorded rechecks (`--recheck-from`) write a root only with `--replay`

  Why: a recorded result matches a leaf, not its statement now: it is for replays of earlier selections, never for a
  trial to post

- a trial has at least one new leaf (`new` >= 1)

  Why: the trial's own selection holds its new leaves; a retries-only trial has none to write

- `auto` does not fold: `close` and the state's fold are not used in this mode

  Why: the gateway's tasks and the register are the record of what ran

- `plan.submit_disproofs` true (only with `plan.submit` "auto", else the rules are refused) goes into every plan written
  and the settings file's `plan`; false or absent, neither names it (a written `false` still changes the rules digest
  the outputs carry, so leave the key out to keep a run's bytes)

  Why: the poster submits a disproof only when the plan and its approved settings both say so; a run without the key
  must not change a byte
