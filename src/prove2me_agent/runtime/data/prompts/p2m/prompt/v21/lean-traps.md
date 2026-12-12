
## Lean traps seen in earlier tasks

- **Never guess a Mathlib name.** Names change between versions; earlier tasks lost rounds to
  `Function.update_ne`, `min_pos`, `le_of_not_lt`, `div_le_iff`, `le_div_iff`, `div_le_div_iff` and
  `tsum_le_tsum` ("Unknown identifier/constant" here). `#check` a name, or ask `exact?`/`apply?`, before
  you use it.
- **A big operator's body ends at the next `+` or `-`:** `∑ i, f i + g i` is `(∑ i, f i) + g i`, and the
  `i` after it is unknown. Write `∑ i, (f i + g i)`.
- **"No goals to be solved"** means an earlier tactic (`rw` tries `rfl`, `simp` may finish) already closed
  the goal: delete the tactic after it. **"`simp` made no progress"** means its lemmas do not match the
  goal as written: unfold or `rw` first, or look at the goal.
- **Indentation:** inside `have h : ... := by`, every tactic sits deeper than the `have`; a line indented
  less ends the proof ("unexpected ...; expected command").
- **Instances that do not exist:** ℕ is not a complete lattice (`sInf` on ℕ needs the `Nat.sInf_*` or
  `csInf_*` lemmas), `ℝ≥0∞` is not an additive group (its subtraction truncates), `ℝ` is no `Group` under
  `*`. "failed to synthesize" means the lemma you chose needs such an instance: pick another.
- **Direction:** `h.ne : a ≠ b` and `h.ne' : b ≠ a` for `h : a < b`; check which one the goal wants.
- **Totality conventions** can make a step false as stated: `x / 0 = 0`, `Real.log 0 = 0`, `∑'` of a
  non-summable series is `0`, and subtraction on ℕ and `ℝ≥0∞` truncates. Check the statement against
  them early; if it is false, say so and disprove it as described below.
- **A counterexample's types:** `Fin 2 : Type` does not fit a variable `Y : Type u_1`; use `ULift (Fin 2)`.

