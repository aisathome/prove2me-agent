# SPDX-License-Identifier: Apache-2.0
"""A finished task's records (runtime/leafrow.py): the results table's line from rounds.json and the round files, the
`unfinished` name, and the outline task's cost from its events and steps."""

from __future__ import annotations

import gzip
import json
import os
from pathlib import Path
from typing import Any

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

from aisathome_harness import evidence as HE

from prove2me_agent.runtime import leafrow as LR

Json = dict[str, Any]
LF: Json = {"id": "p2m-0a1b2c", "group": "open", "theorem_name": "Foo.bar"}
SOL = "Solutions/Sol_foo.lean"


def no_edit(cmd: str) -> bool:
    return False


def edits(cmd: str) -> bool:
    return "sed -i" in cmd or "python" in cmd


def beh(**kw: Any) -> Json:
    b: Json = {"tool_calls": 10, "builds": 2, "lean_queries": 1, "library_search_calls": 3, "long_turns": 1}
    b.update(kw)
    return b


def test_leaf_row_reads_the_rounds_and_names_a_sorry_refusal_unfinished(tmp_path: Path) -> None:
    rounds: list[Json] = [
        {
            "round": 1,
            "outcome": "refused",
            "detail": "sorry",
            "steps": 30,
            "model_min": 10.04,
            "awake_min": 12.0,
            "cap": "steps",
            "gateway_errors": 1,
            "first_edit_nudge": {"at_step": 8},
            "behaviour": beh(first_write_step=4, lean_runs=3, checks=2),
        },
        {
            "round": 2,
            "outcome": "refused",
            "detail": "Solutions/Neg_foo.lean: sorry",
            "unscored": "gateway",
            "steps": 5,
            "model_min": 2.0,
            "awake_min": None,
            "file": "neg",
            "solution": {"outcome": "no_solution"},
            "behaviour": beh(lean_runs=1, checks=1),
        },
    ]
    final: Json = {"outcome": "refused", "scored": True, "proved_in_round": None, "rounds": 2}
    HE.save_rounds(tmp_path, {"rounds": rounds, "final": final})
    (tmp_path / "solution.round1.lean").write_text("theorem x : True := by\n  sorry -- sorry\n  sorry\n")
    (tmp_path / "solution.round2.lean").write_text("sorry\n")
    usage = {"assistant_messages": 4, "prompt": 100, "cached_read": 900, "completion": 50}
    (tmp_path / "run.json").write_text(json.dumps({"session_usage": usage}))
    row, name = LR.leaf_row(LF, tmp_path)
    assert name == "unfinished" == row["outcome"]
    assert row["round_outcomes"] == ["unfinished", "unfinished (gateway)"]
    assert row["holes_by_round"] == [2, None]
    assert (row["steps"], row["model_min"], row["awake_min"]) == (35, 12.0, 12.0)
    assert row["caps"] == ["steps", None] and row["first_write_step"] == 4
    assert row["first_edit_nudge"] == {"at_step": 8} and row["gateway_errors"] == 1
    assert (row["builds"], row["lean_queries"], row["lean_runs"], row["checks"]) == (4, 2, 4, 3)
    assert row["library_search_share"] == 0.3 and row["long_turns"] == 2
    assert (row["tokens_in"], row["tokens_cached"], row["tokens_out"]) == (100, 900, 50)
    assert row["detail"] == "Solutions/Neg_foo.lean: sorry" and row["rounds"] == 2
    assert (row["id"], row["group"], row["theorem"], row["scored"]) == ("p2m-0a1b2c", "open", "Foo.bar", True)


def test_leaf_row_of_a_task_that_never_ran(tmp_path: Path) -> None:
    (tmp_path / "run.json").write_text(json.dumps({"session_usage": {"prompt": 5}}))  # no assistant messages
    row, name = LR.leaf_row(LF, tmp_path)
    assert name == "not run" == row["outcome"] and row["rounds"] == 0
    assert row["lean_runs"] is None and row["checks"] is None and row["library_search_share"] is None
    assert row["first_write_step"] is None and row["detail"] is None and row["tokens_in"] is None


