# SPDX-License-Identifier: Apache-2.0
"""The runtime's part of the test corpus: research v22's messages, rendered again by this package.

The corpus (tests/regression/README.md) holds `runtime/v22.json`: for every model task of the recorded v21 and v22
runs the research runtime's replay covers, its inputs in this package's format with the first prompt and every
follow-up message the research code rendered (`recorded`), and perturbed inputs for the sections and branches those
tasks never reached, with their research texts (`perturbed`: first prompts, fix messages, nudges).

Git holds a summary per case set, `tests/expected/runtime-v22.json`: the counts, how many messages are byte-identical
to research's, and a sha256 over the messages this package renders. When a digest no longer matches, `explain` lists
which messages differ from the research texts in the corpus, with a diff.
"""

from __future__ import annotations

import difflib
import functools
import hashlib
import json
import os
from collections import Counter
from collections.abc import Callable, Iterator
from typing import Any, cast

import pytest
import recordings

from prove2me_agent.runtime import prompts, scaffold

FILE = "runtime/v22.json"  # in the corpus
SUMMARY = "runtime-v22.json"  # in tests/expected/
SETS = ("recorded", "perturbed")
SHOWN = 3  # messages whose diff a mismatch prints
ROLE_ORDER = ("outline", "hole", "rest")

Json = dict[str, Any]


def load() -> Json:
    """The runtime part of the corpus, or skip the calling test with the reason (fail when the corpus is required)."""
    try:
        path = recordings.root() / FILE
        if not path.exists():
            raise recordings.Unavailable(f"no {FILE} in {path.parent.parent}")
    except recordings.Unavailable as e:
        msg = f"test corpus not available: {e} (see tests/regression/README.md)"
        if os.environ.get(recordings.REQUIRED) == "1":
            pytest.fail(msg)
        pytest.skip(msg)
    return cast(Json, json.loads(path.read_text(encoding="utf-8")))


def expected() -> Json:
    return cast(Json, json.loads((recordings.EXPECTED / SUMMARY).read_text(encoding="utf-8")))


@functools.cache
def sc() -> scaffold.Scaffold:
    return scaffold.load("v22")


def followup(kind: str, params: Json, slug: str) -> prompts.Message:
    """A follow-up message of a session, from the kind and values the corpus recorded."""
    s = sc()
    match kind:
        case "fix":
            return prompts.fix_message(s, prompts.fix_from_json(params))
        case "resume":
            return prompts.resume(s, params["interruption"])
        case "first-edit":
            return prompts.first_edit(s, slug)
        case "outline-first-edit":
            return prompts.outline_first_edit(s, slug)
        case "plan-nudge":
            return prompts.plan_nudge(s, slug)
        case "drop-switch":
            return prompts.drop_switch(s, slug)
        case "progress-nudge":
            return prompts.progress_nudge(s, slug, params["n"], params["k"])
        case "write-again":
            return prompts.write_again(s, slug, params["n"])
        case "churn-nudge":
            return prompts.churn(s, slug, params["k"])
        case "go-on":
            return prompts.go_on(s, slug)
        case "loop":
            return prompts.loop(s, params["signature"], params["count"])
        case "reread-nudge":
            return prompts.reread(s, params["signature"], params["count"])
        case _:
            raise AssertionError(f"the corpus names a follow-up kind this package does not render: {kind}")


Item = tuple[str, str, Callable[[], prompts.Message], str]  # (id, kind, render, research's text)


