<!-- SPDX-License-Identifier: Apache-2.0 -->
# Selection rules

Every rule the selection applies, in the order it applies them, with the reason for it. The code names the rule; this
file is where the reason lives. A *leaf* is an open prove2me theorem with no accepted reduction: the unit a trial
tries to prove.

## Static screens (the scan, `screens.py`)

A scanned theorem is dropped, for good, by the first rule it breaks. These need nothing but the listing.

| rule | reason |
|---|---|
| not Open, deprecated, not public | there is nothing left to prove, or it is not offered to everyone |
| another Mathlib environment | the runners build one environment; a proof for another one does not check there |
| open for less than 2 days | its creator may still fix or withdraw it; it is scanned by the next trial's window instead |
| created by one of our accounts | we do not select our own statements |
| the preamble imports a platform theorem (`Theorems.*`) | the leaf would rest on another open statement |
| the preamble imports more than 2 definition modules | a wide closure is costly to mirror and is rarely easy |
| `sorry` inside the statement, or an `opaque`/`axiom` declaration | the statement is not a complete, honest target |
| the statement proper is over 400 characters | long statements are seldom easy and are costly to read |
| chosen by an earlier trial | each theorem is tried once |
| a research-level word (conjecture, open problem, named problems) | such statements are outside the lanes |
| a computational certificate (verified table, computation, `decide`) | a different kind of proof than the lanes measure |
| personal data in the preamble, statement or informal text | the gateway would route the session to trusted nodes only, which the runners cannot use |
| a challenge or famous-problem namespace, a platform test theorem, a named conjecture or famous theorem | not leaves a model is expected to prove in a trial |
| a closed statement about fixed objects (no binders) | usually a computation or a famous constant, not a proof task |

What passes joins the pool with its pre-rank: definition modules, analysis markers, finite markers, a textbook flavour,
statement length and hypotheses (lower first). The pre-rank is a weak signal; it orders the pool for the caps below.

## Who may be looked up (`state.py`)

| rule | reason |
|---|---|
| never a theorem an earlier selection looked up, or a leaf in hand | a lookup is spent once; what it found is in the history |
| at most 3 candidates per namespace, counting earlier lookups; 8 in a namespace with a confirmed easy/moderate reading | one paper must not take the budget; a paper that gave a good leaf is worth more tries |

## Before any request (`ranking.py`)

| rule | reason |
|---|---|
| out by a fact the lookup cache already holds (status not Open, a submission that keeps it out, an accepted reduction) | the answer is known; asking again costs a request |
| 70 or more Proved siblings in a cached siblings query | a proof by reusing a sibling is likely; such a leaf does not measure the model |
| the known definitions already put the closure out | the lookup would end there anyway |

The rest is ordered by expected usable leaves per expected request: the creator's yield so far (shrunk towards the
mean of creators with few lookups, so one lucky lookup does not dominate), times 2 for a namespace with a confirmed
easy/moderate reading, 0.5 for one where three or more readings found nothing easy or moderate, times 3 for theorems of
this trial's own scan window (fresh theorems yielded about four times the pool's rate), divided by the square root of
the requests the lookup is expected to make (so cost only reorders within a factor of two).

## Lookups (`lookups.py`)

Closure first: the definitions a theorem imports are fetched (up to ten names a request), and the lookup stops as
soon as the closure is out. Then the siblings query, submissions and decompositions, stopping at the first fact that
puts the theorem out. A failed request is never cached and never read as "absent": the theorem is asked again later.

Cached facts expire: definitions after 30 days (a name found absent after 2), the siblings query after 2 days (it
decides "reuse likely" and the caps), submissions, decompositions and status after 14 days. Out facts do not expire
(Proved stays Proved), except a submissions list kept out only by pending submissions, which may still fail.

## After the lookups (`checks.py`)

A looked-up theorem is a candidate; any flag below keeps it out of every lane.

| flag | reason |
|---|---|
| closure over 4 definition modules, a cycle, a definition that does not resolve, `sorry`/`opaque`/`axiom` in a definition, personal data in a definition | the mirror would be incomplete or the target dishonest |
| status not Open, deprecated, not checked (the detail lookup failed) | nothing to prove, or not known to be open |
| an accepted proof or sketch, an accepted reduction (not a leaf), the same statement proved under another name, a proved parent | already done, or the result is known |
| a reviewer flagged the statement | the statement is suspect |
| submissions or decompositions not looked up | its state is unknown |
| an accepted or pending submission on prove2me | someone else has it, or may soon. Failed attempts do not drop a leaf (a compile error says nothing about the statement); they are noted on the leaf and in the plan |
| prove2me's own check rejects proofs of it (`platform_broken` in the settings) | a correct proof could not be accepted |
| its own statement is a Lean `module` file and its mirror is incomplete | the runner could not build it |
| personal data in the title | the title goes to the readers and into the plan |
| the shortlist refresh finds it no longer clean | it changed since the lookups |

A theorem whose closure names a definition that does not exist (or could not be fetched) is not a candidate and does
not count as a lookup in its creator's yield.

**Orphans** (a mission's main theorem was proved without this leaf) are allowed, but come after every non-orphan.

## Readings (`readers.py`, `data/rubric.md`)

Every unflagged candidate without a reading gets a first reading (definitions cut at 6,000 characters); every easy or
moderate first reading gets a check reading with the full definitions. The check wins. A first reading never replaces
an earlier one. The parent check (missions, the mission graph, a parent encoded in the name) is made for every
confirmed easy/moderate candidate; an incomplete parent check keeps a leaf out.

## Choosing (`choose.py`)

- **Usable**: no flag, a complete parent check, a check-read easy or moderate reading with no false-statement risk,
  not likely a proof by reuse, not trivial.
- **Default lane**: candidates in order (leaves in hand first, then lookup order, orphans after non-orphans), the
  first usable leaf of each source (one paper or file), up to the lane size; then reserves the same way. One leaf per
  source keeps the lane from measuring one paper.
- **Moderate-hard leaves** (at most 8): readings whose only hard signal is `long_chain`, unflagged, not trivial, no
  false-statement risk, not reuse-likely, parent-checked. Check-read first, then not uncertain, small closure, few
  definitions, lookup order; non-orphans and sources outside the default lane first; one per source.
- The run stops looking up when the usable sources reach the lane plus reserves, when the rows run out, or when fewer
  than 3 requests of the budget are left. The budget is what the leaves still wanted cost lately, times 1.5, at most
  the settings' cap.

## Writing the plan (`proposal.py`)

A plan is written only when every chosen leaf's status, submissions and decompositions were fetched live by one
shortlist refresh in the last 120 minutes and still show it open, unsubmitted and unreduced: the plan never rests on a
cached fact. The default-lane plan runs the calibration leaf first, then the lane, harder class first.
