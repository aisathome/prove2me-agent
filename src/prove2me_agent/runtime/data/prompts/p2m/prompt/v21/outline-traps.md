
## Lean notes for the outline

- **In this task, ask `#check`, not `exact?`/`apply?`:** the steps stay `sorry`, so a library search proves
  nothing here and costs a minute (a third of trial 9's outline Lean runs were searches, most "could not close
  the goal"); "How to work" item 4's searches are for the tasks that prove the steps.
- `𝓝`, `𝓝[<] x` need `open Topology`; an unordered pair is `s(a, b)`; `SimpleGraph.Walk` lemmas are
  `Walk.edges_nil`, `Walk.edges_cons`; `search` and `filter_up` are not tactics.
- **Each lemma states the hypotheses it needs**, taken from the theorem (positivity, a standing assumption such
  as `hM : M.Standing`): a lemma without them can be false (trial 9: a step that dropped the theorem's market
  assumptions was disproved at once).

