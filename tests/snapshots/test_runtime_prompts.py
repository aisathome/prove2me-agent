# SPDX-License-Identifier: Apache-2.0
"""Every message the runtime sends a model for scaffold v22, as committed snapshots of invented inputs.

One file per message under `__snapshots__/test_runtime_prompts/`, each starting with the message's kind and template
id. The inputs are in `runtime_cases.py`: a made-up theorem as an outline, a hole and an in-place task.

- `test_first_prompt[outline]`, `[hole]` and `[rest]` hold each role's whole first prompt.
- Every other first prompt (a section or branch: failed steps, a repair, offered results, refusals, inline
  definitions, a disproof try, a restart, an assembly repair, ...) is stored as a diff from its role's prompt, so the
  file shows what that branch adds.
- Every fix-round message (the outline gate's included) and every nudge is stored whole.
- The step pre-check's prompt (one model call on an accepted outline, `holes/precheck.py`) is stored whole.

A change to a template or to the code that fills it changes a file here, so a pull request shows the words a model
will read; syrupy fails on a missing snapshot and on one no test uses. These cases also use every template file
(`test_every_template_file_is_used`), so a text no snapshot shows cannot be added. Byte identity with the research
runtime on recorded tasks is `tests/regression/test_runtime_v22.py`.

Update after a deliberate change: `uv run pytest tests/snapshots/test_runtime_prompts.py --snapshot-update`, then read
the diff.
"""

from __future__ import annotations

import difflib
import functools
from collections.abc import Callable, Iterator

import pytest
from runtime_cases import BASES, FIXES, PROMPTS, Json
from syrupy.assertion import SnapshotAssertion
from syrupy.extensions.single_file import SingleFileSnapshotExtension, WriteMode

from prove2me_agent.runtime import cli, prompts, scaffold, templates
from prove2me_agent.runtime.holes import precheck


class Text(SingleFileSnapshotExtension):
    """One plain-text file per snapshot, so a diff shows the words."""

    _write_mode = WriteMode.TEXT
    file_extension = "txt"


@pytest.fixture
def snap(snapshot: SnapshotAssertion) -> SnapshotAssertion:
    return snapshot.use_extension(Text)


@functools.cache
def sc() -> scaffold.Scaffold:
    return scaffold.load("v22")


def first(leaf: Json, steps: int = 110, minutes: int = 90) -> prompts.Message:
    return prompts.first_prompt(sc(), prompts.leaf_from_json(leaf), steps, minutes)


def shown(m: prompts.Message) -> str:
    return f"# {m.kind} ({m.template})\n\n{m.text}\n"


def role_of(leaf: Json) -> str:
    return str(leaf["task"]["role"])


@pytest.mark.parametrize("role", list(BASES))
def test_first_prompt_of_each_role(role: str, snap: SnapshotAssertion) -> None:
    assert shown(first(BASES[role])) == snap


@pytest.mark.parametrize("case", list(PROMPTS))
def test_first_prompt(case: str, snap: SnapshotAssertion) -> None:
    leaf, steps, minutes = PROMPTS[case]
    role = role_of(leaf)
    m = first(leaf, steps, minutes)
    base = shown(first(BASES[role]))
    diff = "".join(difflib.unified_diff(base.splitlines(True), shown(m).splitlines(True), role, case, n=1))
    assert diff, f"{case} renders the same text as the {role} prompt: it tests nothing"
    assert f"# {m.kind} ({m.template}), as a diff from test_first_prompt_of_each_role[{role}]\n\n{diff}" == snap


@pytest.mark.parametrize("case", list(FIXES))
def test_fix_message(case: str, snap: SnapshotAssertion) -> None:
    assert shown(prompts.fix_message(sc(), prompts.fix_from_json(FIXES[case]))) == snap


@pytest.mark.parametrize("kind", cli.NUDGES)
def test_nudge(kind: cli.Nudge, snap: SnapshotAssertion) -> None:
    assert shown(cli.nudge(sc(), kind, "Example_lemma")) == snap


# an accepted outline of an invented theorem with three open steps, one of them left out of the pre-check
PRECHECK_LEAF: Json = {
    "theorem_name": "Example.sum_le",
    "natural_language_statement": "For natural numbers a and b, a + b is at most 2 * max a b.",
}
PRECHECK_OUTLINE: Json = {
    "outline": "theorem step_one (a b : Nat) : a ≤ max a b := by\n  sorry\n\n"
    "theorem step_two (a b : Nat) : b ≤ max a b := by\n  sorry\n\n"
    "theorem solution (a b : Nat) : a + b ≤ 2 * max a b := by\n  have h1 := step_one a b\n  have h2 := step_two a b\n"
    "  omega\n",
    "holes": [
        {"index": 0, "kind": "lemma", "status": "open", "sig": "(a b : Nat) : a ≤ max a b"},
        {"index": 1, "kind": "lemma", "status": "open", "sig": "(a b : Nat) : b ≤ max a b"},
        {"index": 2, "kind": "lemma", "status": "proved", "sig": "(a : Nat) : a ≤ a"},
    ],
}


def precheck_prompt() -> str:
    return precheck.prompt(sc(), PRECHECK_LEAF, PRECHECK_OUTLINE, precheck.steps(PRECHECK_OUTLINE, 12))


def test_precheck_prompt(snap: SnapshotAssertion) -> None:
    assert f"# precheck (precheck)\n\n{precheck_prompt()}\n" == snap


def test_the_snapshots_cover_every_role_and_message_kind() -> None:
    roles = {role_of(x) for x in BASES.values()} | {role_of(x[0]) for x in PROMPTS.values()}
    fix_roles = {str(f["role"]) for f in FIXES.values()}
    assert roles == fix_roles == set(prompts.ROLES)
    kinds = {"prompt", "fix"} | {cli.nudge(sc(), k, "Example_lemma").kind for k in cli.NUDGES}
    assert kinds == set(templates.MESSAGE_KINDS)


def all_messages() -> Iterator[Callable[[], object]]:
    for leaf in BASES.values():
        yield functools.partial(first, leaf)
    for leaf, steps, minutes in PROMPTS.values():
        yield functools.partial(first, leaf, steps, minutes)
    for f in FIXES.values():
        yield functools.partial(prompts.fix_message, sc(), prompts.fix_from_json(f))
    for k in cli.NUDGES:
        yield functools.partial(cli.nudge, sc(), k, "Example_lemma")
    yield precheck_prompt


def test_every_template_file_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    """A text the scaffold pins that no snapshot renders is either dead text or a branch a reviewer never sees. (A
    file no scaffold pins at all fails tests/unit: test_every_prompt_file_is_pinned_by_a_shipped_scaffold.)"""
    used: set[str] = set()
    real = templates.Texts.text

    def spy(self: templates.Texts, name: str) -> str:
        used.add(name)
        return real(self, name)

    monkeypatch.setattr(templates.Texts, "text", spy)
    for render in all_messages():
        render()
    assert set(sc().texts.by_name) - used == set()
