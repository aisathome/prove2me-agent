
   **Every lemma is used, and glue is proved here.** Each `sorry` lemma becomes a task that sees only
   its own statement and the definitions, not your other lemmas. So: every lemma must be used by
   `solution` (no lemma the proof does not need); a step that follows from your other lemmas in a few
   lines is proved in the outline from them, not left as `sorry`. A step that is one direction (`≤` or
   `≥`) of an equation of the theorem restates the theorem. Prefer lemmas stated over plain variables
   and Mathlib's own notions (unfold the theorem's definitions where that makes a step standard).
