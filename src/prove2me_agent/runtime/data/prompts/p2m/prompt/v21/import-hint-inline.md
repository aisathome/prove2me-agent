
## Imports and the definitions

{where}

Our check compiles your file alone against the statement's preamble: without these definitions a name such as {first}
is unknown, and a changed one makes `solution` a different statement. Do not import `Definitions.*`: no such module
exists here, and the import fails the build.

Import only `Mathlib`, the `Theorems.*` modules listed for this task, and `Init`, `Std`, `Batteries`, `Aesop`, `Qq` or
`Plausible`. Never import `Lean` or `Lean.*`: `omega`, `decide`, `simp` and every other tactic come with `Mathlib`
already, and our check refuses a file that imports anything else ("the proof imports Lean.Elab.Tactic.Omega").

