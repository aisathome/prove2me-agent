# Playbook: proving one prove2me statement (v4; knowledge-v17)

Each rule names the evidence it comes from: our earlier runs on prove2me statements. The file you hand in is `Solutions/Sol_<slug>.lean`; the task message
names it.

## The check command: `p2m-check`

`p2m-check` (in `~/knowledge/bin`, on your PATH) builds your solution file the way our check does and
ends with one line: `would be: proved-candidate`, `refused (sorry ×2)`, `compile_error`, `axioms`,
`not_allowed (...)` or `timeout`. Before that it prints the first 30 lines of Lean's errors and the lines that still
have `sorry`. `not_allowed` means our check would refuse a declaration of the file whatever else it says (it accepts
only theorems and safe definitions): a recursive helper must be `noncomputable def`, because Lean compiles any other
recursive `def` with a partial `<name>._unsafe_rec`, and a `noncomputable section` does not help. It also says
`not_allowed (the proof imports X)` at once, without a build, for an import our check refuses: import only `Mathlib`,
`Definitions.*`, the listed `Theorems.*`, `Init`, `Std`, `Batteries`, `Aesop`, `Qq` or `Plausible`, never `Lean` or
`Lean.*` (`omega` and `decide` come with Mathlib; an earlier run lost two rounds to `import Lean.Elab.Tactic.Omega`).

- **Run it after every write to the solution file.** Never end a turn with a file you have not checked.
  (In an earlier run: proving rounds built after 14 of 15 writes; failed open rounds after 10 of 20, and 4 of 12
  handed in a file edited after its last build.)
- **Call the shell tool with `timeout: 900000`** (milliseconds) for `p2m-check` and any `lake build`.
  A build can take many minutes, and the shell's default of 120 s cut builds short in an earlier run. If a call
  is cut anyway, or `p2m-check` says "still building" (one call waits at most 10 minutes), run it again on
  the unchanged file: the build goes on in the background and it waits for it.
- **A command past its timeout keeps running in the background** ("Command moved to the background (shell ID:
  ...)"): it is not killed, and a build there still holds the machine. Do not start the same build again; run
  `p2m-check` on the unchanged file, which waits for its own build.
- **Logs and scratch files go in the project**, never in `/tmp` (read-only here; a background build to
  `/tmp` failed in an earlier run). `p2m-check` keeps its logs in `.lake/p2m-check/`.
- "candidate" is not yet "proved": our check also compiles your file alone, with our own copy of the
  definitions, and compares the type of `solution` with the statement.

## The loop: the skeleton is there, close one `sorry` at a time in the solution file

1. **The solution file already holds the skeleton:** the preamble's lines and `theorem solution` with the
   exact statement, proved by `sorry`. Do not change the statement (its binders, their order, the
   conclusion). Run `p2m-check` first: it shows that the statement elaborates. (If the file is missing,
   write it that way within your first 5 steps. In an earlier run: 7 of 10 never wrote the file.)
2. **Split the proof into `have` steps or helper lemmas above `solution`, each with its own `sorry`**, run
   `p2m-check`, then close **one `sorry` at a time, in the solution file itself**, and run `p2m-check` after
   each. Keep at most about 5 open: close one before you open more. A step that resists is split again, in
   the file. Keep the file building with `sorry`s at every stage. (In an earlier run: a 206-line proof with 12
   `sorry`s, then 2 fix rounds without closing one.)