def test_a_measure_missing_from_one_round_is_none(tmp_path: Path) -> None:
    rounds = [
        {"round": 1, "outcome": "proved", "behaviour": beh(lean_runs=1, tool_calls=0)},
        {"round": 2, "outcome": "proved"},
    ]
    HE.save_rounds(tmp_path, {"rounds": rounds, "final": {"outcome": "proved", "proved_in_round": 2}})
    (tmp_path / "solution.lean").write_text("sorry\n")  # only a single round's solution.lean counts
    row, name = LR.leaf_row(LF, tmp_path)
    assert name == "proved" and row["lean_runs"] is None and row["library_search_share"] is None
    assert row["holes_by_round"] == [None, None] and row["proved_in_round"] == 2
    assert LR.round_holes(tmp_path, [{"round": 1}]) == [1]


def test_outcome_names() -> None:
    assert LR.sorry_only({"refused_lines": {"sorry": [3]}})
    assert not LR.sorry_only({"refused_lines": {"sorry": [3], "native_decide": [4]}})
    assert not LR.sorry_only({"detail": "axioms"}) and not LR.sorry_only(None)
    assert LR.outcome_name("refused", {"detail": "sorry"}) == "unfinished"
    assert LR.outcome_name("refused", {"detail": "an axiom"}) == "refused"
    assert LR.outcome_name("proved", {"detail": "sorry"}) == "proved"
    assert LR.final_name({"outcome": None}, []) == "not run"
    assert LR.final_name({"outcome": "refused"}, [{"outcome": "refused", "detail": "sorry"}]) == "unfinished"
    assert LR.final_name(None, []) == "not run"


# ----------------------------------------------------------------------------- the outline's cost


def tool(mid: str, name: str, inp: Json, out: str = "") -> Json:
    return {"type": "tool_use", "part": {"messageID": mid, "tool": name, "state": {"input": inp, "output": out}}}


GREEN_OUT = f"p2m-check {SOL}\nbuild: ok\nwould be: refused (sorry ×3)\n"
BUILD_OUT = f"p2m-check {SOL}\nbuild: ok\nwould be: refused (sorry ×3, native_decide)\n"


