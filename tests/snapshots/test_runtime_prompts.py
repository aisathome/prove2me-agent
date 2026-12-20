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
from typing import Any

import pytest
import runtime_cases as rc
from runtime_cases import BASES, FIXES, PROMPTS, Json
from syrupy.assertion import SnapshotAssertion
from syrupy.extensions.single_file import SingleFileSnapshotExtension, WriteMode

from prove2me_agent.runtime import cli, prompts, scaffold, templates
from prove2me_agent.runtime.holes import precheck
from prove2me_agent.runtime.steps import budget_message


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
    assert kinds == set(templates.MESSAGE_KINDS) - templates.OPTIONAL_KINDS  # v24's own: test_v24_stray_nudge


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


# ----------------------------------------------------------------------------- v23: what it adds to v22's prompts


@functools.cache
def sc23() -> scaffold.Scaffold:
    return scaffold.load("v23")


def first23(leaf: Json) -> prompts.Message:
    return prompts.first_prompt(sc23(), prompts.leaf_from_json(leaf), 110, 90)


V23_REPAIR = {"from_task": "t1-p2m-abc123-s1", "from_gen": 1, "holes": [0, 1], "false": []}
PRE_FALSE = rc.failed(0, "(n : ℕ) : half n ≤ n", "precheck_false", said="false for n = 0 without `0 < n`")
PRE_DOUBT = rc.failed(1, "(n : ℕ) : half (n + 2) = half n + 1", "precheck_doubtful", said="needs `n` even")
SPLIT = rc.failed(1, "(n : ℕ) : half (n + 2) = half n + 1", "split", said="Stuck on the odd case.")


def repair_leaf(holes: list[int], *steps: Json) -> Json:
    return rc.leaf(rc.outline_task(repair={**V23_REPAIR, "holes": holes}, seeded_from_outline=True, failed=list(steps)))


def plain(f: Json) -> Json:
    """The same failed step as v22 knows it (no v23 reason)."""
    return {**f, "why": "failed", "said": None}


# (the v23 leaf, the same leaf without the v23 part)
V23_CASES: dict[str, tuple[Json, Json]] = {
    # the pre-check's patch round: a repair told each flagged step's verdict and reason
    "precheck-patch": (
        repair_leaf([0, 1], PRE_FALSE, PRE_DOUBT),
        repair_leaf([0, 1], plain(PRE_FALSE), plain(PRE_DOUBT)),
    ),
    # the second try's arm A: a short repair that cuts the step, with its first try's notes
    "ab-arm-a": (repair_leaf([1], SPLIT), repair_leaf([1], plain(SPLIT))),
    # the second try's arm B: a fresh session that starts from the first try's file, with its notes
    "ab-arm-b": (
        rc.leaf(rc.hole_task(continued={"notes": "Reduced it to `Nat.div_add_mod`; one case left."})),
        rc.leaf(rc.hole_task()),
    ),
    "ab-arm-b-no-notes": (rc.leaf(rc.hole_task(continued={"notes": None})), rc.leaf(rc.hole_task())),
    # arm B skips prepare's skeleton check, so its leaf is unseeded: the opening still says to continue the file
    "ab-arm-b-unseeded": (
        rc.leaf(rc.hole_task(continued={"notes": "One case left."}), seeded=False),
        rc.leaf(rc.hole_task(), seeded=False),
    ),
}


@pytest.mark.parametrize("case", list(V23_CASES))
def test_v23_first_prompt(case: str, snap: SnapshotAssertion) -> None:
    """A v23 prompt as a diff from the same leaf without its v23 part, both rendered by v23."""
    leaf23, base_leaf = V23_CASES[case]
    m, base = first23(leaf23), first23(base_leaf)
    diff = "".join(difflib.unified_diff(shown(base).splitlines(True), shown(m).splitlines(True), "v22", case, n=1))
    assert diff
    assert f"# {m.kind} ({m.template}), v23, as a diff from the same leaf without it\n\n{diff}" == snap


def test_v23_renders_v22s_prompts_with_its_own_message_id() -> None:
    """v23 changes no text v22 pins: every v22 case renders the same under v23 (only the prompt's id differs)."""
    for leaf in BASES.values():
        a, b = first(leaf), first23(leaf)
        assert a.text == b.text and (a.template, b.template) == ("p2m/prompt/v21", "p2m/prompt/v23")
    v22 = set(sc().texts.by_name)
    assert all(sc23().texts.by_name[n] == sc().texts.by_name[n] for n in v22)
    assert set(sc23().texts.by_name) - v22 == {
        "prompt/precheck-step",
        "prompt/split-step",
        "prompt/continue",
        "prompt/continue-notes",
        "prompt/start-continue",
    }


