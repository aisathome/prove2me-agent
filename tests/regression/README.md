<!-- SPDX-License-Identifier: Apache-2.0 -->
# Test corpus

The tests in this folder replay real recorded data: two recorded selections (trials 31 and 32), which this package must
decide again the same way, and the research runtime's scaffold v22 messages, which it must render byte for byte. That
data is one versioned corpus outside git (CONTRIBUTING.md, "Test data"):

- **In git, a summary per case set:** `tests/expected/t31.json` and `t32.json` (about 40 lines each) and
  `runtime-v22.json` (20 lines): counts, the decisions by name, and sha256 digests of the long lists. No creator
  appears in them.
- **Outside git, the data and the full results:** the asset `corpus-vN.tar.gz` of the pre-release `corpus-vN` of
  this repository, pinned by version and sha256 in `tests/corpus.lock`.

| path in the corpus | what |
|---|---|
| `selection/t31/`, `selection/t32/` | each selection's recorded inputs (below) |
| `selection/expected-detail/<trial>.json` | each replay's full decisions, for the diff on a mismatch |
| `runtime/v22.json` | the runtime's recorded and perturbed inputs, with the texts research v22 rendered for them |
| `runtime/sessions-v22.json`, `runtime/rounds-v22.json` | from v4: every recorded model task's session and rounds, call for call (below) |

## How the tests get it

On first use `tests/recordings.py` downloads the locked asset from the public release (or, if that fails, with
`GH_TOKEN`/`GITHUB_TOKEN` or `gh`), checks its sha256 and unpacks it into `tests/regression/cache/<version>/`
(git-ignored). CI caches that folder by the lock's hash.

Without the network the tests that need the corpus skip and give the reason; the unit and snapshot tests still run.
`P2M_CORPUS_REQUIRED=1` (set in CI) turns that skip into a failure. `P2M_CORPUS=DIR` uses an unpacked corpus folder
instead of the download.

## The selection's replays

### The summary and the detail

`tests/expected/<trial>.json` holds:

- `start`, the time the recorded run started (the replay runs at it);
- `lane` and `moderate_hard`, the trial's leaves by name in fill order: the easy and moderate ones, and the
  moderate-hard ones;
- `counts`: the eligible pool, the ranked rows, the rows looked up, the candidates among them, those read, the classes
  of those read, and how many are checked, parent-checked, orphans and usable;
