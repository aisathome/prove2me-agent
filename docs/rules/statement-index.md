<!-- SPDX-License-Identifier: Apache-2.0 -->
# Runtime rules: the statement index's builder

Part of the [rules](../../RULES.md), which list every area's file.

## The statement index's builder (`statement_index_build.py`, `statement_keys.py`)

- the builder and the reader compute a statement's keys, constants and full-text body with one implementation
  (`statement_keys`); neither has key code of its own

  Why: a key the builder stores must be the key a task looks up: two copies that drift make the index miss silently, and
  tasks prove again what is already proved

- the keys of known statements are pinned in a test; a deliberate change is a new `STRUCT_V` or key environment and a
  rebuilt index

  Why: a key change that leaves published indexes behind must fail before it ships, not show up as fewer matches

- a test builds an index from a small export and finds its entries with the reader (exact, sig, struct, iff-half, names,
  proofs)

  Why: the contract between the two sides is checked where both live

- definitions are read before theorems, whatever the order of the export's rows

  Why: a platform constant written short in a statement resolves to its full name only when its definition is known

- a file that is missing or cannot be parsed is counted in `build.json` with example names; it never stops the build

  Why: one odd file among several hundred thousand must not cost the index

- a build reads statements and definitions only; proofs stay in the export and are fetched on demand at the index's
  commit

  Why: the proofs are most of the export's size and a task reads a handful

- the export is read in both its layouts, also mixed: flat (`Theorems/Thm_<slug>.lean`, module `Theorems.Thm_<slug>`)
  and sharded (`Theorems/hex_XX/hex_YY/Thm_<slug>.lean`, module `Theorems.hex_XX.hex_YY.Thm_<slug>`); the flat module
  name is the canonical one: an exact key names a statement's platform imports flat, a definitions module is known by
  its slug, a row's `module` is flat, and a file fetched from a sharded export gets flat import lines before it is
  written to a workspace or shown

  Why: the platform, a leaf's text and a runner's workspace name modules flat, while the sharded export rewrites the
  imports in its files: without one canonical name a leaf would never meet its own export file by exact key, and a
  workspace would hold one definition under two module names.
  Flat text and modules pass through unchanged, so an index of a flat export and its keys are what they were

- a file of the export is fetched only from a path of one of the two layouts (at most the two `hex_XX` folders above the
  file), at the index's commit

  Why: a path from an index row or a file's import line must not reach anything else

- two indexes are compared by `digest` (a sha256 per table over its rows, the build's time left out), not by the file's
  bytes

  Why: the file holds its build time and SQLite's own layout; the rows are what a lookup reads

- the export's repository, branch, environment folder and sparse paths are package data (`statement-index-inputs.json`),
  printed by `statement-index inputs`

  Why: the wrapper that clones the export and the builder that reads it must agree on the folder, and the environment in
  the paths is the one the keys are for
