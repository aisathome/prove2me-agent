<!-- SPDX-License-Identifier: Apache-2.0 -->
# The selection

How to run a selection, its settings and state, the catalog, the readers and the automatic selection.
The overview and the commands are in the [README](../README.md); every rule and its reason is in
[RULES.md](../RULES.md).

## Running a selection

The steps stop loudly rather than go on with less than they were asked for.
`refresh` exits with status 4 when a chosen leaf is no longer clean (it still saves what it fetched): choose again with
`run`.
`write` exits with status 3, and writes nothing, when the trial is short of `selection.leaves` or when the request
budget ran out before every leaf in hand was rechecked (`unchecked` in `result.json.gz`: those leaves were dropped, not
found wanting); give `--allow-short` to write such a proposal on purpose (a `--dry-run` writes it and says so).
`close` refuses a run with no proposal (`proposal/selection.json`, written by `write` without `--dry-run`), and one
written from another `result.json.gz` than the run holds now (`result_sha256` in the proposal): a fold without the right
one would record the trial as folded with the wrong leaves taken, or none.
A resumed `run` whose budget ran out in the recheck keeps the leaves it could not recheck out, whatever an earlier
attempt saw.

`run` needs no one at the keyboard once started: it rechecks the leaves in hand, ranks the pool, looks up, has every
candidate read and every easy/moderate reading checked, parent-checks the moderate-hard candidates a short trial needs,
chooses, and writes `runs/t33/dry-run/` (`selection.json`, `proposal.md` with the wall time and the reader calls per
stage, and the plans, all marked as a dry run).
It saves what it learns as it goes; if it stops (a crash, a busy reader, a spent budget), the same command resumes it,
reusing the lookup cache and every finished reading.
Nothing is posted anywhere.

