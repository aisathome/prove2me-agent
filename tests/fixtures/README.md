<!-- SPDX-License-Identifier: Apache-2.0 -->
# Replay recordings

Two recorded selections (trials 31 and 32, 2026-12-10) let `tests/test_replay.py` (and a few tests in
`test_headless.py` and `test_units.py`) run this package on the inputs those runs started from, offline, and compare
its decisions with theirs.

- **A summary of what the replays must decide is in git:** `tests/expected/t31.json` and `t32.json`, about 40 lines
  each (below). No creator appears in them.
- **The inputs and the full decisions are not in git.** They are the asset `fixtures-vN.tar.gz` of the pre-release
  `fixtures-vN` of this repository. `tests/fixtures.lock` names the version and its sha256.

## The summary and the detail

`tests/expected/<trial>.json` holds:

- `start`, the time the recorded run started (the replay runs at it);
- `lane` and `moderate_hard`, the leaves by name;
- `counts`: the eligible pool, the ranked rows, the rows looked up, the candidates among them, those read, the classes
  of those read, and how many are checked, parent-checked, orphans and usable;
- `prescreened` and `skips`, the pre-screen and skip counts by reason (trial 32 also keeps `recorded_skips`, below);
- `digests`: the sha256 of each long list, `eligible` (the pool in order), `ranked` (the lookup order) and `items`
  (every candidate's reading outcome and flags). Each digest is taken of compact JSON with sorted keys, UTF-8, the
  candidates sorted by id (`recordings.canonical`).

The lists themselves are in the bundle as `expected-detail/<trial>.json`, pseudonymised like the rest. The tests
compare the summary exactly and each digest with the replay's. When a digest no longer matches, the test loads the
detail with that digest and prints what differs: the ids that entered, left or moved, and the candidates whose fields
changed with the old and new values, the first 10 of each with their counts. It takes the detail from the bundle, or
else from the copy `update-expected` writes to `work/recordings/expected-detail/`. Without either, it says the digest
differs and that there is no list to compare with.

`test_expected_counts_match_the_recorded_runs` needs only the summaries, so it runs without the recordings too.

## How the tests get them

On first use `tests/recordings.py` downloads the locked asset, checks its sha256 and unpacks it into
`tests/fixtures/cache/<version>/` (git-ignored). It downloads over HTTPS when `GH_TOKEN` or `GITHUB_TOKEN` is set,
and otherwise with `gh` if `gh auth login` was done. The repository is private, so either way needs read access to
it. CI uses the job's own token and caches the folder by the lock's hash.

Offline or without access, the tests that need a recording skip and give the reason; the unit tests still run. In CI,
`P2M_RECORDINGS_REQUIRED=1` turns that skip into a failure. `P2M_RECORDINGS=DIR` replays from a folder holding `t31/`
and `t32/` (and, for the diffs, `expected-detail/`) instead of the download.

## What a trial's folder holds

| file | what |
|---|---|
| `settings.json` | the trial's settings |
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

`tools/fixtures.py publish` then makes the bundle from that export in five steps:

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
3. **Prune.** The replay tests run once on the result with `tools/fixtures_trace.py`, which records every key and
   item the package reads. Everything never read is dropped. A list or dict whose size or keys were taken keeps all
   its entries, and an unread value there becomes `null`.
4. **Pseudonymise.** Every creator name and account becomes a code `creator-NNN`. This covers the creator, submitter
   and reviewer fields, the creator counts' keys, and reviewer ids. Where a name occurs as a word in other text,
   such as a username that is also a mathematician's name in a theorem name, it becomes `cNNN` padded with `x` to the
   same length, so no length the screens or the pre-rank measure moves. The same code is used in every file of both
   trials and in `tests/expected/`.
5. **Check and replay.** The pseudonym check runs (below). Then the bundle must replay to exactly the decisions of
   the full export, and the tests must pass on it with nothing skipped. Only then is anything released.

If a change to the package makes it read something the bundle left out, the replays fail. Publish a new version from
the full export then.

**Trial 32 differs on purpose.** Its recorded lookups ran under the earlier rule that any submission drops a leaf. That
run skipped 12 candidates whose only submission was one failed attempt (`recorded_skips` in `t32.json`: closure 27,
submitted 12). The rule in force now drops a leaf only for an accepted or pending submission, and those 12 were read
afterwards under it. The replay uses the rule in force. It skips none as submitted, reads the 12 (none is easy or
moderate) and reaches the same usable leaves, lane and moderate-hard leaves as the final recorded state.

## Commands

```sh
uv run python tools/fixtures.py update-expected
```

Re-runs both replays on the locked bundle (or on `P2M_RECORDINGS`) and rewrites the summaries in `tests/expected/`,
keeping each file's `start` and notes. It writes the full decisions to `work/recordings/expected-detail/`
(`--detail DIR` for another folder) and prints, for each digest that changes, the same diff the tests print. Use it
when a change to the selection is meant to change its decisions, and review that output and the summaries' diff.
Until the next version is published, the bundle's detail belongs to the old summaries; the tests then diff against
the local copy.

```sh
uv run python tools/fixtures.py publish v2
```

Builds a new version from the full export in `work/recordings/t31/` and `t32/` (git-ignored; `--from DIR` for
another folder), as above, with the full decisions of the replays in `expected-detail/`. The pseudonym check covers
them too. Then it creates the pre-release `fixtures-v2` with the tarball, rewrites the summaries in
`tests/expected/` and `tests/fixtures.lock`, and prints the sizes. `--dry-run` builds and checks without releasing;
the result stays in `work/fixtures/v2/`. Commit the lock and `tests/expected/`.

The codes are kept in `work/recordings/pseudonyms.json` (local, never committed or released), so a creator keeps the
same code from one version to the next. A new creator gets an unused code at random, so a code says nothing about a
name.

```sh
uv run python tools/fixtures.py check [DIR]
```

The pseudonym check on its own, for a bundle folder (default: the locked one, downloaded if needed) with its
`expected-detail/`, and `tests/expected/`. It reads the real names and account ids from the full export and fails,
without printing any of them, if:

- a creator field holds anything but a code;
- a whole value or key equals a name;
- a name of 4 or more characters occurs as a word anywhere;
- an account id or an e-mail address occurs anywhere.

Shorter names are matched as whole values only, since as words they would match ordinary Lean identifiers.
