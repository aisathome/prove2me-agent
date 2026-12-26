<!-- SPDX-License-Identifier: Apache-2.0 -->
# Selection rules: lookups, checks and readings

Part of the [rules](../../RULES.md), which list every area's file.

## Who may be looked up (`state.py`)

- never a theorem an earlier selection looked up, or a leaf in hand

  Why: a lookup is spent once; what it found is in the history.
  A read theorem comes back only as a leaf in hand (the backlog, below)

- never a theorem the catalog knows is closed, or marks `tried`

  Why: its lookup would end at its status; a tried theorem belongs to the previously-failed half

- the backlog (`selection.backlog`, default 0): read theorems the catalog's last refresh listed open, never taken, not a
  theorem prove2me cannot check, passing the static screens as they are now, whose closure is not already known to be
  wider than `selection.max_closure` (its direct definition imports, or the definitions the state knows), whose reading
  a trial could take (a check-read easy or moderate one, or moderate-hard with `long_chain` its only hard signal; not
  trivial, no false-statement risk), best first: check-read, not uncertain, easy before moderate before moderate-hard,
  few definition modules.
  They are leaves in hand: rechecked live with their parent check, not read again; a backlog theorem's definitions are
  resolved and its namespace's siblings fetched in the recheck, as a lookup would (it may never have been looked up:
  read for the catalog only).
  A recheck whose budget runs out leaves the leaves not yet rechecked out and the run goes on

  Why: readings are kept; only the live facts are fetched again.
  Without the backlog a read theorem the next trial did not take would never be offered again, and many open
  moderate-hard ones would be left behind

- at most `selection.per_ns` candidates per namespace (3 in the example), counting earlier lookups;
  `selection.per_ns_proven` (8) in a namespace with a confirmed easy/moderate reading

  Why: one paper must not take the budget; a paper that gave a good leaf is worth more tries

## Before any request (`ranking.py`)

- out by a fact the lookup cache already holds (status not Open, a submission that keeps it out, an accepted reduction)

  Why: the answer is known; asking again costs a request

- 70 or more Proved siblings in a cached siblings query

  Why: a proof by reusing a sibling is likely; such a leaf does not measure the model

- the known definitions already put the closure out

  Why: the lookup would end there anyway

The rest is ordered by expected usable leaves per expected request: the creator's yield so far (shrunk towards the mean
of creators with few lookups, so one lucky lookup does not dominate), times 2 for a namespace with a confirmed
easy/moderate reading, 0.5 for one where three or more readings found nothing easy or moderate, times 3 for theorems of
this trial's own scan window (fresh theorems yielded about four times the pool's rate), divided by the square root of
the requests the lookup is expected to make (so cost only reorders within a factor of two).

## Lookups (`lookups.py`)

Closure first: the definitions a theorem imports are fetched (up to ten names a request), and the lookup stops as soon
as the closure is out.
Then the siblings query, submissions and decompositions, stopping at the first fact that puts the theorem out.
A failed request is never cached and never read as "absent": the theorem is asked again later.

Cached facts expire: definitions after 30 days (a name found absent after 2), the siblings query after 2 days (it
decides "reuse likely" and the caps), submissions, decompositions and status after 14 days.
Out facts do not expire (Proved stays Proved), except a submissions list kept out only by pending submissions, which may
still fail.

## After the lookups (`checks.py`)

A looked-up theorem is a candidate; any flag below keeps it out of the trial.

- closure over `selection.max_closure` definition modules (default 4; a lookup resolves at most that many plus 2), a
  cycle, a definition that does not resolve, `sorry`/`opaque`/`axiom` in a definition, personal data in a definition

  Why: the mirror would be incomplete or the target dishonest.
  The limit is a setting because wider closures, read with their full definitions, were mostly moderate-hard with
  `long_chain` only: leaves a trial can take

- status not Open, deprecated, not checked (the detail lookup failed), no longer public

  Why: nothing to prove, or not known to be open; a private theorem would only be refused when the plan is written,
  after it took a place

- an accepted proof or sketch, an accepted reduction (not a leaf), the same statement proved under another name, a
  proved parent

  Why: already done, or the result is known

- a reviewer flagged the statement

  Why: the statement is suspect

- submissions or decompositions not looked up

  Why: its state is unknown

- an accepted or pending submission on prove2me

  Why: someone else has it, or may soon.
  Failed attempts do not drop a leaf (a compile error says nothing about the statement); they are noted on the leaf and
  in the plan

- prove2me's own check rejects proofs of it (`platform_broken` in the settings)

  Why: a correct proof could not be accepted

- its own statement is a Lean `module` file and its mirror is incomplete

  Why: the runner could not build it

- personal data in the title

  Why: the title goes to the readers and into the plan

- the shortlist refresh finds it no longer clean

  Why: it changed since the lookups

A theorem whose closure names a definition that does not exist (or could not be fetched) is not a candidate and does not
count as a lookup in its creator's yield.

**Orphans** (a mission's main theorem was proved without this leaf) are allowed and marked in the proposal and the plan,
but come after every non-orphan of their class.

## Readings (`readers.py`, `data/rubric.md`)

Every unflagged candidate without a reading gets a first reading (definitions cut at 6,000 characters); every easy or
moderate first reading gets a check reading with the full definitions.
The check wins. A first reading never replaces an earlier one.
The parent check (missions, the mission graph, a parent encoded in the name) is made for every confirmed easy/moderate
candidate; an incomplete parent check keeps a leaf out.
