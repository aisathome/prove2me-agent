# SPDX-License-Identifier: Apache-2.0
"""What each reader backend actually sends to its model, as committed snapshots, and the rules every prompt keeps.

The snapshots are the exact request each backend makes for one candidate, captured at the backend's transport seam
(the Qwen reader's opener, the Claude Code reader's subprocess call, the Claude API client). A change to a brief, the
rubric or the code that assembles them changes a file under `__snapshots__/test_prompts/`, so a pull request shows the
words a model will read. The cases come from `typing.get_args(Kind)`: a new reader kind gets no snapshot until one is
written and reviewed (syrupy fails on a missing snapshot, and on one no test uses).

Update after a deliberate change: `uv run pytest tests/snapshots/test_prompts.py --snapshot-update`, then read the diff.
"""

from __future__ import annotations

import json
import re
import sys
import urllib.request
from types import SimpleNamespace
from typing import Any, cast, get_args

import pytest
from syrupy.assertion import SnapshotAssertion
from syrupy.extensions.single_file import SingleFileSnapshotExtension, WriteMode

from prove2me_agent.selection import readers, rubric
from prove2me_agent.selection.config import QwenConfig
from prove2me_agent.selection.shapes import Readable, Reading

KINDS: tuple[readers.Kind, ...] = get_args(readers.Kind)
DEF = "def Foo.bar (n : Nat) : Nat := n + 1"
ANSWER: dict[str, Any] = {
    "signals": ["finite", "short_chain", "standard"],
    "note": "n",
    "trivial": False,
    "uncertain": False,
    "false_risk": False,
    "recursive_def": False,
    "recursive_note": "none",
}


class Text(SingleFileSnapshotExtension):
    """One plain-text file per snapshot, so a diff shows the words."""

    _write_mode = WriteMode.TEXT
    file_extension = "txt"


@pytest.fixture
def snap(snapshot: SnapshotAssertion) -> SnapshotAssertion:
    return snapshot.use_extension(Text)


def candidate(kind: readers.Kind) -> str:
    """One candidate's batch text, as the pipeline builds it."""
    row = {
        "theorem_name": "Foo.bar_pos",
        "theorem_title": "bar is positive",
        "natural_language_statement": "For every n, bar n is positive.",
        "preamble": "import Defs.Foo",
        "formal_statement": "theorem Foo.bar_pos (n : Nat) : 0 < Foo.bar n := sorry",
    }
    reading: Reading = {
        "reader": "qwen-first",
        "class": "easy",
        "signals": ["finite", "short_chain", "standard"],
        "note": "n",
        "trivial": False,
        "uncertain": False,
        "false_risk": False,
        "checked_by": None,
    }
    shown: dict[readers.Kind, Reading | None] = {"first": None, "check": reading}
    item: Readable = {"row": row, "closure": ["Foo.bar"], "reading": shown[kind]}
    return readers.batch_text([item], {"Foo.bar": {"definition": DEF}}, kind)


def qwen_request(kind: readers.Kind) -> dict[str, Any]:
    sent: list[dict[str, Any]] = []

    class Resp:
        def __init__(self):
            self.headers = {"Content-Type": "text/event-stream"}

        def __enter__(self):
            return self

        def __exit__(self, *a: Any):
            return False

        def __iter__(self):
            delta = {"choices": [{"delta": {"content": json.dumps(ANSWER)}, "finish_reason": "stop"}]}
            return iter([f"data: {json.dumps(delta)}\n\n".encode(), b"data: [DONE]\n\n"])

    def opener(req: urllib.request.Request, timeout: float) -> Resp:
        sent.append(json.loads(cast(bytes, req.data)))
        return Resp()

    reader = readers.QwenReader(QwenConfig(), api_key="sk-test-not-a-real-key", opener=opener)
    assert reader.read(kind, candidate(kind), ["Foo.bar_pos"])
    assert len(sent) == 1
    return sent[0]


def claude_code_request(kind: readers.Kind) -> tuple[list[str], str]:
    sent: list[tuple[list[str], str]] = []

    def run(cmd: list[str], **kw: Any) -> SimpleNamespace:
        sent.append((cmd, kw["input"]))
        out = {"type": "result", "is_error": False, "result": json.dumps({"Foo.bar_pos": ANSWER})}
        return SimpleNamespace(returncode=0, stdout=json.dumps(out), stderr="")

    reader = readers.ClaudeCodeReader(exe=sys.executable, local=True, run=run, env={"PATH": ""})
    assert reader.read(kind, candidate(kind), ["Foo.bar_pos"])
    assert len(sent) == 1
    cmd, prompt = sent[0]
    return ["claude", *cmd[1:]], prompt


def anthropic_request(kind: readers.Kind) -> dict[str, Any]:
    sent: list[dict[str, Any]] = []
    final = SimpleNamespace(
        stop_reason="end_turn", content=[SimpleNamespace(type="text", text=json.dumps({"Foo.bar_pos": ANSWER}))]
    )

    class Stream:
        def __enter__(self):
            return self

        def __exit__(self, *a: Any):
            return False

        def get_final_message(self):
            return final

    def stream(**kw: Any):
        sent.append(kw)
        return Stream()

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))
    reader = readers.AnthropicReader(model="claude-opus-5-5", client=client)
    assert reader.read(kind, candidate(kind), ["Foo.bar_pos"])
    assert len(sent) == 1
    return sent[0]


