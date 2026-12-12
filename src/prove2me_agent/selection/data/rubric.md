<!-- SPDX-License-Identifier: Apache-2.0 -->
# Reading rubric: how hard is a prove2me leaf for a model?

A reader classifies an open prove2me theorem from its statement and the definitions it imports, before any GPU time
is spent on it. The class decides the lane: easy and moderate leaves go to the default lane, which measures how often
the model proves the leaves the rubric expects it to prove; moderate-hard and hard leaves go to the hard lane; a
research-level statement goes to no lane.

## What the reader looks at

The formal statement, the informal statement, and the definition closure (the `Definitions.Def_*` modules it imports).
Not: who made it, its rank, or how other theorems of the same paper fared. Read the hypotheses before the conclusion:
a hypothesis that hands over the hard part makes the leaf easier; one that only names an object does not.

## Signals

Mark each signal that applies. When unsure whether a hard signal applies, mark it: the rubric errs towards hard,
because a wrong "hard" costs one default-lane leaf and a wrong "easy" costs many GPU-hours.

Hard signals (each one moves the leaf out of the default lane):

- **analysis**: the proof has to compute with or estimate analytic quantities: integrals or integrability,
  derivatives, limits and filters, `ENNReal`/`EReal` arithmetic or `tsum`s over arbitrary types, stochastic processes,
  PDE solutions, a real inequality over a continuum that needs calculus. Not analysis: measurability bookkeeping
  settled by generators, real arithmetic on finitely many terms, ceilings and casts.
- **structure**: the argument runs over the file's own combinatorial structure, with surgery on it: paths or walks
  and a distance defined as a minimum over them, alignments, matchings and alternating cycles, drawings, induction over
  a custom recursive object with several cases that must be re-glued. Not structure: finite sums over `Fin n`, set
  extensionality, a fold whose values are only computed with.
- **long_chain**: there is no short route from Mathlib notions: the proof chains several of the paper's own earlier
  results that the statement does not give as hypotheses, or needs a construction of three or more genuine steps, or
  is a standard fact known to be long in Lean.

Easy markers (they only separate easy from moderate; they never outweigh a hard signal):

- **standard**: the method is named in the informal statement or is a standard one (a textbook argument, set
  extensionality, a named inequality whose Mathlib form exists).
- **finite**: every object is finite or algebraic: `Fin n`, `Finset` sums, lists, arithmetic in ℕ, ℤ, ℚ or ℝ on
  finitely many terms, sets and functions with extensionality.
- **few_defs**: at most two custom definitions that the proof must reason through (more may be imported and carried
  without being unfolded; count only those the argument opens).
- **short_chain**: one to three steps from Mathlib notions or from the hypotheses.

No lane:

- **research**: a paper's main theorem, a named deep result, or a statement whose informal text says no proof route
  is known.

A conditional reading ("moderate if the hypotheses give X, else hard") is not allowed: open the hypotheses and decide;
if they cannot settle it, mark the worse case's signals.

## Rule

- `research` marked: **research-level**, no lane.
- Otherwise count the hard signals k: **k ≥ 2: hard; k = 1: moderate-hard; k = 0: easy** if `standard` and
  `short_chain` are both marked, else **moderate**.

Separate from the class: **reuse likely** when the namespace has 70 or more Proved siblings. Such a leaf is usually
closed by importing a proved sibling rather than by the model's own proof, so it is not taken into a lane.
