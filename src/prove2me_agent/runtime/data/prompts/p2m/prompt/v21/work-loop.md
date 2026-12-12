
## The work loop that worked best in earlier tasks

- **Write and check in one shell call:** write the whole file with a heredoc and run the check in the same command
  (`cat > {sol} <<'EOF'` ... `EOF`, then `&& p2m-check`), and read only its errors. Do not read the file back after
  writing it.
- **Ask Lean about names, all at once:** one `Scratch.lean` with a `#check` line for each name you intend to use, one
  run; use the ones that exist. Do not `grep` Mathlib's source.
- **Build bottom-up:** one helper lemma above the target at a time, checked before the next; let `simp`, `omega`,
  `nlinarith` and `positivity` do arithmetic and rewriting before you write `rw` chains by hand.
- Read the definitions and the file once, at the start.