def steps(tmp: Path, rows: list[Json]) -> None:
    (tmp / "steps.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows) + "not json\n[1]\n")


def events(tmp: Path, evs: list[Json], gz: bool = False) -> None:
    data = ("".join(json.dumps(e) + "\n" for e in evs) + "garbage\n").encode()
    if gz:
        with gzip.open(tmp / "events.jsonl.gz", "wb") as fh:
            fh.write(data)
    else:
        (tmp / "events.jsonl").write_bytes(data)


def one_round(tmp: Path, gz: bool = False) -> None:
    rows = [
        {"round": 1, "message_id": "m1", "model_s": 120, "completion_tokens": 9000},
        {"round": 1, "message_id": "m2", "model_s": 60, "completion_tokens": 100},
        {"round": 1, "message_id": "m3", "model_s": 30, "completion_tokens": 8000},
        {"round": 1, "message_id": "m4", "model_s": 60},
        {"round": 1, "message_id": "m5", "model_s": 90},
        {"round": 2, "message_id": "m6", "model_s": 600},
    ]
    steps(tmp, rows)
    evs = [
        {"type": "step_start"},
        tool("m1", "read", {"filePath": SOL}),
        tool("m2", "write", {"filePath": "/home/u/tree/" + SOL}),
        tool("m3", "bash", {"command": "p2m-check " + SOL}, BUILD_OUT),
        tool("m4", "bash", {"command": "p2m-check " + SOL}, GREEN_OUT),
        tool("m4", "write", {"filePath": "/home/u/NOTES.md"}),
        tool("m5", "bash", {"command": "ls"}),
        tool("", "bash", {"command": "echo x > NOTES.md"}),
    ]
    events(tmp, evs, gz)


def test_outline_cost_from_the_events_and_the_watches_records(tmp_path: Path) -> None:
    one_round(tmp_path)
    log = [
        {"reason": "plan", "at_step": 1},
        {"reason": "churn", "at_step": 1},
        {"reason": "green_not_taken", "at_step": 4},
        {"reason": "green_not_taken", "at_step": 5},
    ]
    (tmp_path / "outline_watch.json").write_text(json.dumps({"log": log}))
    (tmp_path / "outline_green.json").write_text(json.dumps({"fired": True, "holes": 3, "check_step": 4}))
    (tmp_path / "run.round1.json").write_text(json.dumps({"cap": "outline_green"}))
    oc = LR.outline_cost(tmp_path, no_edit)
    assert oc == {
        "round1_steps": 5,
        "round1_min": 6.0,
        "sol_write_step": 2,
        "sol_by_12": True,
        "long_turns": 2,
        "long_min_before_write": 2.0,
        "first_green_step": 3,
        "first_outline_green_step": 4,
        "after_green_min": 1.5,  # step 4 wrote NOTES.md
        "nudges": 2,
        "churn_nudges": 1,
        "nudge_to_write_steps": 1,
        "green_stop": True,
        "green_holes": 3,
        "green_check_step": 4,
        "green_skipped": 2,
    }


def test_outline_cost_of_a_round_that_never_wrote(tmp_path: Path) -> None:
    steps(tmp_path, [{"message_id": "m1", "model_s": 60, "completion_tokens": 9000}])
    events(tmp_path, [tool("m1", "read", {"filePath": SOL})], gz=True)
    (tmp_path / "plan_watch.json").write_text(json.dumps({"plan_fired": True, "plan_at": 8}))
    (tmp_path / "outline_green.json").write_text(json.dumps({"fired": True}))
    (tmp_path / "run.json").write_text(json.dumps({"cap": "steps"}))
    oc = LR.outline_cost(tmp_path, no_edit)
    assert oc is not None
    assert oc["sol_write_step"] is None and not oc["sol_by_12"] and oc["long_min_before_write"] == 1.0
    assert oc["first_green_step"] is None and oc["after_green_min"] is None and oc["nudges"] == 1
    assert oc["nudge_to_write_steps"] is None and not oc["green_stop"]  # the run's cap was not the green finish


def test_outline_cost_reads_an_older_plan_watch(tmp_path: Path) -> None:
    steps(tmp_path, [{"round": 1, "message_id": "m1"} for _ in range(13)] + [{"round": 1, "message_id": "w"}])
    events(tmp_path, [tool("w", "bash", {"command": "sed -i s/a/b/ " + SOL})])
    (tmp_path / "plan_watch.json").write_text(json.dumps({"first_edit_fired": True}))
    (tmp_path / "run.json").write_text(json.dumps({"first_edit_nudge": {"at_step": 8}}))
    oc = LR.outline_cost(tmp_path, no_edit)
    assert oc is not None and oc["sol_write_step"] == 14 and not oc["sol_by_12"]
    assert oc["nudges"] == 1 and oc["nudge_to_write_steps"] == 6 and not oc["green_stop"]
    (tmp_path / "plan_watch.json").write_text(json.dumps({}))
    oc = LR.outline_cost(tmp_path, no_edit)
    assert oc is not None and oc["nudges"] == 0 and oc["nudge_to_write_steps"] is None


def test_outline_cost_without_steps_or_events(tmp_path: Path) -> None:
    assert LR.outline_cost(tmp_path, no_edit) is None
    steps(tmp_path, [{"round": 2}])
    assert LR.outline_cost(tmp_path, no_edit) is None
    steps(tmp_path, [{"round": 1}])
    oc = LR.outline_cost(tmp_path, no_edit)
    assert oc is not None and oc["round1_steps"] == 1 and oc["sol_write_step"] is None
    (tmp_path / "events.jsonl").mkdir()  # unreadable
    assert LR.outline_cost(tmp_path, no_edit) == oc


def test_shell_writes() -> None:
    assert LR.shell_writes(f"cat > {SOL} <<EOF", "Solutions/Sol_", no_edit)
    assert LR.shell_writes(f"cp /tmp/a ./{SOL}", "Solutions/Sol_", no_edit)
    assert LR.shell_writes("tee -a NOTES.md", "NOTES.md", no_edit)
    assert not LR.shell_writes(f"cat {SOL}", "Solutions/Sol_", no_edit)
    assert not LR.shell_writes("echo hi > x", "NOTES.md", edits)  # the name is not in it
    assert LR.shell_writes(f"python fix.py {SOL}", "Solutions/Sol_", edits)
    assert not LR.shell_writes(f"python fix.py {SOL} && lake build", "Solutions/Sol_", edits)  # runs Lean
    assert not LR.shell_writes("", "NOTES.md", edits)
