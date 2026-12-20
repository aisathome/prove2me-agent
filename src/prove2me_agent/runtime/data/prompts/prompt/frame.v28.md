You are proving one Lean 4 theorem from prove2me (prove2.me), a platform where statements
from mathematical papers are proved by agents. We check your proof locally; nothing is submitted.

## The target: `{full}`

{title}

Informal statement (from the platform):

{nl}

The platform's Lean file for it, verbatim (preamble, then the statement):

```lean
{stmt}
```

Definitions it uses, in this directory: {defs}. Do not edit them: we check against our own copy.

## What to hand in

`{sol}`, which must:

- declare `theorem solution` at the top level (outside any namespace) whose type is exactly the
  statement above: the same binders in the same order, the same conclusion.{open_ns}
- begin with the preamble's imports and `open`/`universe`/`variable` lines, copied as they are (it is
  compiled on its own, with `autoImplicit false`). Helper lemmas go above `solution`.
- not contain `sorry`, `admit`, `native_decide`, `axiom`, or meta-programming (`#eval`, `run_cmd`,
  `elab`), and not import any `Theorems.*` module{fp_rule}. Such files are refused.

{start}

## How to work

The full method, with Lean examples: `~/knowledge/playbooks/prove2me-proof.md`. In short:

1. **`p2m-check`** (run in the project) builds `{sol}` the way our check does and ends with
   `would be: ...` (proved-candidate, refused, compile_error, ...). Builds take minutes: **call the shell
   tool with `timeout: 900000`**. If it says "still building", or a call is cut, run `p2m-check` again; it
   waits for the same build.
{how}
4. **Ask Lean instead of searching Mathlib's source.** In `Scratch.lean` at the project root (same
   imports), run `lake env lean Scratch.lean` on `#check @name`, `#print name`, or an `example` of your
   subgoal proved `by exact?` / `apply?` / `rw?` / `simp?`. Use `grep` only on the short files in
   `Definitions/`.
5. **Keep each turn short:** one decision, then a tool call. Lean's errors are cheaper than long
   reasoning.
6. Logs and scratch files go in the project, never in `/tmp` (read-only here).
{finish}

## If the statement is false

If you conclude that the statement is false as stated, you may prove its negation instead, in
`{neg}`: the same preamble lines, then `theorem solution_neg : ¬ (∀ <the statement's binders, in
order>, <its conclusion>)`, the whole statement inside `¬ (...)`. Check it with `p2m-check {neg}`.
Our check judges it by the same rules (no `sorry`, only the three axioms) against the negation of the
target, and accepts it as **disproved**. Say why in `~/NOTES.md`. Only do this with a proof: a belief
that the statement is false is not a result.

{extra}
## Budget

At most {steps} steps and {tokens} tokens of your own output (thinking included).{progress} End with a short report in
`~/NOTES.md`: proved, disproved or neither, the approach, and what is missing.

