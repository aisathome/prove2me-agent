<!-- SPDX-License-Identifier: Apache-2.0 -->
# Selection rules: the static screens and the catalog

Part of the [rules](../../RULES.md), which list every area's file.

## Static screens (the scan, `screens.py`)

A scanned theorem is dropped, for good, by the first rule it breaks.
These need nothing but the listing.

- not Open, deprecated, not public

  Why: there is nothing left to prove, or it is not offered to everyone

- another Mathlib environment

  Why: the runners build one environment; a proof for another one does not check there

- open for less than 2 days

  Why: its creator may still fix or withdraw it; it is scanned by the next trial's window instead

- created by one of our accounts

  Why: we do not select our own statements

- the preamble imports a platform theorem (`Theorems.*`)

  Why: the leaf would rest on another open statement

- the preamble imports more than 2 definition modules

  Why: a wide closure is costly to mirror and is rarely easy

- `sorry` inside the statement, or an `opaque`/`axiom` declaration

  Why: the statement is not a complete, honest target

- the statement proper is over 600 characters

  Why: longer statements are seldom easy and are costly to read; from 400 to 600 a read sample was lane-shaped as often
  as shorter ones

- chosen by an earlier trial

  Why: each theorem is tried once

- a research-level word (conjecture, open problem, named problems)

  Why: such statements are outside the lanes

- a computational certificate (verified table, computation, `decide`)

  Why: a different kind of proof than the lanes measure

- personal data in the preamble, statement or informal text

  Why: the gateway would route the session to trusted nodes only, which the runners cannot use

- a challenge or famous-problem namespace, a platform test theorem, a named conjecture or famous theorem

  Why: not leaves a model is expected to prove in a trial

- a closed statement about fixed objects (no binders)

  Why: usually a computation or a famous constant, not a proof task

What passes joins the pool with its pre-rank: definition modules, analysis markers, finite markers, a textbook flavour,
statement length and hypotheses (lower first).
The pre-rank is a weak signal; it orders the pool for the caps below.

## The catalog (`catalog.py`)

- a refresh pages the whole open list, each page overlapping the one before by 20 rows, and ends at the page that
  reaches the total the list gives

  Why: prove2me answers an offset past the end with HTTP 500, not an empty page; a theorem that closes between two pages
  moves every later one up a place, and the overlap keeps them in sight

- a refresh has not finished when a page has no theorem list or total, when the next page no longer holds the previous
  page's last theorem (more than 20 rows moved), or when it listed fewer than 95% of the total

  Why: each would read as the end of the list, and every theorem it did not list would be closed

- a theorem the refresh did not list is closed; one a refresh that stopped early did not reach keeps its status

  Why: the list does not say why a theorem left it, only that it is no longer open; what was not read is not known

- a theorem whose texts fail the personal-data screen is kept only as its id, creation time and the reason

  Why: the catalog may be kept in a repository; no text with personal data is kept anywhere

- a scan or run reads a catalog only when its last refresh finished, is of the settings' environment and is at most 3
  hours old; a selection from the catalog (`selection.source` "catalog") takes it at any age

  Why: a stale catalog would hold theorems proved since, and a pool run would rank them; a selection from the catalog
  fetches every leaf live before it counts it

- a selection from the catalog takes its new leaves only from the backlog (below): no window scan, no ranking, no lookup
  or reading of any other theorem, no reader at all.
  New theorems come in only through a catalog refresh (`p2m-select catalog`) and its readings

  Why: the catalog is read and checked once, outside any trial; a selection that fetched or read new theorems itself
  would draw from a supply no one reviewed

- a reading in the catalog's `readings/` comes before the state's reading of the same theorem; an entry with no reading,
  marked `not_read`, or read from cut definitions (`defs_shortened`) gives none; an entry marked `tried` is never a new
  leaf

  Why: the catalog's readings are the later ones (check-read with the whole closure); a reading from cut definitions or
  of a closure too wide to read is not a class; a tried theorem belongs to the previously-failed half

- an entry's check of a `false_risk` reading (`false_risk_check`) is read only by the disproof lane (below), and only
  beside a reading the entry gives; a later line without one removes it.
  Only its known fields are kept, and a text in it that fails the personal-data screen is dropped (a counterexample so
  dropped makes no leaf)

  Why: it is the shortlist's record, not a reading; a theorem read again is judged by its latest entry; the check goes
  into the selection every runner gets

- the catalog never makes a leaf: every chosen leaf is fetched live before a plan is written (below)

  Why: the catalog is a list, not a check
