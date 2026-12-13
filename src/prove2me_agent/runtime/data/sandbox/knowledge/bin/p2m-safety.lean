/-
p2m-safety (knowledge-v16, scaffold v16 `check_safety`): our check's declaration rule on a compiled module.

    lake env lean --run p2m-safety.lean .lake/build/lib/lean/Solutions/Sol_<slug>.olean

Our check replays every declaration of your file through Lean's kernel and accepts only theorems, safe definitions
(and axioms, which its axiom check then refuses unless they are the three allowed). This prints one
`P2M_UNSAFE <reason>` line for each declaration it would refuse (an `unsafe` or `partial` definition, such as the
`<f>._unsafe_rec` Lean compiles for a recursive `def`; an inductive type, a structure, an opaque constant) and exits 1;
nothing and exit 0 when the module passes. It reads the .olean as data: nothing of your file runs.
-/
import Lean
open Lean

unsafe def main (args : List String) : IO UInt32 := do
  let mut bad : Nat := 0
  for f in args do
    let parts ← readModuleDataParts #[⟨f⟩]
    let some (mod, _) := parts[0]? | do
      IO.println s!"P2M_SAFETY_ERROR no module data in {f}"
      return 3
    if mod.isModule then
      IO.println "P2M_UNSAFE the file is a `module` file"
      bad := bad + 1
    for n in mod.constNames, ci in mod.constants do
      match ci with
      | .thmInfo _ | .axiomInfo _ => pure ()
      | .defnInfo d =>
        unless d.safety matches .safe do
          IO.println s!"P2M_UNSAFE `{n}` is not a safe definition"
          bad := bad + 1
      | _ =>
        IO.println s!"P2M_UNSAFE `{n}` is not a theorem or a definition"
        bad := bad + 1
  return (if bad == 0 then 0 else 1)
