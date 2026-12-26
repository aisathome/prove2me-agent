<!-- SPDX-License-Identifier: Apache-2.0 -->
# Selection rules: choosing the leaves

Part of the [rules](../../RULES.md), which list every area's file.

## Choosing (`choose.py`)

A trial has one size (`selection.leaves` in the settings, 20 in the example), and it is filled **easy first, then
moderate, then moderate-hard**: a harder leaf takes only a place the easier classes leave open.
The calibration leaf is not one of them.

- **Usable** (easy and moderate): no flag, a complete parent check, a check-read easy or moderate reading with no
  false-statement risk, not likely a proof by reuse, not trivial.
- **Moderate-hard leaves**: readings whose only hard signal is `long_chain`, unflagged, not trivial, no false-statement
  risk, not reuse-likely, parent-checked.
- **Fill order**: every usable easy leaf, then every usable moderate leaf, then the moderate-hard leaves.
  Within a class, non-orphans come before orphans.
  Within those, easy and moderate leaves keep the candidates' order (leaves in hand first, then lookup order), and
  moderate-hard leaves are ordered check-read first, then not uncertain, small closure, few definitions, leaves in hand,
  lookup order.
- **The trial** takes the leaves in fill order, up to its size, within a limit per source (one paper or file), which
  keeps it from measuring one paper: at most `selection.per_source` easy and moderate leaves, and a moderate-hard leaf
  only from a source that gives no other.
  At 1 a source gives its easiest usable leaf.
  At 2 a second easy or moderate leaf goes before a moderate-hard one: usable easy and moderate leaves are scarce and
  come from few papers, so a limit of one leaves some out while moderate-hard leaves take their places.
- **Reserves** (`selection.reserves`) are the next leaves in fill order, within the same limits (the trial's leaves and
  the reserves count together); they may be of any of the three classes.
- **Shortfall**: when the three classes together do not fill the trial, the proposal says how many leaves are missing
  and takes no leaf of another class.
- The run stops looking up when the usable easy and moderate leaves, counted within the limit per source, reach the
  trial's size plus the reserves (the trial then needs no moderate-hard leaf), when the rows run out, or when fewer than
  3 requests of the budget are left.
  The budget is what the leaves still wanted cost lately, times 1.5, at most the settings' cap.
- The lookups check parents only for easy and moderate candidates.
  When the lookups end with the trial or its reserves short, the best moderate-hard candidates without a parent check
  get theirs, one per source not yet taken and as many as leaves are missing, until nothing is missing, no candidate is
  left or the budget is spent.
  The moderate-hard leaves in hand are parent-checked with the recheck.
- A leaf's lane follows its class, not its place in the list: easy and moderate leaves run under the default lane's
  scaffold, pins and case cap, moderate-hard leaves under the moderate-hard lane's (`lanes` in the settings).

## The disproof lane (`selection.disproof_lane`; `catalog.py`, `choose.py`)

Every rule above leaves out a reading with false-statement risk: the backlog, the candidate checks, the moderate-hard
fill and the creator-yield count.
A disproof selection is the one exception, and it is a trial of its own: it never mixes its leaves into the fill above.

- off unless `selection.disproof_lane` is true; off, every selection is as it was, a checked `false_risk` reading in the
  catalog included

  Why: a statement believed false has no proof to find; only a selection made to disprove it may take it

- it needs `selection.source` "catalog" and no leaves in hand (`in_hand`, `mh_in_hand` empty)

  Why: the shortlist is the catalog's; a lookup or a leaf in hand would bring in theorems no check judged false

- its backlog is the shortlist: open at the catalog's last refresh, never taken or `tried`, passing the static screens
  now, closure not known to be over the limit (as the backlog), whose catalog reading has false-statement risk and whose
  check (`false_risk_check`, beside the reading in the readings store) judged the statement false and wrote out a
  counterexample.
  Best first: the check's effort (`effort`: short, medium, long, then none), a check that is not uncertain, then the
  class, few definition modules, the id.
  Effort only ranks, it never keeps a theorem out

  Why: the check is a second, stronger reading made for this question; a short disproof is the cheapest result, and an
  uncertain check is still worth a try, after the others

- a leaf needs a class a plan has a lane for: easy or moderate (the default lane) or moderate-hard or hard (the hard
  lane); a research-level reading is left out

  Why: the posting check allows a leaf only in a lane its class fits, and no lane takes a research-level one

- the class, the check reading, triviality and a likely proof by reuse do not decide; every flag does (a closed or no
  longer public theorem at the live recheck, a submission, a closure problem, a proved parent) and the parent check must
  be complete

  Why: the first four are about proving the statement; the flags are about whether a result on it can be accepted at all

- the choice: by effort, then not uncertain first, then the candidates' order, at most `selection.per_source` leaves of
  a source whatever their class; the reserves follow in the same order

  Why: one paper must not take the trial; a source's limit is about measuring one paper, not about the class

- the calibration leaf runs first in the default lane's plan, as in every trial; the leaves' prompts are unchanged

  Why: the control across trials stays the same; whether the model finds a disproof unaided is what such a trial
  measures

- the record says so (`rules.disproof_lane`, `rules.fill_order` `["shortlist"]`), each leaf keeps its check with its
  reading (`reading.false_risk_check`; the check is carried by theorem id, never by name, which two theorems may share),
  proposal.md lists the counterexamples, and the plans' texts say the leaves' statements were judged false

  Why: the approval reads what was chosen and why; the counterexample is what a disproof will need

- submitting the disproofs is a setting of its own, `plan.submit_disproofs` (true only with `plan.submit` "auto", else
  the settings are refused): every plan written then says `"submit_disproofs": true`; off or absent, no plan names it

  Why: a trial's approval covers its disproofs only when its settings say so; the lane alone chooses leaves, it does not
  submit

- a run folder's backlog taken for the lane is not resumed without it, nor one taken without it under it, and a run
  chosen under one is not written under the other

  Why: the saved backlog and the saved choice were made under the other rule

- a resumed run (either lane) drops from its saved backlog what a trial took since, a theorem prove2me cannot check, and
  what the catalog, when given, marks `tried` now; `write` (either lane) refuses a choice with a leaf, other than the
  settings' leaves in hand, that the state now records as taken or the catalog marks `tried`

  Why: the live recheck does not know what our own trials took
