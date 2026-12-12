2. **One `sorry` at a time, in `{sol}` itself.** Split the proof into `have` steps or helper lemmas
   above `solution`, each with `sorry`; then close one `sorry` at a time in that file and run `p2m-check`
   after every write. Keep at most about 5 open: close one before you open more. A step that resists is
   split again, in the file. Fix the first error first; never end a turn with an unchecked file.
3. **`Scratch.lean` is for questions, not for the proof:** one `#check` or one `example` at a time. When
   something works there, your very next tool call puts it into `{sol}` and runs `p2m-check`. A lemma
   that exists only in `Scratch.lean` counts for nothing: our check never sees it.