# ----------------------------------------------------------------------------- v24: the step execution's messages


@functools.cache
def sc24() -> scaffold.Scaffold:
    return scaffold.load("v24")


V24_CONTINUATIONS = {
    "one-goal": {
        **FIXES["refused-holes-full-goals"],
        "check": {**FIXES["refused-holes-full-goals"]["check"], "holes": rc.holes(1), "progress": rc.progress(1, [10])},
        "minutes": 45,
        "steps": 41,
    },
    "two-goals": {
        **FIXES["refused-holes-full-goals"],
        "check": {
            **FIXES["refused-holes-full-goals"]["check"],
            "holes": rc.holes(2),
            "progress": rc.progress(2, [10, 11]),
        },
        "minutes": 45,
        "steps": 41,
    },
    "in-place-many": {
        **FIXES["refused-holes-many"],
        "role": "rest",
        "slug": rc.SLUG,
        "check": {**FIXES["refused-holes-many"]["check"], "progress": rc.progress(39, list(range(1, 40)))},
        "minutes": 30,
        "steps": 27,
    },
}


def v24_messages() -> Iterator[Callable[[], object]]:
    yield functools.partial(budget_message, sc24())
    for role in prompts.ROLES:
        yield functools.partial(prompts.stray_nudge, sc24(), role, "Example_lemma", "question")
    for f in V24_CONTINUATIONS.values():
        yield functools.partial(prompts.continuation_message, sc24(), prompts.fix_from_json(f))


def test_v24_budget_exit_message(snap: SnapshotAssertion) -> None:
    """The text the node forces before `</think>` when a v24 request's thinking budget runs out (shown with its
    newlines as `\\n`, then as the model sees it)."""
    msg = budget_message(sc24())
    assert msg is not None and budget_message(sc23()) is None
    assert f"# reasoning_budget_message (v24)\n\n{msg!r}\n\n{msg}</think>\n" == snap


@pytest.mark.parametrize("role", prompts.ROLES)
def test_v24_stray_nudge(role: prompts.Role, snap: SnapshotAssertion) -> None:
    m = prompts.stray_nudge(sc24(), role, "Example_lemma", 'shell echo "$HOME"')
    assert m.kind == "stray-nudge" and m.template == "p2m/stray-nudge/v24"
    assert shown(m) == snap


@pytest.mark.parametrize("case", list(V24_CONTINUATIONS))
def test_v24_continuation_message(case: str, snap: SnapshotAssertion) -> None:
    m = prompts.continuation_message(sc24(), prompts.fix_from_json(V24_CONTINUATIONS[case]))
    assert m.kind == "fix" and m.template == "p2m/fix/v24"
    assert shown(m) == snap


def test_v24_renders_v23s_messages_alike() -> None:
    """v24 changes no text v23 pins: every v22 case renders the same under v24 (only the fix message's id differs)."""
    for leaf in BASES.values():
        assert prompts.first_prompt(sc24(), prompts.leaf_from_json(leaf), 110, 90).text == first23(leaf).text
    for f in FIXES.values():
        a, b = (
            prompts.fix_message(sc23(), prompts.fix_from_json(f)),
            prompts.fix_message(sc24(), prompts.fix_from_json(f)),
        )
        assert a.text == b.text and (a.template, b.template) == ("p2m/fix/v3", "p2m/fix/v24")


def test_every_v24_text_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    used: set[str] = set()
    real = templates.Texts.text

    def spy(self: templates.Texts, name: str) -> str:
        used.add(name)
        return real(self, name)

    monkeypatch.setattr(templates.Texts, "text", spy)
    for render in v24_messages():
        render()
    assert set(sc24().texts.by_name) - set(sc23().texts.by_name) - used == set()


# ----------------------------------------------------------------------------- v25: v23's messages


@functools.cache
def sc25() -> scaffold.Scaffold:
    return scaffold.load("v25")


