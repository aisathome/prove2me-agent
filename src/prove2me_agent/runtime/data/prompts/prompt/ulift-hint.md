
## A counterexample when the step has universe variables

This statement quantifies over `Type {u}` (or `Sort {u}`), so its negation must give a counterexample at every
universe `{u}`. A counterexample in `Type` lifts: `ULift.{{{u}}} X` lives in `Type {u}`, and Mathlib carries most
structures across (`ULift.field`, `ULift.ring`, `ULift.fintype`, ...). Use an existing Mathlib type (`ZMod p`,
`GaloisField p n`, `FractionRing (Polynomial (ZMod p))`, `Fin n`, `ℚ`), lifted with `ULift`, and transfer what you need
(`ULift.up`/`ULift.down`, `Equiv.ulift`, `RingEquiv.ulift`). A new `inductive`, `structure`, `class` or `instance` in the
disproof file is refused by our check.