def prompts(kind: readers.Kind) -> dict[str, str]:
    """Every text a backend sends for one candidate of this kind."""
    a = anthropic_request(kind)
    return {
        "qwen": qwen_request(kind)["messages"][0]["content"],
        "claude-code": claude_code_request(kind)[1],
        "anthropic-system": a["system"],
        "anthropic-user": a["messages"][0]["content"],
    }


# ----------------------------------------------------------------------------- snapshots


@pytest.mark.parametrize("kind", KINDS)
def test_qwen_request(kind: readers.Kind, snap: SnapshotAssertion) -> None:
    body = qwen_request(kind)
    content = body.pop("messages")[0]["content"]
    assert snap(name="settings") == json.dumps(body, indent=2, sort_keys=True) + "\n"
    assert snap(name="prompt") == content


@pytest.mark.parametrize("kind", KINDS)
def test_claude_code_request(kind: readers.Kind, snap: SnapshotAssertion) -> None:
    cmd, prompt = claude_code_request(kind)
    assert snap(name="command") == " ".join(json.dumps(c) if not c or " " in c else c for c in cmd) + "\n"
    assert snap(name="prompt") == prompt


@pytest.mark.parametrize("kind", KINDS)
def test_anthropic_request(kind: readers.Kind, snap: SnapshotAssertion) -> None:
    kw = anthropic_request(kind)
    system, messages = kw.pop("system"), kw.pop("messages")
    assert snap(name="settings") == json.dumps(kw, indent=2, sort_keys=True) + "\n"
    assert snap(name="system") == system
    assert snap(name="user") == messages[0]["content"]


# ----------------------------------------------------------------------------- rules every prompt keeps


@pytest.mark.parametrize("kind", KINDS)
def test_every_prompt_holds_its_own_brief_and_the_rubric_and_no_other_brief(kind: readers.Kind) -> None:
    own = rubric.text(readers.brief_file(kind))
    others = [rubric.text(readers.brief_file(k)) for k in KINDS if k != kind]
    rubric_head = next(x for x in rubric.text("rubric.md").splitlines() if x.startswith("#"))
    for backend, text in prompts(kind).items():
        if backend == "anthropic-user":
            assert "Foo.bar_pos" in text
            continue
        # the first heading of the brief and of the rubric, which every backend keeps
        assert next(x for x in own.splitlines() if x.startswith("#")) in text, backend
        assert rubric_head in text, backend
        for other in others:
            assert next(x for x in other.splitlines() if x.startswith("#")) not in text, backend
        for signal in rubric.SIGNALS:
            assert signal in text, (backend, signal)


@pytest.mark.parametrize("kind", KINDS)
def test_no_prompt_has_an_unfilled_placeholder_or_a_missing_value(kind: readers.Kind) -> None:
    for backend, text in prompts(kind).items():
        assert not re.search(r"\{[a-z_]+\}", text), backend  # a str.format field left unfilled
        assert "None" not in text, backend  # an f-string field that was missing


@pytest.mark.parametrize("kind", KINDS)
def test_no_request_carries_a_licence_header(kind: readers.Kind) -> None:
    # the data files start with an SPDX comment for the repository's licence tooling; a reader is never sent it
    requests = {
        "qwen": json.dumps(qwen_request(kind)),
        "claude-code": json.dumps(claude_code_request(kind)),
        "anthropic": json.dumps(anthropic_request(kind)),
        **prompts(kind),
    }
    for backend, text in requests.items():
        assert "SPDX" not in text, backend
        assert "<!--" not in text, backend


def test_prompt_text_drops_only_the_comment_lines() -> None:
    for name in ("rubric.md", *(readers.brief_file(k) for k in KINDS)):
        raw = rubric.text(name)
        assert raw.startswith("<!-- SPDX-License-Identifier:")  # the test is about something
        kept = [x for x in raw.splitlines(keepends=True) if not x.startswith("<!--")]
        assert rubric.prompt_text(name) == "".join(kept), name


def test_a_first_reading_sees_definitions_cut_and_a_check_sees_them_whole() -> None:
    long_def = "x" * (readers.FIRST_DEF_CHARS + 10)
    item: Readable = {"row": {"theorem_name": "A", "formal_statement": "s"}, "closure": ["D"], "reading": None}
    first = readers.batch_text([item], {"D": {"definition": long_def}}, "first")
    check = readers.batch_text([item], {"D": {"definition": long_def}}, "check")
    assert long_def not in first and long_def[: readers.FIRST_DEF_CHARS] in first
    assert long_def in check


def test_every_kind_has_a_brief_and_an_answer_form() -> None:
    assert set(readers.ANSWER) == set(KINDS)
    for kind in KINDS:
        assert rubric.text(readers.brief_file(kind)).strip()