def test_v25_sends_v23s_messages() -> None:
    """v25 pins v23's texts and message ids: every case renders under v25 as under v23, text and id, so v23's
    snapshots are v25's (it has none of v24's messages)."""
    assert sc25().texts.by_name == sc23().texts.by_name and sc25().messages == sc23().messages
    assert budget_message(sc25()) is None

    def renders(s: scaffold.Scaffold) -> Iterator[prompts.Message]:
        for leaf in BASES.values():
            yield prompts.first_prompt(s, prompts.leaf_from_json(leaf), 110, 90)
        for leaf, steps, minutes in PROMPTS.values():
            yield prompts.first_prompt(s, prompts.leaf_from_json(leaf), steps, minutes)
        for leaf, _ in V23_CASES.values():
            yield prompts.first_prompt(s, prompts.leaf_from_json(leaf), 110, 90)
        for f in FIXES.values():
            yield prompts.fix_message(s, prompts.fix_from_json(f))
        for k in cli.NUDGES:
            yield cli.nudge(s, k, "Example_lemma")

    pairs = list(zip(renders(sc23()), renders(sc25()), strict=True))
    assert pairs and all((a.kind, a.template, a.text) == (b.kind, b.template, b.text) for a, b in pairs)
    pre = precheck.prompt(sc25(), PRECHECK_LEAF, PRECHECK_OUTLINE, precheck.steps(PRECHECK_OUTLINE, 12))
    assert pre == precheck.prompt(sc23(), PRECHECK_LEAF, PRECHECK_OUTLINE, precheck.steps(PRECHECK_OUTLINE, 12))


# ----------------------------------------------------------------------------- v26: v23's messages


@functools.cache
def sc26() -> scaffold.Scaffold:
    return scaffold.load("v26")


def test_v26_sends_v23s_messages() -> None:
    """v26's rules decide what a leaf does next, never what a task reads: it pins v23's texts and message ids, and
    every case renders under v26 as under v23, text and id."""
    assert sc26().texts.by_name == sc23().texts.by_name and sc26().messages == sc23().messages
    assert budget_message(sc26()) is None

    def renders(s: scaffold.Scaffold) -> Iterator[prompts.Message]:
        for leaf in BASES.values():
            yield prompts.first_prompt(s, prompts.leaf_from_json(leaf), 110, 90)
        for leaf, steps, minutes in PROMPTS.values():
            yield prompts.first_prompt(s, prompts.leaf_from_json(leaf), steps, minutes)
        for leaf, _ in V23_CASES.values():
            yield prompts.first_prompt(s, prompts.leaf_from_json(leaf), 110, 90)
        for f in FIXES.values():
            yield prompts.fix_message(s, prompts.fix_from_json(f))
        for k in cli.NUDGES:
            yield cli.nudge(s, k, "Example_lemma")

    pairs = list(zip(renders(sc23()), renders(sc26()), strict=True))
    assert pairs and all((a.kind, a.template, a.text) == (b.kind, b.template, b.text) for a, b in pairs)
    pre = precheck.prompt(sc26(), PRECHECK_LEAF, PRECHECK_OUTLINE, precheck.steps(PRECHECK_OUTLINE, 12))
    assert pre == precheck.prompt(sc23(), PRECHECK_LEAF, PRECHECK_OUTLINE, precheck.steps(PRECHECK_OUTLINE, 12))


def every_render(s: scaffold.Scaffold) -> Iterator[prompts.Message]:
    """Every case of this file rendered under a scaffold."""
    for leaf in BASES.values():
        yield prompts.first_prompt(s, prompts.leaf_from_json(leaf), 110, 90)
    for leaf, steps, minutes in PROMPTS.values():
        yield prompts.first_prompt(s, prompts.leaf_from_json(leaf), steps, minutes)
    for leaf, _ in V23_CASES.values():
        yield prompts.first_prompt(s, prompts.leaf_from_json(leaf), 110, 90)
    for f in FIXES.values():
        yield prompts.fix_message(s, prompts.fix_from_json(f))
    for k in cli.NUDGES:
        yield cli.nudge(s, k, "Example_lemma")


# ----------------------------------------------------------------------------- v27: the earlier trials' outline tasks


@functools.cache
def sc27() -> scaffold.Scaffold:
    return scaffold.load("v27")


