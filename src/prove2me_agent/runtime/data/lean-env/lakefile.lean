-- The prove2me default environment (GET /api/v1/environments, 2026-10-25: Lean v4.33.1, Mathlib
-- 0df444a), laid out as prove2me's lean-setup.md describes: platform definitions in Definitions/,
-- theorem stubs in Theorems/, solutions in Solutions/; autoImplicit off, as the server elaborates.
import Lake
open Lake DSL

package «prove2me» where
  leanOptions := #[⟨`autoImplicit, false⟩]

require mathlib from git
  "https://github.com/leanprover-community/mathlib4.git" @
  "0df444a360eaa60ab8c11dca51a86af692955474"

lean_lib «Definitions»
lean_lib «Theorems»
@[default_target]
lean_lib «Solutions»
