<!-- SPDX-License-Identifier: Apache-2.0 -->
# Contributing

Bug reports, fixes and tests are welcome. For a new selection rule or a change to what a reader is asked, open an
issue first: the rules and the prompts decide which theorems a trial spends GPU time on, so a change there needs its
reason written down (RULES.md holds the reasons). **Never paste API keys, prove2me tokens or private state in an issue
or a pull request.** Security problems: see [SECURITY.md](SECURITY.md).

## Setup and the checks CI runs

Python 3.11+ and [uv](https://docs.astral.sh/uv/). Every tool runs at the version in `uv.lock`.

```sh
uv sync --locked
uv run ruff check . && uv run ruff format --check .
uv run basedpyright                               # type check (see "Type checking")
uv run python tools/check_dispatch.py src tools tests
uv run pytest -n auto --dist loadfile --cov --cov-report= && uv run coverage report
uv run zizmor --offline .github                   # only when you touch .github/
```

The tests never reach prove2me or a model: readers are faked at their transport, and CI runs with empty keys so an
accidental live call fails. `tests/regression/` needs the test corpus ("Test data" below).

Optional hooks that run the same commands before a commit: `uvx pre-commit install` (or `prek install`).

## Code standard

The rules below exist because of one bug class: a choice made by a value from a closed set (a scaffold version, a
reader kind, a backend name) that falls back to a default when the value is new. In the code this package replaces, a
function picked a scaffold's prompt texts with `if scaffold == "v2": ... elif ...` and a default at the end; every
scaffold added later silently got another project's texts, and no test looked at what the model was sent. Each rule
closes one way that can happen again.

### 1. A closed set is a type

A set of names the code branches on is a `Literal[...]` alias (`readers.Kind`, `facts.SubmissionsRule`) or an `Enum`
(a `StrEnum` when the values must be listed or stored at run time), never a bare `str`. A value from outside (the
environment, a settings file, the command line) is checked against the set where it enters (the settings schema's
`enum`, or an explicit check that raises) and is typed as the set from there on.

One set is data, not code: the scaffold names are the files of `runtime/data/scaffolds/`, so a new scaffold edits no
code. A name is a `scaffold.ScaffoldName` (a `NewType` of `str`) made only by `scaffold.name`, which checks it against
the folder and raises; no code branches on a scaffold's name, only on what its declaration says.

### 2. Every choice over a closed set is exhaustive and fails on an unknown value

Write a `match` with one `case` per member and end it with `case _: assert_never(value)`:

```python
def brief_file(kind: Kind) -> str:
    match kind:
        case "first":
            return "first-brief.md"
        case "check":
            return "check-brief.md"
        case _:
            assert_never(kind)
```

Adding a member to `Kind` then fails the type check at every `match` that does not handle it. A table is fine for
data: index it with `TABLE[key]` and have a test compare its keys with the type's members
(`set(TABLE) == set(get_args(Kind))`); type checkers do not check that a dict covers a type.

Not allowed: `else` or a trailing `return` as the default of a choice over such a value, `TABLE.get(key, default)`,
`case _:` that does not raise. `tools/check_dispatch.py` (run by the tests and the hooks) flags these patterns; it is a
heuristic net, not a proof. A line it should accept says why: `# dispatch: ok (<reason>)`.

### 3. Prompts and scaffolds are declared, not assembled from defaults

- Every text a model reads is a file under `src/prove2me_agent/selection/data/`, loaded by name with
  `rubric.prompt_text(name)`, which raises on a missing file and drops the file's licence comment. There is no
  fallback text, and every backend reads the files through that one function.
- Which file a case uses is chosen by an exhaustive `match` (rule 2), in one function, used by every backend.
- A new reader kind, scaffold or prompt variant is a new member of its type, its own data files, and its snapshots
  (rule 5). Nothing is inherited from "the default one".
- A selection records the rubric it was made against (`rubric` in `selection.json`: `rubric.rubric_id()`, the file's
  hash). A new prompt input is recorded the same way, so a run's records say which text was used.

### 4. Configuration has no hidden defaults

- A trial's settings are complete: `data/settings.schema.json` lists every key the code reads as `required` and
  rejects unknown ones (`additionalProperties` or `unevaluatedProperties: false`). The code reads `settings[key]`,
  not `settings.get(key, default)`. An empty value that means "none" (`own_accounts: []`) is written out, never
  implied by a missing key. When a key becomes required, the replay recordings that predate it get it in
  `tests/recordings.py` (`ADDED_SINCE_RECORDED`, with the value the recorded run used), not as a code default.
- Where a default is right (the operator's environment, `config.py`), it is a named constant, listed in the module's
  docstring and the README, and defined in exactly one place.
- A dataclass that holds configuration takes every field as a keyword, without a default, unless the field is
  optional by design.

### 5. Anything sent to a model has a committed snapshot

`tests/snapshots/test_prompts.py` captures the exact request each reader backend makes (Qwen, Claude Code, Claude
API) at its transport, for every member of `Kind`, and compares it with the files in
`tests/snapshots/__snapshots__/test_prompts/`. A change to a brief, the rubric or the code that builds a prompt changes
those files, so the pull request shows the words a model will read. syrupy fails on a missing snapshot (a new kind
must get one) and on one no test uses.

The runtime's messages follow the same rule in `tests/snapshots/test_runtime_prompts.py`, rendered from invented
inputs (`tests/snapshots/runtime_cases.py`), and each one carries the id its scaffold gives that message kind. The
texts are files under `runtime/data/prompts/` with plain names, and the scaffold declaration pins every one it sends
by file and sha256: loading it fails when a file is missing or changed. A changed text is a sibling file
(`<name>.v23.md`) in a new scaffold, never an edit of a shipped one, and a file no shipped scaffold pins is deleted
([runtime/data/prompts/README.md](src/prove2me_agent/runtime/data/prompts/README.md)). Those cases use every text the
scaffold pins; a new branch gets a new case there.

What a task gets in time and rounds follows the same rule: `tests/snapshots/test_budget_table.py` holds every
running scaffold's budget table at a trial's production settings (`runtime/budget_table.py`), so a change to a budget, round
or stop rule shows as the minutes a task now gets. The table's invariant (`tests/unit/test_runtime_budget_table.py`)
and the replay's digests, budget report and recorded-proof checks (`tests/regression/test_runtime_after.py`) hold for
every running scaffold; a unit test of a budget rule also runs it at the production values, not only at small test values.

**Scaffold checks.** A new scaffold (or a change to a decision, budget, round or stop rule) passes all of these
before a trial runs it:

- its budget table snapshot (`tests/snapshots/test_budget_table.py`), read like code;
- the table's invariant (`tests/unit/test_runtime_budget_table.py`);
- the replay of the recorded tasks: the budget report and no lost recorded proof (`tests/regression/test_runtime_after.py`),
  and its decisions and rounds in the committed digests (`tests/expected/runtime-after-decisions.json`,
  `tests/expected/runtime-rounds.json`): add the new scaffold's with `python tests/runtime_scaffold_oracle.py` and
  `python tests/runtime_rounds_oracle.py`, and a running scaffold's digest moves only with a change meant to move it;
- the outcome simulator's gate against its predecessor, its base (`tests/unit/test_runtime_simulate.py`): read
  `p2m-runtime simulate --scaffold <it>`. A verdict
  that fails stands only with an override whose `why` says what was measured and accepted. When the regression
  corpus or the trials grow, refit the model (`python tools/fit_outcome_model.py --help`) and commit it with the
  verdicts it gives.

After a deliberate change: `uv run pytest tests/snapshots --snapshot-update`, read the diff, commit it. A
reviewer reads the snapshot diff like code.

The same file holds the rules every prompt keeps: its own brief and the rubric, no other kind's brief, every signal
name, no unfilled `{placeholder}`, no `None` where a value was missing, no licence header (`SPDX`). A new backend or
prompt adds its case there.

### 6. Type checking

[basedpyright](https://docs.basedpyright.com/) (pyright's checker, with a baseline file) checks everything under
`src`, `tests` and `tools` at pyright's `strict` level plus, as errors: non-exhaustive `match`, comparisons that can
never be true (`kind == "frist"`), unused imports, variables, functions and classes, and suppressions without a rule.

- **Every file is strict, a new one included**: `typeCheckingMode = "strict"` in `pyproject.toml` covers the three
  folders, and no list of files is kept anywhere.
- The baseline (`.basedpyright/baseline.json`) is empty and stays empty: CI fails when the file changes, and an error
  is fixed at its cause, not recorded.
- A record whose keys the code fixes is a `TypedDict` or a dataclass (`selection/shapes.py`, `selection/settings.py`:
  the settings types are compared with the schema by a test). JSON whose shape the code does not rely on is
  `dict[str, Any]` under a name that says what it is, never a bare `dict` or `list`.
- A file that cannot be strict yet turns off the rules it breaks, by name, in a comment at its top that says why:
  `# pyright: reportUnknownVariableType=false, ...`. Not `# pyright: basic` or `# pyright: standard`: those also drop
  the rules listed above. Today four files do, all for values of unknown type in JSON they only walk:
  `tests/recordings.py`, `tests/regression/test_replay.py`, `tools/corpus.py` and `tools/corpus_trace.py` (which
  also leaves its `dict` and `list` stand-ins unannotated). Making one strict means deleting its comment.
- A suppression names the rule and says why: `# pyright: ignore[reportArgumentType] - <reason>`.

### 7. Tests and coverage

- CI measures branch coverage and fails below `fail_under` in `pyproject.toml` (the level when the check was added).
  Raise it when you add tests; never lower it.
- A selection rule gets a unit test for the case it keeps out and the case it lets through. A rule over a closed set
  is tested for every member (parametrize over `get_args(...)`).
- Property tests (Hypothesis) are welcome for parsers and filters (the personal-data filter, the answer parser); they
  are not required.

### 8. Lint, and dead code

ruff with the rule groups in `pyproject.toml`. A `# noqa` names the rule and says why. Code that nothing calls is
deleted, not commented out (`ERA` and the unused-code checks enforce it); git keeps it.

## Test data

Test data has three homes:

- **The package** (`src/prove2me_agent/`): code and the data it ships (prompts, schemas, scaffold declarations).
- **`tests/`, in git**: small inputs made by hand. If nobody will read it in a review, it does not go in git.
- **The test corpus**, outside git: the real recorded data, as one versioned release asset (`corpus-vN`), pinned by
  version and sha256 in `tests/corpus.lock`. `tools/corpus.py` builds it from private recordings, pseudonymised and
  trimmed to what the tests read ([tests/regression/README.md](tests/regression/README.md)).

The tests have four layers:

| folder | what | inputs |
|---|---|---|
| `tests/unit/` | the rules, parsers and loaders; fast | synthetic |
| `tests/snapshots/` | everything sent to a model, rendered with syrupy (rule 5); each file readable in a pull request (aim for 30-80 lines) | synthetic |
| `tests/regression/` | replays the corpus | the corpus |
| `evals/` | real model calls, on a schedule; never a required check | live |

- For a regression, git holds only a summary and digests per case set (`tests/expected/`). On a mismatch the test
  prints which cases differ, and how, from the corpus.
- Real data enters only when a new corpus version is published on purpose (`tools/corpus.py publish vN`, then a
  reviewed change to the lock and the summaries). Behaviour the corpus does not cover gets a new synthetic case, not
  more real data.
- Without the network the regression tests skip and say why. CI sets `P2M_CORPUS_REQUIRED=1`, so there they never
  skip.

## Adding a scaffold

The files of `runtime/data/scaffolds/` are the registry: a file there is a scaffold that runs (`scaffold.SCAFFOLDS`),
and nothing else names it. A name read from a spec, a plan or the command line becomes a `scaffold.ScaffoldName`
only through `scaffold.name`, which refuses one the folder does not have (retired, or unknown); the task spec's
schema gets its names from the same registry (`spec.schema`, its `$defs`). So a new scaffold is:

1. `data/scaffolds/vN.json`: its `base` (the scaffold it changes, usually the newest), `about` (what it changes, in a
   sentence) and `changes`, only the keys it changes (`data/scaffold-delta.schema.json`). An object is merged into its
   base's key by key, anything else replaces; `remove` takes a key away. From a complete draft,
   `scaffold.changes(base, draft)` gives the two. `p2m-runtime scaffold show vN` prints what it resolves to.
   Round 1's and the fix rounds' caps (`post`) are what a plan without caps gets; a trial's settings state them and
   win, so new caps are a change to the trial settings, not to a scaffold (the budget table reads
   `examples/settings.json`).
2. A changed text: its sibling file, pinned in `changes.texts` ([runtime/data/prompts/README.md](src/prove2me_agent/runtime/data/prompts/README.md)).
3. A new feature: its key in `data/scaffold.schema.json`, its off value in `data/scaffold-root.json` (no scaffold's
   file changes; every resolved snapshot shows the new key), its field in `Scaffold`, and its line in
   `tests/unit/test_runtime_capabilities.py`: a check there that every scaffold does what it declares, or the test file
   that holds its rule.
4. The snapshots (`uv run pytest tests/snapshots --snapshot-update`: its resolved declaration, its budget table, its
   texts), the expected digests (`python tests/runtime_scaffold_oracle.py`, `python tests/runtime_rounds_oracle.py`) and
   the budget report against its base (`python tests/runtime_scaffold_oracle.py budget <base> vN`), each read like
   code. The scaffold checks above then hold it against its base with no test written for it.

## Retiring a scaffold

The package keeps two lists (`runtime/scaffold.py`): the scaffolds that can run a task (the files of
`data/scaffolds/`, `SCAFFOLDS`) and the names that are only known (`RETIRED`). A scaffold retires when no lane runs it
and no trial plans it; the maintainer decides, from the gateway's open tasks (none may name it). One pull request does
all of this:

1. Add its name to `RETIRED`. A running scaffold whose base it is takes its changes first (merge the retiring file's
   `changes` under its own and set its `base` to the retiring one's): its resolved snapshot must not move.
2. Delete its file (`data/scaffolds/<name>.json`) and every text under `data/prompts/` that no running scaffold
   pins (`tests/unit/test_runtime_units.py` fails on one that stays).
3. Delete its tests, snapshots (`uv run pytest tests/snapshots --snapshot-update` drops the unused ones), budget
   reports (`tests/expected/runtime-budget-<it>-*.txt`) and its entries in the expected digests; a test that used it
   only as a "feature off" control builds that control from a running declaration with the keys nulled
   (`scaffold.from_dict`, run under `simulate.as_declared`).
4. Delete every feature no running scaffold turns on, with its schema key and the `Scaffold` field
   (`tests/unit/test_runtime_retired.py` fails on a switch every running scaffold declares off; an enum switch names
   its off value with `x-off` in the schema). A key a running scaffold declares on stays, whatever scaffold added it.
5. Check that nothing a running scaffold does moved: its budget table (`p2m-runtime budget-table --scaffold <it>`),
   its decisions and rounds on the recorded tasks (the two digests files, unchanged), and `p2m-runtime simulate`.

What stays readable: old records. A spec, plan or claimed task naming a retired scaffold is refused with a message
that says it is retired (`scaffold.unknown`), but the summary, the task list, reconcile and the hole ledger still read
its tasks: a scaffold name there is a label, and a rule line it wrote (the `first_step` shadow lines of v23 and v25,
`holes/rules.shadow`) is still read as it was written. The reason is in
[RULES.md, The contract](docs/rules/runtime-contract.md#the-contract-specpy-scaffoldpy-templatespy).

## Pull requests

- One topic per pull request, with a test for the change. Fill in the template (Why / What changed / How it was
  tested; Compatibility and Follow-ups when they apply).
- CI must be green; the required check is `test`.
- A change to model input shows up as a snapshot diff; say in the description why the words changed.
- A Dependabot pull request waits as a draft until a maintainer has read it: `.github/workflows/dependabot-draft.yml`
  turns each open one without a triage label into a draft every 15 minutes. A maintainer labels it `merge-when-green`
  or `checked` when marking it ready, and the workflow then leaves it alone; `needs-a-fix` ones stay drafts.

## Dependencies and the supply chain

- Runtime dependencies stay few (today: `jsonschema`; `anthropic` as an extra). A new one needs a reason in the pull
  request. The runtime's worker also needs the AIs@home harness, which the runners carry (stdlib only, not on PyPI):
  CI installs the release the runners use, pinned by commit and version in `tests/harness.lock`, and sets
  `P2M_HARNESS_REQUIRED=1` so the runtime's tests never skip there. Its typed surface is in `typings/`.
  `tests/unit/test_harness_pin.py` fails when the three drift apart: the installed harness is not the lock's
  version, it is below a scaffold's `harness_min` (a floor for the runners, not the tested version), or a stub names
  something the installed harness lacks or shapes differently. Moving the pin is one change: the lock, the stubs it
  breaks, and the version in the stubs' header.
- `uv.lock` pins everything, the dev tools included; CI installs with `--locked`, so a lock that does not match
  `pyproject.toml` fails.
- GitHub Actions are pinned by full commit SHA with the tag in a comment, and the token is read-only. Dependabot
  proposes updates for the actions and `uv.lock` weekly, after a 7-day cooldown.

## Release checklist

1. `main` is green and the change list since the last tag is in the release notes draft.
2. Read every model-input change since the last tag:
   `git diff <last tag> -- tests/snapshots src/prove2me_agent/selection/data` and say in the notes what a
   reader now sees differently. A rubric change changes `rubric_id`, so selections made with the old text can be
   told apart.
3. The type-check baseline did not grow and the coverage threshold did not drop since the last tag.
4. If the test corpus changed, the new `corpus-vN` release exists and `tests/corpus.lock` points to it.
5. Set `version` in `pyproject.toml`, run `uv lock`, merge that through a pull request.
6. Tag the merge commit on `main` as `vX.Y.Z` (release tags cannot be moved or deleted) and create the GitHub release
   with the notes.