def test_v27_sends_v26s_messages_under_a_new_prompt_id() -> None:
    """A task no earlier trial's outline record reaches reads what it reads under v26, word for word: v27 pins every
    text of v26 as it is but the step pre-check's, and adds the parts of one section and the pre-check's definitions.
    The first prompt carries a new message id (its text can hold the section); every other message keeps its id. The
    pre-check (no session message) reads v27's own text (`test_v27_precheck_prompt`)."""
    v26_texts = {k: v for k, v in sc26().texts.by_name.items() if k != "precheck"}
    assert {k: v for k, v in sc27().texts.by_name.items() if k in v26_texts} == v26_texts
    assert sc27().texts.text("precheck") != sc26().texts.text("precheck")
    assert sorted(set(sc27().texts.by_name) - set(sc26().texts.by_name)) == [
        "precheck-defs",
        "prompt/earlier-outline-accepted",
        "prompt/earlier-outline-not-written",
        "prompt/earlier-outline-notes",
        "prompt/earlier-outline-refused",
        "prompt/earlier-outline-time-cap",
        "prompt/earlier-outlines",
    ]
    pairs = list(zip(every_render(sc26()), every_render(sc27()), strict=True))
    assert pairs and all((a.kind, a.text) == (b.kind, b.text) for a, b in pairs)
    assert {(a.kind, a.template, b.template) for a, b in pairs if a.template != b.template} == {
        ("prompt", "p2m/prompt/v23", "p2m/prompt/v27")
    }
    pre = precheck.prompt(sc27(), PRECHECK_LEAF, PRECHECK_OUTLINE, precheck.steps(PRECHECK_OUTLINE, 12))
    assert pre != precheck.prompt(sc26(), PRECHECK_LEAF, PRECHECK_OUTLINE, precheck.steps(PRECHECK_OUTLINE, 12))


# the leaf's definitions as v27's pre-check reads them: a preamble that declares one itself, and a module
PRECHECK_DEFS_LEAF: Json = {
    **PRECHECK_LEAF,
    "preamble": "import Mathlib\n\nnamespace Example\n\ndef top (a b : Nat) : Nat := max a b\n",
}
PRECHECK_DEFS: dict[str, str] = {"Example_Weight": "import Mathlib\n\ndef Example.weight (n : Nat) : Nat := 2 * n\n"}


@pytest.mark.parametrize("case", ["definitions", "none"])
def test_v27_precheck_prompt(case: str, snap: SnapshotAssertion) -> None:
    """v27's pre-check prompt: the corrected last paragraph (a flagged step may be sent back to the outline), and the
    leaf's definitions when it has any to show; without, the section is left out."""
    leaf, defs = (PRECHECK_DEFS_LEAF, PRECHECK_DEFS) if case == "definitions" else (PRECHECK_LEAF, {})
    p = precheck.prompt(sc27(), leaf, PRECHECK_OUTLINE, precheck.steps(PRECHECK_OUTLINE, 12), defs)
    assert f"# precheck (precheck, v27: {case})\n\n{p}\n" == snap


def earlier(trial: str, gen: int, outcome: str = "refused", **kw: Any) -> Json:
    e: Json = {"trial": trial, "gen": gen, "accepted": outcome == "outline", "outcome": outcome, "reasons": []}
    return {**e, "not_written": False, "time_cap": False, "notes": None, **kw}


EARLIER: list[Json] = [
    earlier(
        "t3",
        2,
        time_cap=True,
        reasons=[
            {"round": 1, "outcome": "compile_error", "text": "error: line 4\nunknown identifier 'half_le'"},
            {"round": 2, "outcome": "refused", "text": "the outline's theorem is not the statement's: `0 < n` added"},
        ],
        notes="Tried induction on n.\nThe odd case needs `0 < n`, which the statement does not give.",
    ),
    earlier("t3", 1, "no-progress", not_written=True),
    earlier("t2", 1, "outline", notes="Cut into the even and the odd case; the odd case failed twice."),
    earlier(
        "t1", 1, reasons=[{"round": None, "outcome": "refused", "text": "`Example.half` has already been declared"}]
    ),
]
REFUSED_BEFORE: Json = PROMPTS["outline-rejected-history"][0]["task"]  # this trial's outlines were refused before
# (the leaf with the earlier trials' outline tasks, the same leaf without them)
V27_CASES: dict[str, tuple[Json, Json]] = {
    # a retried leaf's first outline: no outline of this trial yet
    "earlier-outlines": (rc.leaf(rc.outline_task(earlier_outlines=EARLIER)), rc.leaf(rc.outline_task())),
    # one earlier task that kept its notes only
    "earlier-outlines-notes-only": (
        rc.leaf(
            rc.outline_task(earlier_outlines=[earlier("t2", 1, "outline", notes="Three lemmas, the last is hard.")])
        ),
        rc.leaf(rc.outline_task()),
    ),
    # a later outline of the trial: after what the earlier outlines found, before this trial's own refusals
    "earlier-outlines-after-a-refusal": (
        rc.leaf({**REFUSED_BEFORE, "earlier_outlines": EARLIER[:1]}),
        rc.leaf(dict(REFUSED_BEFORE)),
    ),
}


