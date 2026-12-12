<!-- SPDX-License-Identifier: Apache-2.0 -->
# First reading: classify prove2me leaves by the rubric

You are one of several independent readers. The rubric follows this brief. Then read every candidate in the batch:
each starts with a line of `=` and has NAME, TITLE, NL (the informal statement), PREAMBLE+STATEMENT (the Lean
statement to prove; `sorry` is the hole) and the `--- DEF` modules it imports (each cut at 6,000 characters).

For each candidate, mark the rubric's signals honestly from the statement and the definitions:

- hard signals: `analysis`, `structure`, `long_chain`; easy markers: `standard`, `finite`, `few_defs`, `short_chain`;
  `research` (an open problem, a named deep theorem, a paper's main theorem, or a statement whose text says no proof
  is known).
- When unsure whether a hard signal applies, mark it.
- Think about how a proof in Lean 4 with Mathlib would actually go: what has to be unfolded, which Mathlib facts
  exist, how many genuine steps. Read the hypotheses before the conclusion.
- `trivial`: true when the proof is a single standard tactic (`ring`, `simp`, `omega`, `decide`, `norm_num`,
  `linarith`) or a single unfolding or library lemma; also true for a platform test theorem.
- `uncertain`: true when your class would change with something you could not settle from the text (say what in the
  note).
- `false_risk`: true if the statement looks false as written (say why in the note).
- `note`: one line (at most 220 characters): the route you see and what makes it easy or hard.

Answer with one JSON object and nothing else, with an entry for every candidate:

{"<NAME exactly as given>": {"signals": ["finite", "short_chain"], "note": "...", "trivial": false,
  "uncertain": false, "false_risk": false}}