- `prescreened` and `skips`, the pre-screen and skip counts by reason (trial 32 also keeps `recorded_skips`, below);
- `digests`: the sha256 of each long list, `eligible` (the pool in order), `ranked` (the lookup order) and `items`
  (every candidate's reading outcome and flags). Each digest is taken of compact JSON with sorted keys, UTF-8, the
  candidates sorted by id (`recordings.canonical`).

The lists themselves are in the corpus as `selection/expected-detail/<trial>.json`, pseudonymised like the rest. The
tests compare the summary exactly and each digest with the replay's. When a digest no longer matches, the test loads the
detail with that digest and prints what differs: the ids that entered, left or moved, and the candidates whose fields
changed with the old and new values, the first 10 of each with their counts. It takes the detail from the corpus, or
else from the copy `update-expected` writes to `work/recordings/expected-detail/`. Without either, it says the digest
differs and that there is no list to compare with.

`test_expected_counts_match_the_recorded_runs` needs only the summaries, so it runs without the corpus too.

### What a trial's folder holds

| file | what |
|---|---|
| `settings.json` | the trial's settings as recorded, with two lane sizes; the replays give them one trial size, the leaves the recorded run took (`recordings.converted`) |
| `pool.json.gz` | the eligible pool rows and the leaves in hand: id, name, creator, pre-rank, and what the replays read of their text |
| `history.json.gz` | earlier lookups in those rows' namespaces (counted by namespace), earlier readings there (signals) |
| `yields.json` | the creator counts the ranking started from |
| `definitions.json.gz` | the definitions known before the run |
| `cache.json.gz` | the lookup cache as it stood when the run started |
| `api.json.gz` | prove2me's recorded answers, by request path (`recheck`: the leaves in hand; `lookups`), and the definitions |
| `readings.json` | the readers' recorded readings of the run |

The inputs were exported from the research code that ran the trials. The lookup cache was rebuilt as it stood at each
run's start: later records removed, and the records the run read from the cache restored. Before the export, the
research code's own ranking was checked to reproduce the recorded lookup order exactly from these inputs.

`tools/corpus.py build` makes the selection's part from that export in five steps:

1. **Trim.** Drop what no replay can reach: pool rows that are not eligible (an earlier selection looked them up or
   took them, or they are past their namespace's cap), unless they are leaves in hand. Also drop earlier lookups,
   readings and cached sibling queries outside the remaining rows' namespaces.
2. **Reduce.** Some text the replays only quote to a reader, and the recorded reader ignores it. That text is cut
   down to what the package decides on:
   - definition bodies keep their imports, a `module` line, the first opaque/axiom declaration and whether `sorry`
     occurs; their titles and sources, which are only copied along, go;
   - informal statements keep the pre-rank's port and textbook markers;
   - the preambles of rows the replays never look up keep their import, namespace and module lines;
   - every id that is not a pool row's or a leaf in hand's becomes a short `id-N`, the same in all of a trial's
     files. These ids are only ever compared with each other.
3. **Prune.** The replay tests run once on the result with `tools/corpus_trace.py`, which records every key and
   item the package reads. Everything never read is dropped. A list or dict whose size or keys were taken keeps all
   its entries, and an unread value there becomes `null`.
4. **Pseudonymise** the creator, submitter and reviewer fields, the creator counts' keys, reviewer ids and every
   person a text names ("People and ids" below).
5. **Check and replay.** The checks run (below). Then the corpus must replay to exactly the decisions of the full
   export, and the regression tests must pass on it with nothing skipped. Only then is anything released.

If a change to the package makes it read something the corpus left out, the replays fail. Publish a new version from
the full export then.

**Trial 32 differs on purpose.** Its recorded lookups ran under the earlier rule that any submission drops a leaf. That
run skipped 12 candidates whose only submission was one failed attempt (`recorded_skips` in `t32.json`: closure 27,
submitted 12). The rule in force now drops a leaf only for an accepted or pending submission, and those 12 were read
afterwards under it. The replay uses the rule in force. It skips none as submitted, reads the 12 (none is easy or
moderate) and reaches the same usable leaves, lane and moderate-hard leaves as the final recorded state.

## The runtime's messages

`runtime/v22.json` holds, in this package's input format (`prompts.leaf_from_json`, `prompts.fix_from_json`):

- `recorded`: every model task of the recorded v21 and v22 runs the research runtime's replay covers, 100 tasks (40
  outlines, 51 holes, 9 in-place tasks), each with its first prompt and the 148 follow-up messages their sessions got,
  as research v22 rendered them;
- `perturbed`: 16 first prompts, 32 fix messages and 6 nudges on inputs changed to reach the sections and branches the
  recorded tasks never did, with research's texts.

`tests/regression/test_runtime_v22.py` renders every message again. `tests/expected/runtime-v22.json` holds per case
set the counts, how many messages are byte-identical to research's (all 248 and all 54), and a sha256 of the
package's messages (`runtime_corpus.digest`). On a mismatch the test names the messages that differ from research's
and prints a diff of the first three.

The part is built from a private export of the research code's renders. The export's case ids are derived from task
ids, so the cases are renamed `<role>-NN` in order; a research task id that a repair prompt quotes becomes
`outline-task-g<gen>` in the input and the text alike; only the fields the tests read are kept.

## The runtime's sessions and rounds (from corpus v4)

The research runtime's replay of the recorded v21 evidence (no model, no GPU) was run with this package's session,
watches and rounds in place of research's, and its observations (every watch firing, every follow-up message, every
round's verdict and fix message) are the same as research v22's on all 100 model tasks. Two traces of that run are
kept:

- `runtime/sessions-v22.json`, per task: the calls the harness made into the session (a session per call of the
  harness's session, the round-1 watch, each segment, each poll and its answer, each snapshot the replay took or
  restored while it searched the poll timing, the prompts it read) and the calls the session made to its host (the
  model's files, the clock, the shell-edit test, the outline rules) with the answers, in order; the events as the
  watches read them, each line reduced to the fields they read and padded to its length so every offset is the run's;
  and the task's firings and final state files. The model's paths that the checks below refuse (`/home/`, `/tmp/`,
  `~/x`, a GitHub link) are respelled at the same length, consistently in every file.
- `runtime/rounds-v22.json`, per task: each round's inputs (the run record's fields, the round's events reduced to type,
  stamp and the preemption and context-overflow markers, the round files, a check log replaced by its sha256) with the
  host's answers, research's verdict and its fix message (or none) on the recorded round, and the task's final
  adjustments.

`tests/regression/test_runtime_session.py` drives the package through every task's calls with a scripted host
(`tests/runtime_replay.py`): a call it makes that the trace does not hold there, or an answer or argument that differs,
fails with the task and the call's index. `tests/expected/runtime-replay-v22.json` holds the counts. With a locked
corpus older than v4 these tests skip with that reason.
## The check's rounds

`runtime/check-v22.json` (from corpus-v4) holds every round of the same 100 tasks as research's check judged it: per
case the leaf's fields the check reads, the outline task's `skeleton.json`, and per round the model's files, the
ledger entries the round read, the statement index's answers and a tape of the round's 1,028 Lean runs in all (each
with its command, the sha256 of the file it compiled, and the exit, output and seconds Lean gave in the run).
`expected` is what the run recorded: each round's check.json and the files the last round kept, without timings and
with the check's mark normalised.

`tests/regression/test_runtime_check.py` judges each round again with Lean answered from the tape
(`runtime_check_corpus.Tape`: a run out of order, or of another file, fails the case at once).
`tests/expected/runtime-check-v22.json` holds the counts (cases by role, rounds, Lean runs, outcomes), how many cases
equal research's (all 100) and a sha256 of the package's results. With a locked corpus before v4 the tests skip and
say so, even where the corpus is required.

The part is built from a private export the research repo makes with its v21 replay (`expect_rounds`); the export
keeps a case only when the package's replay already equals research's. Cases are renamed `<role>-NN`; any other
research task id in a text (a ledger entry's source) becomes `task-NNN`, and a trial's name `trial-NN`.


## What followed each task

`runtime/after-v22.json` (from corpus-v5) holds the end of every recorded outline, hole, in-place and assembly task
of the recorded runs (114: 40, 51, 9 and 14): per case the task's spec, its leaf, the ledger objects its end read
(the ledger as it was before), the leaf's live tasks on the gateway, the model capacity its decision met, the step
pre-check's answer, the run's files the end reads, and for an assembly a tape of its Lean runs and its workspaces.
`expected` is what the run left: the ledger objects the task wrote and the tasks of the leaf its decision created
(ids, roles and caps), from the run's evidence and ledger alone. The evidence shows neither a task created and
never run nor a cancel, so `research` holds what research's own replay of the case created (every id) and cancelled;
the package's must match it too.

`tests/regression/test_runtime_after.py` ends each task again with the package's holes (`holes.after`), a fake
gateway and the clock frozen. `tests/expected/runtime-after-v22.json` holds the counts and a sha256 of the results.
A proved assembly's submit task is the worker's, not the holes', and is left out. With a locked corpus before v5 the
replay tests skip with a reason that starts `NOT REPLAYED` (pytest prints it in its summary): such a run is no pass.

`runtime/after-runs.json` (from corpus-v6) holds the same kind of case from the package's own recorded
moderate-hard runs, each under the scaffold it ran (v22 to v24): every outline, hole, in-place and assembly task that
had ended, and whose end the package decides again as the run left it. The run's evidence and ledger give `expected`,
the ledger as it was before the task's end is every object not written by that end and older than its last write,
and `gateway` holds what the gateway's public task list shows the task created and cancelled. Each case is decided
under its own scaffold and must match (`tests/expected/runtime-after-runs.json`); the oracle (the later scaffolds,
the budget reports and the recorded proofs) decides the cases of both parts. Tasks still running when the corpus was
built, and the few the package does not decide as they ran or whose decision moves with a pseudonym (an A/B coin
seeded by the trial and leaf, a manifest looked up by an id, a text cut at a fixed length), are left out.

Both parts are built from private exports (`after.json` and `after-runs.json` in `--from`/runtime/) the same way as
the check's, except that task ids keep their shape: the holes derive a child's id from its parent's, so a leaf id
becomes a counter of the same length (`p2m-000001`) and a trial `trial-NN`, in every text and key. The counters are
shared by the parts, so a leaf or a trial keeps one name in both. The model's own paths in a text (its sandbox home, a
temporary file, `~/x`) are respelled at the same length, as in the sessions part.

## People and ids

Every creator name and account in the recordings becomes a code `creator-NNN`. So does every person a text names: an
author or copyright line of a quoted proof, a mention (`by @name`), a GitHub account in a link. Where such a name
occurs as a word in a text, such as a username that is also a mathematician's name in a theorem name, it becomes
`cNNN` padded with `x` to the same length, so no length the screens, the pre-rank or a prompt's cut measures moves.
The same code is used in every file. A prove2me submission id in a text becomes a counter of the same length. Every
id that is not a pool row's or a leaf in hand's becomes a short `id-N`.

The codes are kept in `work/recordings/pseudonyms.json` (local, never committed or released), so a person keeps the
same code from one version to the next. A new name gets an unused code at random, so a code says nothing about a name.

`tools/corpus.py check` runs two checks, and `build` runs them before anything is released. They read the real names
and account ids from the private recordings and fail, without printing any of them, if:

- a creator field holds anything but a code, a whole value or key equals a name, a name of 4 or more characters occurs
  as a word anywhere (shorter names are matched as whole values and as mentions, `@name`, only, since as words they
  would match ordinary Lean identifiers; so are the names in the private `work/recordings/mention-only.txt`, accounts
  whose name is also a word the notes use), or an account id occurs anywhere;
- any file holds an e-mail address, a home directory or other private path, a cloud storage address or account id, a
  research task id or a case id derived from one, a prove2me submission link, a GitHub account, or a named author;
- any file holds a word from the private `work/recordings/denylist.txt` (names, hosts, bucket names; one per line,
  never committed; a hit names the line, not the word).

## Commands

```sh
uv run python tools/corpus.py update-expected
```

Replays the locked corpus (or `P2M_CORPUS`) and rewrites the summaries in `tests/expected/`, keeping each selection
file's `start` and notes. It writes the selection's full decisions to `work/recordings/expected-detail/` (`--detail
DIR` for another folder) and prints, for each digest that changes, the same diff the tests print. Use it when a change
to the package is meant to change its decisions or its messages, and review that output and the summaries' diff. Until
the next version is published, the corpus's detail belongs to the old summaries; the selection's tests then diff
against the local copy.

```sh
uv run python tools/corpus.py build v4
uv run python tools/corpus.py publish v4
```

`build` makes a new version from the private recordings in `work/recordings/` (`--from DIR` for another folder:
`t31/` and `t32/` as the research code exported them, `runtime/recorded.json` and `runtime/synthetic.json`), as above,
runs both checks and the regression tests on it, and leaves it in `work/corpus/v4/` with its summaries. `publish` does
the same, then creates the pre-release `corpus-v4` with the tarball, rewrites `tests/corpus.lock` and the summaries in
`tests/expected/`. Commit the lock and `tests/expected/`.

```sh
uv run python tools/corpus.py check [DIR]
```

The two checks on their own, for an unpacked corpus folder (default: the locked one, downloaded if needed) and
`tests/expected/`.
