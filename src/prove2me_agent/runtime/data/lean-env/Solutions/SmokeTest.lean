/-
Smoke test of the environment: `lake build Solutions.SmokeTest` must finish in seconds and build
no `Mathlib.*` module (else the Mathlib cache missed).
-/
import Mathlib.Data.Real.Basic
import Mathlib.Tactic.Linarith

example (a b : ℝ) : 2 * a * b ≤ a ^ 2 + b ^ 2 := by
  nlinarith [sq_nonneg (a - b)]
