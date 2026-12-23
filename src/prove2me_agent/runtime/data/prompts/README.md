<!-- SPDX-License-Identifier: Apache-2.0 -->
# Prompt texts

Every file here is a text a live scaffold sends a model, and nothing else: no archive, no draft, no older version.

- `<kind>.md`: a message that is one text (`first-edit.md`, `resume.md`, `go-on.md`, ...).
- `prompt/<part>.md`: the parts the first prompt is composed from (`prompt/frame.md` is the frame they fill).
- `fix/<part>.md`: the parts the fix-round message is composed from.

A file is the exact text, `{fields}` included, followed by one newline. It has no licence header (REUSE.toml covers
it), because every byte reaches the model.

## Pinned by the scaffold

A scaffold's `texts` (`../scaffolds/v22.json`) names every text it sends and pins it to a file and the file's sha256:

```json
"outline-first-edit": {"file": "outline-first-edit.md", "sha256": "d56c..."}
```

Loading the scaffold fails when a file is missing or its sha256 differs, and rendering fails for a name the scaffold
does not pin. A text a scaffold has shipped with is never edited in place.

## Changing a text

1. Add a sibling file named for the new scaffold, for example `precheck.v27.md` or `prompt/frame.v28.md`.
   Leave the old file alone.
2. Add the new scaffold's file (`../scaffolds/v30.json`, CONTRIBUTING.md, "Adding a scaffold"). Its `changes.texts`
   point the changed names at the new files (`sha256sum` gives the pins); the texts that did not change come from its
   base. A message with a changed text gets a new id in `changes.messages`.
3. Update the snapshots (`uv run pytest tests/snapshots --snapshot-update`) and read the diff: it is the change the
   model sees.

When a scaffold retires, its declaration goes, and so does every file here that no running scaffold pins (a test
fails on a file no running scaffold pins; the steps are in CONTRIBUTING.md, "Retiring a scaffold"). History is in git and in the research runtime's records.
