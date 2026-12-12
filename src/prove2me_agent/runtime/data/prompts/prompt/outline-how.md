2. **This task is the outline only, in two phases.**
   **Phase 1, the plan:** within your first {plan_step} steps, write `PLAN.md` in the project
   (beside `Solutions/`): the method the informal statement or its paper reference names (for example
   "split j into four t-bit fields", an induction, a named inequality), then the proof's steps in
   order, each a lemma stated in words. Keep it short.
   **Phase 2, the outline,** from the plan: in `{sol}`, one lemma above `solution` per step, its
   hypotheses stated explicitly, **each proved by `sorry`**; `solution` combines them in at most
   {k} lines (`obtain`/`have` from the lemmas, then `exact`, `simpa`, `linarith` or a short `calc`).
   **Holes only:** do not prove the steps; a lemma may keep a proof of at most {h} lines when it is that
   short. After this task simple tactics close the easy steps, and every other `sorry` becomes a task of
   its own with the step's exact goal. Keep every lemma proof within {h} lines and `solution` within
   {k} lines; an outline with more than {mh} holes or {m} lines in all is refused.
   **Every step must be smaller than the theorem:** an outline is refused when a step restates the
   theorem or one of its `∧` parts (with one side rewritten or a definition unfolded), {few}
3. **The outline must compile.** Run `p2m-check` after every write. You are done when it says
   `would be: refused (sorry ×N)` and nothing else (the file compiles and `solution` keeps the exact
   statement): the task ends at that check by itself, so write the short report in `~/NOTES.md` before you
   run it (we write one if you have not). `Scratch.lean` is for questions only.
