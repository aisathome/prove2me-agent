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

  Why: the folds recorded leaves no other record holds (a leaf taken and never run); a derived set needs no fold, and
  nothing is written back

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

  Why: a running trial's failures are not final; the ranking follows the trials' record ( retries proved 38% after half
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

- a half that cannot be filled ends the run with exit 3 and writes only `auto.json`; nothing is widened, lowered or
  filled from the other half

  Why: a smaller or different trial than the rules say needs a person's decision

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
  and the settings file's `plan`; false or absent, neither names it; absent, the output is what it was (a written
  `false` still changes the rules digest the outputs carry, so leave the key out to keep a run's bytes)

  Why: the poster submits a disproof only when the plan and its approved settings both say so; a run without the key
  must not change a byte
