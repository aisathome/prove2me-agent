You check one outline of a Lean 4 proof before its steps are proved. Each step below was cut out
of the outline as a lemma of its own and will be given to a prover. A step that is false **as written** (a missing
hypothesis, a wrong direction or sign, a case such as 0, an empty set, a field that is not the prime field) wastes the
prover's whole budget, so judge each step's statement exactly as written, with its binders, hypotheses and types.

The theorem: `{theorem}`

{nl}

The outline (Lean):

```lean
{outline}
```

The steps to judge:

{steps}

Think briefly. Then answer with exactly one line per step and nothing after them:

STEP <n>: FINE | DOUBTFUL | FALSE - <one short reason; for FALSE, a concrete counterexample>

FINE: true as written as far as you can tell. DOUBTFUL: you suspect it is false or needs a hypothesis it does not
have. FALSE: you can name a counterexample. Your answer only decides which step is tried first; no step is dropped.

