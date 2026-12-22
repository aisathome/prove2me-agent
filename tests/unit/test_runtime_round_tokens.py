# SPDX-License-Identifier: Apache-2.0
"""A round's completion tokens, a record no decision reads: counted from the round's step_finish events
(`rounds.round_tokens`), summed into the ledger's records (`holes.record.tokens`) and the results table's line
(`leafrow.round_tokens`), and set against the model minutes in a trial's summary (test_runtime_ops)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, cast

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

from aisathome_harness import evidence as HE

from prove2me_agent.runtime import leafrow as LR
from prove2me_agent.runtime import rounds as RD
from prove2me_agent.runtime import watches as W
from prove2me_agent.runtime.holes import extract as E
from prove2me_agent.runtime.holes import record as RC
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger
from prove2me_agent.runtime.spec_types import ModelRun

Json = dict[str, Any]
LF: Json = {"id": "p2m-0a1b2c", "group": "open", "theorem_name": "Foo.bar"}


def finish(ts: int, output: int | None, reasoning: int = 0, inp: int = 0, read: int = 0, write: int = 0) -> Json:
    """A step_finish event as opencode writes it; `output` None: one without token counts."""
    part: Json = {"type": "step-finish", "messageID": f"m{ts}"}
    if output is not None:
        part["tokens"] = {
            "input": inp,
            "output": output,
            "reasoning": reasoning,
            "cache": {"read": read, "write": write},
        }
    return {"type": "step_finish", "timestamp": ts, "part": part}


def write_events(raw: Path, *rounds: list[Json]) -> list[int]:
    """events.jsonl with each round's events in turn; returns each round's `events_start`."""
    starts: list[int] = []
    data = b""
    for evs in rounds:
        starts.append(len(data))
        data += b"".join(json.dumps(e, separators=(",", ":")).encode() + b"\n" for e in evs)
    (raw / RD.EVENTS).write_bytes(data)
    return starts


def test_step_usage_reads_the_endpoints_counts() -> None:
    assert W.step_usage(finish(1, 40, reasoning=60, inp=10, read=900, write=5)) == (100, 915)
    assert W.step_usage(finish(1, 7)) == (7, 0)
    assert W.step_usage(finish(1, None)) is None  # no counts
    assert W.step_usage(finish(1, 0)) is None  # every count 0: the endpoint sent no usage
    bad = finish(1, 3)
    cast(Json, bad["part"])["tokens"]["output"] = "many"
    assert W.step_usage(bad) is None
    assert W.turn_tokens(finish(1, 40, reasoning=60)) == 100  # the watches' count is the same


def test_a_rounds_tokens_are_its_own_step_finishes(tmp_path: Path) -> None:
    r1 = [
        {"type": "step_start", "timestamp": 1},
        finish(2, 100, reasoning=400, inp=50, read=1000),
        {"type": "step_start", "timestamp": 3},
        {"type": "error", "timestamp": 4, "error": {"message": "preempted for a person"}},  # no step_finish: nothing
        {"type": "step_start", "timestamp": 5},
        {"type": "retry", "timestamp": 6},
        finish(7, 20, inp=10, read=1500, write=30),  # the retried step: its answering attempt's usage
    ]
    r2 = [
        {"type": "step_start", "timestamp": 10},
        finish(11, None),  # no usage: counted apart, never estimated
        {"type": "step_start", "timestamp": 12},
        finish(13, 0),
        {"type": "step_start", "timestamp": 14},
        finish(15, 3000, inp=5, read=2000),
        {"type": "step_start", "timestamp": 16},  # left open by a stop: nothing
    ]
    s1, s2 = write_events(tmp_path, r1, r2)
    assert RD.round_tokens(tmp_path, {"events_start": s1}) == {
        "completion_tokens": 500 + 20 + 3000,  # round 1's record counts to the end of the events it has
        "prompt_tokens": 1050 + 1540 + 2005,
        "steps_without_usage": 2,
    }
    assert RD.round_tokens(tmp_path, {"events_start": s2}) == {
        "completion_tokens": 3000,
        "prompt_tokens": 2005,
        "steps_without_usage": 2,
    }
    # a round the endpoint consumed and the harness ran again: the retry's record counts from where it began (the
    # consumed attempt has its own record), not from the round's start
    retried = {"events_start": s1, "retry_from": {"segment": 2, "events_offset": s2, "steps": 2}}
    assert RD.round_tokens(tmp_path, retried) == RD.round_tokens(tmp_path, {"events_start": s2})
    (tmp_path / RD.EVENTS).write_bytes(b"")
    assert RD.round_tokens(tmp_path, {}) == dict.fromkeys(RD.TOKEN_KEYS, 0)
    (tmp_path / RD.EVENTS).unlink()
    assert RD.round_tokens(tmp_path, {}) == dict.fromkeys(RD.TOKEN_KEYS)  # unread: not counted, not 0
    (tmp_path / RD.EVENTS).mkdir()  # there, but not readable as a file
    assert RD.round_tokens(tmp_path, {}) == dict.fromkeys(RD.TOKEN_KEYS)


class Host:
    """`rounds.RoundHost` with nothing to say: a round of no tool calls, scored."""

    def classify(self, raw: Path, rm: Json, outcome: str) -> Json:
        return {"unscored": None, "gateway_errors": 0, "pii_refusals": 0, "round_steps": 2}

    def behaviour(self, raw: Path, rm: Json, n: int) -> Json:
        return {}

    def scan_lines(self, text: str) -> Json:
        return {}

    def error_count(self, log: str) -> int:
        return 0

    def lean_errors(self, log: str, neg: bool) -> list[str]:
        return []

    def env_check_error(self, check: Json) -> bool:
        return False

    def model_s_from(self, raw: Path, rm: Json, start: int) -> float:
        return 0.0

    def now(self) -> float:
        return 0.0


def test_the_round_record_carries_the_counts_beside_its_minutes(tmp_path: Path) -> None:
    write_events(tmp_path, [{"type": "step_start", "timestamp": 1}, finish(2, 1200, inp=30), finish(3, None)])
    rec = RD.record_round(tmp_path, {"model_s": 120, "events_start": 0}, {"outcome": "compile_error"}, 1, Host())
    assert rec["model_min"] == 2.0
    assert {k: rec[k] for k in RD.TOKEN_KEYS} == {
        "completion_tokens": 1200,
        "prompt_tokens": 30,
        "steps_without_usage": 1,
    }


# ----------------------------------------------------------------------------- the ledger and the results table


@pytest.fixture
def led(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Ledger:
    monkeypatch.setattr(E, "now", lambda: "2000-01-01T00:00:00Z")
    return Ledger(DirStore(tmp_path / "bucket"), "env")


def spec(role: str, task: str, **v5: Any) -> ModelRun:
    return cast(
        ModelRun,
        {
            "v": 2,
            "scaffold": "v22",
            "trial": "t9",
            "leaf": "N01",
            "leaf_id": "p2m-abc123",
            "group": "g1",
            "task": task,
            "v5": {"role": role, "gen": 1, "task": task, "key": "k1", **v5},
        },
    )


COUNTED: list[Json] = [
    {"round": 1, "model_min": 10.0, "completion_tokens": 30000, "prompt_tokens": 9, "steps_without_usage": 0},
    {"round": 2, "model_min": 2.5, "completion_tokens": 7000, "prompt_tokens": 9, "steps_without_usage": 2},
]
OLD: list[Json] = [{"round": 1, "model_min": 10.0}, {"round": 2, "model_min": 2.5, "completion_tokens": 7000}]


def test_the_ledgers_records_sum_their_rounds_tokens(led: Ledger) -> None:
    assert RC.tokens(COUNTED) == {"completion_tokens": 37000, "steps_without_usage": 2}
    assert RC.tokens(COUNTED[:1]) == {"completion_tokens": 30000}  # every step reported usage
    assert RC.tokens(OLD) == {} and RC.tokens([]) == {} and RC.tokens(None) == {}  # a round without: not counted
    unread = [{**COUNTED[0], "completion_tokens": None}]
    assert RC.tokens(unread) == {}

    hole = RC.record_hole(led, spec("hole", "t9-h1"), {"outcome": "compile_error"}, None, {}, COUNTED)
    assert (hole["model_min"], hole["completion_tokens"], hole["steps_without_usage"]) == (12.5, 37000, 2)
    run = RC.record_outline_run(led, spec("skeleton", "t9-s1"), {"outcome": "outline"}, COUNTED)
    assert (run["model_min"], run["completion_tokens"]) == (12.5, 37000)
    rest = RC.record_rest(led, spec("rest", "t9-r1"), "compile_error", None, rounds=COUNTED)
    assert rest["completion_tokens"] == 37000
    asm = RC.record_asm_repair(led, spec("asm_repair", "t9-a1", asm_repair=1), "compile_error", COUNTED)
    assert asm["completion_tokens"] == 37000

    old = RC.record_hole(led, spec("hole", "t9-h2"), {"outcome": "compile_error"}, None, {}, OLD)
    assert old["model_min"] == 12.5 and "completion_tokens" not in old and "steps_without_usage" not in old
    assert "completion_tokens" not in RC.record_rest(led, spec("rest", "t9-r2"), "compile_error", None)


def test_the_results_tables_line_sums_the_rounds_tokens(tmp_path: Path) -> None:
    assert LR.round_tokens(COUNTED) == {"completion": 37000, "prompt": 18, "steps_without_usage": 2}
    assert LR.round_tokens(OLD) is None and LR.round_tokens([]) is None
    rounds = [{**r, "outcome": "compile_error"} for r in COUNTED]
    HE.save_rounds(tmp_path, {"rounds": rounds, "final": {"outcome": "compile_error", "scored": True}})
    row, _ = LR.leaf_row(LF, tmp_path)
    assert row["model_min"] == 12.5 and row["round_tokens"] == LR.round_tokens(COUNTED)
