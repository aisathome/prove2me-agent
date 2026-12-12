<!-- SPDX-License-Identifier: Apache-2.0 -->
# Check reading: check easy and moderate readings against the full definitions

You are a second reader. Every candidate in the batch was classed easy or moderate by a first reader who saw the
definitions cut at 6,000 characters. Check that class against the statement and the FULL definitions: first readings
are often too optimistic. The rubric follows this brief.

Each candidate starts with a line of `=` and has NAME, TITLE, NL, PREAMBLE+STATEMENT, every `--- DEF` module it imports
in full, and the `--- FIRST READING` (its signals and note).

For each candidate, mark the rubric's signals yourself, from scratch, then compare with the first reading:

- hard signals: `analysis`, `structure`, `long_chain`; easy markers: `standard`, `finite`, `few_defs`, `short_chain`;
  `research`.
- When unsure whether a hard signal applies, mark it.
- Work out how the Lean 4 proof with Mathlib would actually go: which definitions must be unfolded (read them in full:
  hidden fields, `noncomputable` choices, custom structures, coercions), which Mathlib lemmas exist, and how many
  genuine steps there are. Check the hypotheses: is the statement true as written? Are instance arguments or section
  variables missing or mismatched?
- `long_chain` if the proof needs four or more genuine steps or an induction with a non-trivial invariant.
- `trivial`, `uncertain`, `false_risk` as for a first reading (one standard tactic or one library lemma: trivial;
  uncertain: your class would change with something you could not settle; false_risk: looks false).
- `note`: one line (at most 220 characters): the route and what makes it easy or hard; say "confirmed" if you agree
  with the first reading, or what changed.
- `recursive_def`: true if the natural Lean proof would need to define a new recursive function of its own (a helper
  `def` by structural or well-founded recursion) because no existing definition or Mathlib function does the job.
  Induction inside a proof does not count, nor do recursive definitions already in the `--- DEF` modules. This is
  recorded only; it does not change the class. Say in `recursive_note` (one line) which helper would be needed, or
  "none".

Answer with one JSON object and nothing else, with an entry for every candidate:

{"<NAME exactly as given>": {"signals": [...], "note": "...", "trivial": false, "uncertain": false,
  "false_risk": false, "recursive_def": false, "recursive_note": "none"}}
