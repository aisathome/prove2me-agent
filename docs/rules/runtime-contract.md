<!-- SPDX-License-Identifier: Apache-2.0 -->
# Runtime rules: the contract

Part of the [rules](../../RULES.md), which list every area's file.

## Runtime rules

Every rule the proving runtime applies to a prove2me task under scaffold v22, with the reason for it.
The numbers are in one place, v22's *declaration* (`p2m-runtime scaffold show v22`:
`src/prove2me_agent/runtime/data/scaffold-root.json`, which v22 changes nothing of); the rule column names the key.
The declaration is complete: every key is required, an unknown key is refused, and nothing in the code supplies a value
it lacks.
A leaf is proved in parts: an *outline* task writes the proof's plan as lemmas proved by `sorry`, each lemma becomes a
*hole* task, the gaps that cannot be cut out go to one *in-place* (rest) task, and an *assembly* puts the proved parts
together.
Round 1 is a task's main model session; a *fix round* is a short session after it, started from our check's verdict.

The texts, the contract, the session, its watches, the rounds and the check are in this package now (`templates.py`,
`prompts.py`, `scaffold.py`, `spec.py`, `session.py`, `watches.py`, `rounds.py`, `check/`, the outline's part of
`holes/`); the leaf's decisions are named here by the module that will hold them.

## The contract (`spec.py`, `scaffold.py`, `templates.py`)

- a task spec must validate against `data/task-spec.schema.json` (version 2, a running scaffold: the names filled in
  from the registry, `p2m-runtime spec schema`) or the task is refused before any work

  Why: a runner that guesses a missing field runs a different experiment than the one posted

- the spec's `pins` (harness, claim kind, scaffold, spec version, statement index) must match the runner, or the task is
  given back

  Why: a task run with another harness or index is not comparable, and another runner may have the right one

- the running scaffolds are the files of `data/scaffolds/` (`scaffold.SCAFFOLDS`, the one list): each states its base
  (the root, `data/scaffold-root.json`, or an earlier running scaffold) and only the keys it changes;
  `scaffold.declaration` resolves it to the complete declaration, which is validated against `data/scaffold.schema.json`
  at load, and each running scaffold's resolved declaration is a committed snapshot
  (`tests/snapshots/test_scaffold_declarations.py`)

  Why: a default or an inherited setting is how a run silently used another version's texts: the resolved declaration is
  complete and checked, and any change to a scaffold's lineage shows in its snapshot; a file that states only what
  differs is the scaffold's whole change, so a new scaffold edits no other file

- a new feature key gets its off value once, in the root; no scaffold's file names it until one turns it on
  (`tests/unit/test_runtime_scaffold_files.py` fails on a switch the root turns on)

  Why: a key added to every shipped file was an edit of every shipped scaffold

- a scaffold no lane runs is retired (`scaffold.RETIRED`: v23 to v26): its declaration, the texts only it pins, its
  tests and its expected files are deleted, and so is every feature no running scaffold turns on, with its schema key (a
  test fails on a switch every running scaffold declares off).
  A spec, plan or claimed task that names a retired scaffold is refused with a message that says it is retired; old
  records that name one are still read (the summary, the task list, reconcile, the ledger's rule lines)

  Why: each scaffold kept costs every later change its tests, snapshots and replay oracles, and a feature nothing runs
  is code that is read, typed and tested for no task; history is in git and in the records

- every text a scaffold's messages are rendered from is pinned in its declaration by file and sha256 (`texts`); loading
  fails when a pinned file is missing, is not named `<name>.md` or `<name>.vN.md`, or has another sha256, and rendering
  fails for a name the scaffold does not pin

  Why: a text edited under a scaffold that shipped with it would run another experiment under the same name

- a template is a file under `data/prompts/`; a missing field or an extra field raises

  Why: a message with a hole in it, or with another task's text, must stop the run, not reach the model

- a later scaffold that changes a text adds a sibling file (`precheck.v27.md`) and its own file pointing at it, with a
  new id for that message in `messages`; the old file stays as long as a shipped scaffold pins it

  Why: a shipped scaffold keeps sending the words it was measured with, and a run's record still says which text was
  read

- `data/prompts/` holds only files a shipped scaffold pins: when a scaffold retires, the files no remaining scaffold
  pins are deleted (a test fails on an unpinned file)

  Why: the folder is what the live scaffolds send, not an archive; history is in git and in the research runtime's
  records

- the outline gate's least number of steps is the spec's `outline_min_holes`

  Why: the plan decides how far a leaf is split; the runtime keeps no second value that could disagree