3. **`Scratch.lean` is for questions, not for the proof.** One `#check` or one `example` at a time. When
   something works there, your very next tool call puts it into the solution file and runs `p2m-check`.
   A lemma that exists only in `Scratch.lean` counts for nothing: our check never sees it. (In an earlier run: in 6
   rounds the model wrote scratch files and ran Lean but never wrote the solution; in 8 of 14 fix rounds the
   solution file was not touched at all. In another run: lemmas proved in `Scratch.lean` were never moved back,
   and the solution's 12 holes stayed.)
4. **Progress is the number of `sorry`s left in the solution file.** We count them after every round. If
   no `sorry` has closed for 20 steps, we remind you once. If a fix round leaves the solution file
   unchanged with its `sorry`s, the task ends there.
5. **Small edits.** Change one step, check, go on. A 145-line rewrite in one go (in an earlier run) never
   compiled; its 12–15 errors per check came from many places at once.
6. **Finish:** `p2m-check` says `would be: proved-candidate` (no `sorry` left, a clean build, only
   `propext`, `Classical.choice` and `Quot.sound` among the axioms).

## When our check sends the file back

A fix round starts with our verdict and the number of `sorry`s left, by line, against the round before.
For a file refused for `sorry`, it lists each remaining hole with its line and the goal Lean reports there
(hypotheses above `⊢`). Pick the hole whose goal looks smallest, state it as an `example` in
`Scratch.lean` if you need to search, close it **in the solution file**, and run `p2m-check`. For `compile_error` it gives Lean's first lines: fix the first error first.

## Ask Lean, not the source tree

One earlier run spent 166 of 245 tool calls grepping, `sed`-ing and `cat`-ing Mathlib's source. Lean answers
these questions faster and exactly. Put the question in a scratch file at the project root
(`Scratch.lean`; it is not checked, but it must not be under `Solutions/`), with the same imports as the
solution file, and run `lake env lean Scratch.lean` (with `timeout: 900000`):

```lean
import Mathlib
import Definitions.Def_<name>          -- the same imports as the statement (none: see "Definitions in the preamble")

open <the statement's namespaces>

#check @Finset.sum_le_sum               -- a lemma's exact statement and implicit arguments
#print SimpleGraph.Connected             -- a definition's body
example (a b : ℕ) (h : a ≤ b) : a < b + 1 := by exact?    -- Lean searches the library for you
example (s : Set ℝ) (h : s.Nonempty) : ... := by apply?   -- lemmas whose conclusion fits
example (x : ℝ) : ... := by rw?                            -- rewrites that apply
example ... := by simp?                                    -- `simp only [...]` with the lemmas it used
```

- `exact?` / `apply?` / `rw?` / `simp?` print `Try this: ...`; paste that into the solution file.
- State the exact subgoal you are stuck on as an `example` with the hypotheses it needs; search on
  that, not on the whole theorem.
- `#check` a name before you use it: names you remember are often a version old.
- A search that takes more than a minute is too general: add hypotheses to the `example`.
- Use `grep` only for the definitions in `Definitions/` (they are short) or when Lean cannot name
  what you look for.

## Keep turns short

Think in small steps: one decision, one tool call. Do not plan the whole proof before the first
check; Lean's errors are cheaper than long reasoning. (In an earlier run: turns of 8,000 or more tokens took 51%
of the model time in failed open rounds and 8% in proving rounds.)

## Rules that our check enforces

- `theorem solution` at the top level (not inside a `namespace`), with exactly the statement's binders
  in order and the same conclusion. `open <Namespace>` instead of `namespace` (the skeleton does this).
- Imports: keep the preamble's (`import Mathlib` is fine). A module that does not exist fails the build
  (an earlier run: one leaf lost its only build to an invented `Mathlib.SetTheory.Order.Basic`).
- **Definitions in the preamble.** When the statement's preamble defines what the theorem uses itself and imports no
  `Definitions` module, the definitions are in your file above the theorem; keep them as they are; there is no
  `Definitions` module for this leaf. Our check compiles your file against that preamble: a definition dropped makes
  its names unknown, a changed one changes the statement, and `import Definitions.*` fails the build (an earlier run lost
  two outlines this way). Copy them into `Scratch.lean` too, after its imports.
- Helper lemmas go above `solution` in the same file.
- Not allowed: `sorry`, `admit`, `native_decide`, `axiom`, `#eval`/`run_cmd`/`elab` and other
  meta-programming, `implemented_by`, `unsafe`, any `import Theorems.*` other than the proved Formalpedia
  results your task lists (they are in `Theorems/P2M_ALLOWED`), and string literals with `{`.
- Do not edit `Definitions/`: we check against our own copy (`p2m-check` warns if you did).
- If the statement is false as stated, prove its negation (next section), or say why in `~/NOTES.md`.

## When the statement is false: a disproof

A statement can be false as stated (a missing hypothesis, an edge case such as `n = 0`). Then a proof of
its negation is a result, and our check accepts it as **disproved**. Write it in
`Solutions/Neg_<slug>.lean` (next to the solution file): the same preamble lines, then
`theorem solution_neg : ¬ (...)` with the whole statement inside, its binders turned into `∀`:

```lean
-- the statement:  theorem foo (n : ℕ) (h : 0 < n) : n ^ 2 < 2 ^ n
theorem solution_neg : ¬ (∀ (n : ℕ) (h : 0 < n), n ^ 2 < 2 ^ n) := by
  intro h
  have h2 := h 2 (by norm_num)   -- n = 2: 4 < 4
  norm_num at h2
```

- Binders from the preamble's `variable` lines that the statement uses are binders too: put them first,
  in the order Lean adds them.
- Check it with `p2m-check Solutions/Neg_<slug>.lean`; it ends with `would be: disproved-candidate`. Our
  check then compares the type of `solution_neg` with the negation of the target, with the same rules
  (no `sorry`, only `propext`, `Classical.choice`, `Quot.sound`).
- While the file exists, our check judges it whenever the solution file does not prove the statement. If
  you change your mind, delete it.
- A belief that the statement is false is not a result: find the counterexample, then prove it in Lean.
  (One earlier attempt rewrote its solution as a counterexample with 2 `sorry`s; our check could only say
  "sorry".)
