
## A recursive helper definition

Declare every recursive helper `def` as `noncomputable def` (`noncomputable def negate : List Bool → List Bool | ...`).
Lean compiles any other recursive `def` with a partial helper `<name>._unsafe_rec`, and our check accepts only theorems
and safe definitions, so the whole file is refused ("`<name>._unsafe_rec` is not a safe definition"). A
`noncomputable section` around a plain `def` does not help. Proofs about the definition (`simp [negate]`, `induction`)
work the same.

