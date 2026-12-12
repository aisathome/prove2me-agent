
## This task repairs an outline

`{sol}` is already there: the outline of an earlier task ({from_task}), not the bare statement. The steps below
blocked it; its other steps are proved or still running, and their proofs are kept: **a lemma you leave exactly as it
is (the same statement, character for character) keeps its proof**; a changed statement starts over. Change only what
the blocking steps need:

- A step that was **not proved** (its task stopped with `sorry` left or with compile errors, and nobody showed it
  false) is true as far as we know but too big for one task: replace it by 2-3 smaller lemmas, each proved by `sorry`,
  and prove the step from them in the outline in a few lines (or let `solution` use them directly).
- A step shown **false**, or that its task said is false, must go: revise that part of the plan (the step and what
  uses it) using the evidence below, and keep the rest.
- Keep `solution`'s statement exactly. The outline rules above hold for the new lemmas too.

The blocking steps:

```lean
{steps}
```