def items(doc: Json, which: str) -> Iterator[Item]:
    """Every message of case set `which`: an id (`<case>/<n>`), its kind, how to render it, and research's text."""
    match which:
        case "recorded":
            for c in doc["recorded"]:
                leaf = prompts.leaf_from_json(c["leaf"])
                render = functools.partial(prompts.first_prompt, sc(), leaf, c["steps"], c["minutes"])
                yield f"{c['case']}/0", "prompt", render, c["prompt"]
                for i, m in enumerate(c["followups"], 1):
                    render = functools.partial(followup, m["kind"], m["params"], leaf.statement.slug)
                    yield f"{c['case']}/{i}", m["kind"], render, m["text"]
        case "perturbed":
            p = doc["perturbed"]
            for c in p["prompts"]:
                leaf = prompts.leaf_from_json(c["leaf"])
                render = functools.partial(prompts.first_prompt, sc(), leaf, c["steps"], c["minutes"])
                yield f"prompt-{c['case']}", "prompt", render, c["prompt"]
            for c in p["fixes"]:
                render = functools.partial(prompts.fix_message, sc(), prompts.fix_from_json(c["fix"]))
                yield f"fix-{c['case']}", "fix", render, c["text"]
            for c in p["nudges"]:
                render = functools.partial(followup, c["kind"], c["params"], c["slug"])
                yield f"nudge-{c['case']}", c["kind"], render, c["text"]
        case _:
            raise AssertionError(f"no case set {which}")


def rendered(doc: Json, which: str) -> list[tuple[str, str, str]]:
    """(id, the package's text, research's text) for every message of a case set; a kind that differs fails."""
    out: list[tuple[str, str, str]] = []
    for ident, kind, render, research in items(doc, which):
        m = render()
        assert m.kind == kind, f"{ident}: rendered as {m.kind}, recorded as {kind}"
        out.append((ident, m.text, research))
    return out


def digest(msgs: list[tuple[str, str, str]]) -> str:
    """The sha256 of the package's messages: of compact JSON `[[id, sha256 of the text], ...]`."""
    rows = [[ident, hashlib.sha256(text.encode()).hexdigest()] for ident, text, _ in msgs]
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


def counts(doc: Json, which: str) -> Json:
    match which:
        case "recorded":
            rec = doc["recorded"]
            roles = Counter(str(c["leaf"]["task"]["role"]) for c in rec)
            followups = sum(len(c["followups"]) for c in rec)
            by_role = {r: roles[r] for r in ROLE_ORDER if roles[r]}
            return {"tasks": len(rec), **by_role, "followups": followups, "messages": len(rec) + followups}
        case "perturbed":
            n = {k: len(v) for k, v in doc["perturbed"].items()}
            return {**n, "messages": sum(n.values())}
        case _:
            raise AssertionError(f"no case set {which}")


def summary(doc: Json) -> Json:
    """What tests/expected/runtime-v22.json holds."""
    msgs = {w: rendered(doc, w) for w in SETS}
    return {
        "scaffold": doc["scaffold"],
        "counts": {w: counts(doc, w) for w in SETS},
        "same_as_research": {w: sum(text == research for _, text, research in msgs[w]) for w in SETS},
        "digests": {w: digest(msgs[w]) for w in SETS},
    }


def explain(doc: Json, which: str, want: Json) -> str:
    """How case set `which` differs from the summary `want`: the messages that differ from research's, with diffs."""
    msgs = rendered(doc, which)
    got_counts, got_same, got_digest = counts(doc, which), sum(t == r for _, t, r in msgs), digest(msgs)
    same = want["same_as_research"][which]
    lines = [f"{which}: {got_same} of {len(msgs)} messages are research v22's byte for byte, the summary says {same}"]
    if got_counts != want["counts"][which]:
        lines.append(f"counts: {got_counts}, the summary says {want['counts'][which]}")
    if got_digest != want["digests"][which]:
        lines.append(f"digest: {got_digest[:12]}..., the summary says {want['digests'][which][:12]}...")
    differ = [(i, t, r) for i, t, r in msgs if t != r]
    if differ:
        lines.append(f"differ from research ({len(differ)}): " + ", ".join(i for i, _, _ in differ[:20]))
        for ident, text, research in differ[:SHOWN]:
            old, new = (f"{x}\n".splitlines(True) for x in (research, text))
            diff = difflib.unified_diff(old, new, "research", "package", n=2)
            lines.append(f"--- {ident}\n" + "".join(diff)[:3000])
    elif got_digest != want["digests"][which]:
        lines.append("every message is research's: the summary is stale (tools/corpus.py update-expected)")
    return "\n".join(lines)