@pytest.mark.parametrize("case", list(V27_CASES))
def test_v27_first_prompt(case: str, snap: SnapshotAssertion) -> None:
    """An outline prompt with the earlier trials' outline tasks, as a diff from the same leaf without them; v26
    renders both leaves alike (it has no such section)."""
    with_, without = V27_CASES[case]
    m = prompts.first_prompt(sc27(), prompts.leaf_from_json(with_), 110, 90)
    base = prompts.first_prompt(sc27(), prompts.leaf_from_json(without), 110, 90)
    diff = "".join(difflib.unified_diff(shown(base).splitlines(True), shown(m).splitlines(True), "v26", case, n=2))
    assert diff and not [ln for ln in diff.splitlines()[2:] if ln.startswith("-")]  # the section is added, no more
    assert f"# {m.kind} ({m.template}), v27, as a diff from the same leaf without it\n\n{diff}" == snap
    old = [prompts.first_prompt(sc26(), prompts.leaf_from_json(x), 110, 90).text for x in (with_, without)]
    assert old[0] == old[1] == base.text


# ----------------------------------------------------------------------------- v28: the budget in tokens


@functools.cache
def sc28() -> scaffold.Scaffold:
    return scaffold.load("v28")


# the texts v28 pins in its own version: each states a budget in tokens (or says a cap was time or tokens)
V28_TEXTS = ("fix/budget", "prompt/earlier-outline-time-cap", "prompt/false-exit", "prompt/frame")


def test_v28_states_each_budget_in_tokens() -> None:
    """v28 sends v27's messages but where one states a budget: there it says the tokens of the model's own output
    (the minutes at the anchor, 3,000 a minute), and the prompt and the fix message carry new ids. Every other text
    is v27's, pinned as it is."""
    assert {k: v for k, v in sc28().texts.by_name.items() if k not in V28_TEXTS} == {
        k: v for k, v in sc27().texts.by_name.items() if k not in V28_TEXTS
    }
    assert set(sc28().texts.by_name) == set(sc27().texts.by_name)
    assert all(sc28().texts.text(k) != sc27().texts.text(k) for k in V28_TEXTS)
    pairs = list(zip(every_render(sc27()), every_render(sc28()), strict=True))
    changed = 0
    for a, b in pairs:
        assert a.kind == b.kind
        old, new = a.text.splitlines(), b.text.splitlines()
        assert len(old) == len(new)
        for x, y in zip(old, new, strict=True):
            if x != y:
                changed += 1
                assert "minutes" in x and "tokens" in y and "minutes" not in y, (x, y)
    assert changed
    assert {(a.kind, a.template, b.template) for a, b in pairs if a.template != b.template} == {
        ("prompt", "p2m/prompt/v27", "p2m/prompt/v28"),
        ("fix", "p2m/fix/v3", "p2m/fix/v4"),
    }


# (a v28 message, the same under v27)
V28_CASES: dict[str, Callable[[scaffold.Scaffold], prompts.Message]] = {
    "outline": lambda s: prompts.first_prompt(s, prompts.leaf_from_json(BASES["outline"]), 110, 110),
    "hole": lambda s: prompts.first_prompt(s, prompts.leaf_from_json(BASES["hole"]), 110, 90),
    "fix": lambda s: prompts.fix_message(s, prompts.fix_from_json(next(iter(FIXES.values())))),
    "earlier-outlines": lambda s: prompts.first_prompt(
        s, prompts.leaf_from_json(V27_CASES["earlier-outlines"][0]), 110, 90
    ),
}


@pytest.mark.parametrize("case", list(V28_CASES))
def test_v28_budget_text(case: str, snap: SnapshotAssertion) -> None:
    """A v28 message as a diff from v27's: the budget sentence in tokens."""
    a, b = V28_CASES[case](sc27()), V28_CASES[case](sc28())
    diff = "".join(difflib.unified_diff(shown(a).splitlines(True), shown(b).splitlines(True), "v27", case, n=1))
    assert diff
    assert f"# {b.kind} ({b.template}), v28, as a diff from v27\n\n{diff}" == snap