The settings file is checked against `src/prove2me_agent/selection/data/settings.schema.json`; `examples/settings.json`
(trial 32's, with one trial size) is a complete example.
The keys the selection reads are required: one left out stops the run with an error naming it.
`selection.leaves` is the trial's size and `selection.reserves` the leaves kept in reserve; `selection.per_source` is
the most easy and moderate leaves one paper gives (a moderate-hard leaf is always its paper's only one).
`selection.max_closure` is the most definition modules a candidate's whole import closure may have (4 when left out; the
proposal records it, and `p2m-runtime trial write` checks the leaves against it again).
`selection.source` says where the new leaves come from: `pool` (the default) or `catalog` (below, "The catalog").
One run gives the whole trial, whatever its mix of classes, and the proposal counts each class and the shortfall.
Settings written for two separately sized lanes (`selection.lane` with `lanes.moderate_hard.leaves`) are refused with a
message that says so; the runtime still posts a trial approved under them.
Put your own prove2me usernames in `selection.own_accounts` (`[]` only if you have none), or theorems you created become
candidates.
The selection itself posts nothing to prove2me; it only reads.

The state is one lasting folder: every trial's `close` advances it in place, so keep a copy if you may want to go back.
`close` folds a trial once. It records each fold in the state (`folded` in `yields.json`: the trial, the time, the
SHA-256 of the run's `result.json.gz`, the lookups and leaves it added) and refuses a trial that has a record, with an
error and before it writes anything, because a second fold would count the run's lookups twice in the creator counts.
A `close` that was interrupted left no record and can be run again; one `close` runs on a state at a time (a lock file,
`close.lock`), and a proposal of another trial than the settings' is not folded.
A state written before this record existed has none: the next `close` is accepted and starts the record, and the trials
folded into such a state earlier are not guarded, so do not close one of those again.

## The catalog

`p2m-select catalog` pages prove2me's whole open list (about 300 requests for 55,000 open theorems, a few minutes at the
client's pace) and keeps every open theorem in the catalog folder: each theorem's row once, in a file per creation day
(`rows/`, compressed, written once), and each one's status in plain text files per creation month (`status/`: open or
closed, when it was first seen and first missed, and the static screen it fails under the current rules).
The files are written byte for byte the same when nothing in them changed and a status line changes only with its
theorem's status, so the folder can be kept in git and a commit shows what closed and what arrived.
A theorem the list no longer has is closed; the list does not say why.

With a catalog (`--catalog` or `P2M_CATALOG_DIR`), refreshed in the last 3 hours, `scan` takes its window from the
catalog instead of paging the list again, and `run` leaves out every theorem the catalog knows is closed and holds the
backlog as leaves in hand: up to `selection.backlog` read theorems that are open, were never taken and have a reading a
trial could take, best first (check-read, not uncertain, easy before moderate before moderate-hard, few definition
modules).
They are rechecked live with the other leaves in hand, and every chosen leaf is still refreshed live before a plan is
written.
The backlog is saved in the run folder (`backlog.json`), with the readings its theorems were taken with, so a resumed
run holds the same leaves, and `close` keeps the row and the reading of every leaf the trial took from it in the state
(a later trial can retry it).
A backlog theorem may never have been looked up by a selection, so the recheck resolves its definitions and fetches its
namespace's siblings first; a recheck that runs out of budget leaves the leaves not yet rechecked out and still writes
the proposal.

The catalog folder may also hold the theorems' readings (`readings/<created month>-<part>.jsonl`, one line a theorem,
written by a reading tool outside this package; the line format is in `catalog.py`'s module text).
The backlog takes a theorem's reading from there before the state's.
An entry marked `not_read` or `defs_shortened` (read from cut definitions) gives no reading, and one marked `tried` (a
trial already took it) is never a new leaf (nor ranked in a pool run).
A theorem whose closure is already known to be wider than `selection.max_closure` is left out of the backlog.

With `selection.source` set to `catalog`, a selection takes its new leaves only from the catalog: the backlog
(`selection.backlog`, at least 1) is the whole supply of new leaves, the run ranks, looks up and reads nothing else (no
reader is started and `scan` does nothing), and the catalog is taken at any age, since its status is only a hint and
every leaf in hand is fetched live with its parent check; the requests are capped by `selection.lookup_budget` alone.
The leaves in hand from the settings (the previously-failed half) are rechecked as before.
New theorems reach the catalog only through `p2m-select catalog` and the reading tool; the proposal records the source
(`rules.source`) and stops on `catalog`.

`selection.disproof_lane: true` (with `source` "catalog", a `backlog` and no leaves in hand) makes a disproof selection:
its backlog is the catalog's shortlist of open theorems whose reading has false-statement risk and whose check in the
readings store (`false_risk_check`) judged the statement false with a counterexample, the shortest disproof (`effort`)
first, then not uncertain first; it takes only those, rechecked live like any leaf in hand.
Left out or false, every selection leaves such readings out as before.
RULES.md, "The disproof lane", has the rules.

## Readers

A first reading and a check can use different backends (`--reader-first`, `--reader-check`, or `P2M_READER_FIRST`,
`P2M_READER_CHECK`):

- `qwen` (the default first reader): our own model through an OpenAI-compatible chat API, one candidate a request, with
  a thinking budget of 1,024 tokens.
  A busy gateway is waited out up to a cap; an answer that does not parse gets one repair re-ask, then the candidate is
  recorded as unreadable (never given a default reading).
- `claude-code` (the default checker): the `claude` command line in headless mode (`claude -p`, JSON output, no tools),
  with the account it is logged in with; no API key is used.
  It is meant for a person running a selection on their own computer: it refuses to start when a CI variable is set or
  no terminal is attached, unless `--local` is given.
- `anthropic`: the Claude API (`uv sync --extra anthropic`, `ANTHROPIC_API_KEY`); not a default.
- `recorded`: saved readings (`--readings FILE`), for replays.

A reader is any object with `read(kind, batch_text, names) -> {name: reading}` (`readers.ReaderBackend`).

## Where the state lives

The state carries what earlier trials looked up, took and folded: the exclusions that keep a scan from choosing an
old leaf again, the creator counts and the scan floor.
It comes from one of two places: the state folder kept from trial to trial (`work/` is git-ignored: keep it there or
anywhere outside the repository), or, for the automatic selection, the published store snapshot, whose inputs carry the
register, the earlier selections and the taken seed (`--catalog-from-store`, "Automatic selection" below).
Starting from an empty folder is not supported for a project with earlier selections: nothing in it excludes the
leaves they looked up or took.
An empty folder is also not built by the first `run`: `close` saves the pool and the scan floor, and until a state has
one, `scan` stops and asks for `--floor`.

## Earlier runs, for the previously-failed half

`p2m-select failed-pool --tasks tasks.json.gz --trials t21-t45 --run DIR` writes `DIR/leaf-runs.json`: one record per
(trial, leaf) from a saved task list (`p2m-runtime tasks list --public --json`), offline, with how far each run got and
whether it proved the leaf.
A run proved its leaf when its outline, an in-place `rest` task or its assembly ended `proved` (`proved_by`,
`proved_role`); a proved hole is one step only.
`--trials` takes names and `tA-tB` ranges, comma-separated.

## Automatic selection

One command selects a whole trial from the catalog, with no refresh, no new readings and no git writes, and writes a
root that `p2m-runtime post` reads:

```sh
p2m-select fetch-tasks tasks.json.gz            # the gateway's public task list (no key)
p2m-select auto --rules examples/auto-rules.json --catalog CATALOG --tasks tasks.json.gz --out ROOT \
    --registry leaves.jsonl --selections RAW [--cache DIR] [--taken-seed taken.json] [--trial N]
p2m-runtime post ROOT/plans/tN-mh.json --root ROOT --dry-run
```

The rules file (`p2m-auto-rules/1`, `src/prove2me_agent/selection/data/auto-rules.schema.json`) holds every number: the
size and its new/retry split, reserves, the per-source limit, the retry cap, the scaffold, claim kind and pins (checked
against the scaffold's own declaration: a stale pin is refused), the case caps per class, the calibration leaf, and the
recheck's request budget.
`auto` derives what is taken each time: the leaves of every task on the gateway, the catalog's `tried` marks, the leaf
register, and the old selection state's `taken` (`--state DIR`, read only, or a frozen `p2m-select export-taken --state
DIR taken.json`).
Nothing is folded. The new half is the catalog's usable easy leaves, then moderate, then moderate-hard (`choose.fill`);
the retry half is the register's leaves ranked by the chance of a proof.
Each candidate is rechecked live in order (`P2M_API_KEY`), and one that fails is replaced by the next.
`--recheck-from` uses recorded results instead and writes only `auto.json`, unless `--replay` asks for the root too (a
replay of an earlier selection); `--dry-run` asks nothing and writes only `auto.json`.
Choosing needs no harness (`--dry-run` runs after a plain `uv sync`); writing the root does.
`auto` loads the catalog slim (`catalog.RowKeep`): every theorem's status, but only the rows it can use, those of the
open theorems with a reading (by id or by name) and the register's. The rows' statements are most of a catalog's
memory: on a catalog of 85,000 theorems, 10,500 of them read, a dry run peaks at about 270 MB instead of about 960 MB,
with the same choice.

A new half the candidates cannot fill is filled with more retries, and a retry half that is short leaves the trial
smaller: the trial is written (exit 0) when it has a new leaf and at least half the rules' size, and `auto.json` says
how short it is (`short`, `reason`). With no new leaf, or fewer leaves, `auto` exits 3 and writes only `auto.json`,
with the reason and the supply left. Either way `auto.json` counts where the new half's candidates went (`new_half`).
`auto.json` also records the picks, the reserves, every exclusion and its reason, each retry's class source, the
requests and the rules file's sha256.
The settings file it writes has no approval line unless `--approved` gives one.
A local replay (`tests/regression/test_auto_replay.py`, `P2M_REPLAY_ROOT`) runs `auto` on earlier trials' inputs and
compares the result with what their hand-run selections chose.

A job without the catalog's repository reads it from the store (the runtime's: `P2M_S3_BUCKET` and `P2M_S3_REGION`,
or `P2M_S3_DIR`), and with it the other inputs a selection reads from that repository.
Whoever changes the catalog, the register or the selections publishes them:

```sh
p2m-select catalog-publish --catalog CATALOG [--registry leaves.jsonl] [--selections RAW] \
    [--taken-seed taken.json | --state DIR] [--source TEXT] [--dry-run]
p2m-select auto --rules RULES.json --catalog-from-store --tasks tasks.json.gz --out ROOT ...
```

`catalog-publish` refuses a folder `auto` would refuse (no finished refresh, another environment, unreadable
readings, a link), packs it the same way every time (sorted paths, mtime, uid and gid 0, fixed modes, gzip without a
time stamp: the same catalog gives the same bytes), writes `catalog/sha256-<hex>/catalog.tar.gz` and its
`manifest.json` beside it with `If-None-Match: *` (one already there is the same snapshot), and only then overwrites
the pointer `catalog/latest.json`: `{"schema": "p2m-catalog-pointer/1", "sha256", "key", "bytes", "files",
"published_at", "source", "inputs"}` (`source` is optional free text, such as the commit the catalog is at).
With `--registry`, `--selections` or a seed, it also packs those, the same way, into a second tarball,
`catalog/sha256-<hex>/inputs.tar.gz` (and its `manifest.json`), written before the pointer, which names it under
`inputs` (`sha256`, `key`, `bytes`, `files`, `parts`: `registry`, `selections`, `taken_seed`).
It holds `leaves.jsonl`, `selections/<name>/selection.json` and `selections/<name>/mirror/**` for each sub-folder of
`--selections` that has a selection.json (only what `auto` reads and copies into a root, the files a trial bundle
holds: a selection's other files stay out), and `taken-seed.json` (`--taken-seed`, or `--state DIR`, whose `taken` is
packed as `export-taken` writes it).
The register must parse, the seed must be a list of theorem ids and each selection.json UTF-8 text holding an object;
every packed input passes the personal-data screen (`common/pii.py`, as the replenisher screens a root), and a hit
refuses the publish, naming the file.
A tarball over what a reader takes (1 GiB unpacked, 20,000 files) is refused before anything is written.
The catalog and the inputs are separate objects, so a new register alone stores only the small tarball again.
It prints the pointer; `--dry-run` packs and prints it and writes nothing.
`--catalog-from-store` (instead of `--catalog`) reads the pointer, fetches the tarball it names, checks its size and
sha256, and unpacks it into a temporary folder: regular files and folders only, no absolute path, no `..`, no link or
device, at most 1 GiB; the inputs tarball the same way into a folder of its own, at the paths above only, each
`selections/<name>/` with its selection.json.
Each input the run was not given comes from the snapshot: `--registry`, `--selections`, and the seed unless
`--taken-seed` or `--state` is given (given flags win).
A missing pointer or tarball, a mismatch or an unsafe archive fails the run.
A tarball is never held in memory: it is written to a file beside the folder it unpacks into, hashed and unpacked
from there a piece at a time, and the file is removed.
`auto.json` records the snapshot as `catalog_store` (sha256, key, published_at, age_h, files, source, and `inputs`:
sha256, key, files, parts and `used`, the inputs taken from it).
A pointer without `inputs` is the catalog alone, as before.
Both need the harness (the store is the runtime's).

## Requests

The prove2me client waits 0.2 s before every request, backs off 60 s on a 429 or 5xx (longer when a 429's Retry-After
asks for it) and stops the run on a second one, counts every request (token refreshes included) against a hard cap, and
redacts credential-like fields from what it returns.
