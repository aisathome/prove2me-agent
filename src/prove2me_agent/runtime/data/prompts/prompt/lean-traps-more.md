- **Notation that needs its namespace or its exact form:** `𝓝`, `𝓝[<] x` need `open Topology`
  ("expected token" without it); an unordered pair is `s(a, b)` (no space, a comma: `s 0 1` is "unknown
  identifier `s`" or "function expected").
- **`SimpleGraph.Walk` names:** `Walk.edges_nil`, `Walk.edges_cons` (not `nil_edges`/`cons_edges`); a walk
  is `G.Walk u v` for a `SimpleGraph` `G`, not for its adjacency function. `#check` before you use one.
- **Tactics that do not exist here:** `search`, `filter_up` ("unknown tactic"); Lean 3's `show ... from h`
  is `show ...; exact h`.

