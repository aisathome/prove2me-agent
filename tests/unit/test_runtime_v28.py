# SPDX-License-Identifier: Apache-2.0
"""v28: v27 with its caps counted in completion tokens (`budget_unit`, `runtime/meter.py`). The token watch that ends
a round, the time backstop, a step without usage, the leaf's spend read from the ledger's tokens and from the live
siblings' tokens, the rule thresholds read in budget-minutes, the records v28 adds, and v22 to v27 as they were."""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path
from typing import Any, cast

import pytest
from test_runtime_v24_rules import LEAF, TRIAL, hole_id, manifest, row, spec_
from test_runtime_v24_rules import led as led  # the fixture
from test_runtime_watches import CLAIM, NEG, SLUG, Events, Host, Loop, RoundHost

from prove2me_agent.runtime import budget_table as BT
from prove2me_agent.runtime import meter, rounds, scaffold, session
from prove2me_agent.runtime.holes import after as PA
from prove2me_agent.runtime.holes import budget as B
from prove2me_agent.runtime.holes import decide as D
from prove2me_agent.runtime.holes import record as RC
from prove2me_agent.runtime.holes.ledger import Ledger

Json = dict[str, Any]
OLDER = scaffold.SCAFFOLDS[: scaffold.SCAFFOLDS.index("v28")]


@pytest.fixture
def raw(tmp_path: Path) -> Path:
    d = tmp_path / "raw"
    d.mkdir()
    return d


@pytest.fixture
def ev(raw: Path) -> Events:
    return Events(raw / "events.jsonl")


def sc28() -> scaffold.Scaffold:
    return scaffold.load("v28")


def partial(raw: Path, start: int = 0, **kw: Any) -> None:
    """The harness's run record while a round runs."""
    (raw / "run.json").write_text(json.dumps({"partial": True, "events_start": start, "wall_cap_min": 220, **kw}))


def size(ev: Events) -> int:
    return ev.path.stat().st_size


# ----------------------------------------------------------------------------- the declaration


def test_v28_is_v27_with_its_budget_unit() -> None:
    d27, d28 = scaffold.declaration("v27"), scaffold.declaration("v28")
    assert {k for k in d28 if d28[k] != d27[k]} == {"scaffold", "messages", "texts", "active_ceiling", "budget_unit"}
    assert sc28().budget_unit == scaffold.BudgetUnit(
        count="completion_tokens", tokens_per_min=3000, time_backstop=2, compactions=False, retry_own_min=False
    )
    assert d28["active_ceiling"] == {**d27["active_ceiling"], "backstop": 4}  # 4 x the backstop: 8 x the budget
    for name in OLDER:
        assert scaffold.load(name).budget_unit is None
    on = copy.deepcopy(d28)
    on["step_continuation"] = scaffold.declaration("v24")["step_continuation"]
    with pytest.raises(scaffold.ScaffoldError, match="box"):
        scaffold.from_dict(on)


def test_the_conversions_at_the_anchor() -> None:
    v27, v28 = scaffold.load("v27"), sc28()
    assert (meter.wall_min(v28, 110), meter.token_cap(v28, 110)) == (220, 330_000)
    assert (meter.wall_min(v27, 110), meter.token_cap(v27, 110)) == (110, None)
    assert meter.token_cap(v28, 20) == 60_000 and meter.leaf_ceiling_h(v28, 2.5) == 5.0
    assert meter.leaf_ceiling_h(v27, 2.5) is None
    # the awake backstop: 4 x the time backstop is v27's 8 x the cap
    assert session.awake_ceiling(v28, meter.wall_min(v28, 110)) * 220 == session.awake_ceiling(v27, 110) * 110
    assert meter.cap_label(v28, "time") == "time_backstop" and meter.cap_label(v27, "time") == "time"
    assert meter.cap_label(v28, "false_exit") == "false_exit"
    rec = {"model_min": 40.0, "metered_tokens": 30_000}
    assert meter.spent_min(v28, rec) == 10.0 and meter.spent_min(v27, rec) == 40.0
    assert meter.spent_min(v28, {"model_min": 40.0}) == 40.0  # no count: the minutes at the anchor


# ----------------------------------------------------------------------------- the meter


def test_the_meter_counts_completion_tokens_and_times_a_step_without_usage(ev: Events) -> None:
    ev.start()
    ev.finish(prompt=5000, out=300, reasoning=700)  # 1,000 completion tokens; the prompt does not count
    ev.start()
    ev.add({"type": "step_finish", "timestamp": ev.ts + 4000, "part": {}})  # 4 s without usage: 4 x 50
    ev.add({"type": "step_finish", "timestamp": ev.ts + 5000, "part": {}})  # no step_start before it: 0
    c = meter.meter(ev.path.read_bytes(), meter.per_s(cast(scaffold.BudgetUnit, sc28().budget_unit)))
    assert c == meter.Count(tokens=1200, steps=3, no_usage=2, estimated=200)
    assert meter.tokens_from(ev.path, 0, 50.0) == 1200 and meter.tokens_from(ev.path.parent / "none", 0, 50.0) == 0


def test_a_round_records_its_own_tokens_and_cap(raw: Path, ev: Events) -> None:
    ev.step(2, out=100)
    first = size(ev)
    ev.step(1, out=7)
    rm: Json = {"events_start": 0, "wall_cap_min": 40}
    want = {"metered_tokens": 207, "estimated_tokens": 0, "token_cap": 60_000, "backstop_min": 40}
    assert meter.round_fields(sc28(), raw, rm) == want
    # a retried round counts from its retry: the consumed attempt's tokens are not counted twice
    again = {**rm, "retry_from": {"segment": 1, "events_offset": first, "steps": 2}}
    assert meter.round_fields(sc28(), raw, again)["metered_tokens"] == 7
    assert meter.round_fields(scaffold.load("v27"), raw, rm) == {}
    assert meter.round_fields(sc28(), raw / "gone", rm)["metered_tokens"] is None


# ----------------------------------------------------------------------------- the token watch


def test_the_token_watch_ends_the_round_at_the_step_that_reaches_its_cap(raw: Path, ev: Events) -> None:
    partial(raw)
    w = meter.TokenWatch(raw, ev.path, 250, 50.0, retry=False, now=0.0)
    ev.step(2, out=100)
    assert not w.poll() and not w.near
    ev.step(1, out=100)  # 300 >= 250 at this step's end
    assert w.poll() and not w.near
    assert w.fired is not None and (w.fired["tokens"], w.fired["step"], w.fired["over_steps"]) == (300, 3, 0)
    assert not w.poll()  # once
    st = json.loads((raw / meter.TOKEN_STATE).read_text())
    assert (st["tokens"], st["cap"], st["fired"]["over_steps"]) == (300, 250, 0)


def test_a_step_started_after_the_cap_ends_first_at_most_one_step_over(raw: Path, ev: Events) -> None:
    partial(raw)
    w = meter.TokenWatch(raw, ev.path, 250, 50.0, retry=False, now=0.0)
    ev.step(3, out=100)
    ev.start()  # the next step began before the poll saw the cap
    assert not w.poll() and w.near
    ev.finish(out=100)
    assert w.poll() and w.fired is not None and (w.fired["tokens"], w.fired["over_steps"]) == (400, 1)


def test_the_watch_waits_for_an_open_step_and_polls_often_near_the_cap(raw: Path, ev: Events) -> None:
    partial(raw)
    w = meter.TokenWatch(raw, ev.path, 1000, 50.0, retry=False, now=0.0)
    ev.step(8, out=100)
    assert not w.poll() and not w.near
    ev.step(1, out=100)  # 900: 90 % of the cap
    assert not w.poll() and w.near
    ev.step(2, out=100)  # the cap at step 10, and step 11 ended before the poll
    ev.start()  # step 12 is open: not cut
    assert not w.poll()
    ev.finish(out=100)
    assert w.poll() and w.fired is not None and w.fired["over_steps"] == 2


def test_a_resumed_round_keeps_its_tokens_and_a_new_round_starts_from_its_own(raw: Path, ev: Events) -> None:
    partial(raw)
    ev.step(2, out=100)
    w = meter.TokenWatch(raw, ev.path, 250, 50.0, retry=False, now=0.0)
    assert not w.poll() and w.tokens == 200  # a later call of the session reads the round from its start
    start = size(ev)
    partial(raw, start)  # the fix round: its own start
    ev.step(1, out=100)
    assert not w.poll() and w.tokens == 100
    ev.path.write_bytes(b"")  # a fresh start empties the events
    partial(raw, 0)
    ev.step(3, out=100)
    assert w.poll() and w.tokens == 300


def test_a_retry_counts_from_its_own_start_once_the_harness_records_it(raw: Path, ev: Events) -> None:
    ev.step(3, out=100)
    off = size(ev)
    partial(raw, 0)
    w = meter.TokenWatch(raw, ev.path, 150, 50.0, retry=True, now=0.0)
    assert not w.poll() and w.tokens == 0  # no retry_from yet: nothing counted
    partial(raw, 0, retry_from={"segment": 1, "events_offset": off, "steps": 3})
    ev.step(1, out=100)
    assert not w.poll() and w.tokens == 100
    ev.step(1, out=100)
    assert w.poll()
    (raw / "run.json").write_text("{}")  # not running: a retry call counts nothing, a first call from 0
    assert meter.round_start(raw, True) is None and meter.round_start(raw, False) == 0
    # a resume before its first checkpoint: the round's finished record says where it began
    (raw / "run.json").write_text(json.dumps({"events_start": off, "wall_cap_min": 40}))
    assert meter.round_start(raw, False) == off


def test_a_resumed_round_keeps_its_recorded_token_cap(raw: Path) -> None:
    """The harness takes a resumed round's caps from its record: a resumed fix round keeps 20 budget-minutes."""
    assert meter.recorded_minutes(sc28(), raw, 110) == 110  # no record
    (raw / "run.json").write_text(json.dumps({"partial": True, "wall_cap_min": 40, "events_start": 9}))
    assert meter.recorded_minutes(sc28(), raw, 110) == 20
    assert meter.recorded_minutes(scaffold.load("v27"), raw, 110) == 110


def test_a_step_without_usage_counts_its_seconds(raw: Path, ev: Events) -> None:
    partial(raw)
    w = meter.TokenWatch(raw, ev.path, 1000, 50.0, retry=False, now=0.0)
    ev.start()
    assert not w.poll()  # the step's start, read before its end
    ev.add({"type": "step_finish", "timestamp": ev.ts + 30_000, "part": {"tokens": {}}})  # 30 s: 1,500
    assert w.poll() and w.no_usage == 1 and w.estimated == 1500


def v28_session(raw: Path, host: Host, cap: int | None = 250, claim: bool = True) -> session.TaskSession:
    p = session.plan(sc28(), role="hole", slug=SLUG, claim_exit=claim, seed_text=None, thinking_budget=None)
    return session.TaskSession(p, raw, host, log=lambda m: None, token_cap=cap)


def test_the_token_cap_ends_the_session(raw: Path, ev: Events) -> None:
    partial(raw)
    ts = v28_session(raw, Host())
    assert ts.token_watch is not None

    def run(cmd: list[str], raw_: Path, left: float, /, **kw: Any) -> Json:
        gate = kw["nudge"]
        ev.step(2, out=100)
        assert not gate.poll()
        ev.step(1, out=100)
        assert gate.poll()
        return {"first_edit_nudge": True, "exit": 137}

    seg = ts.segment(run)([], raw, 1.0, nudge=None, loop=Loop("taken"))
    assert seg["cap"] == "tokens" and seg["timed_out"] is True and "first_edit_nudge" not in seg
    assert seg["token_cap"]["tokens"] == 300
    assert v28_session(raw, Host(), cap=None).token_watch is None
    p27 = session.plan(
        scaffold.load("v27"), role="hole", slug=SLUG, claim_exit=True, seed_text=None, thinking_budget=None
    )
    with pytest.raises(session.SessionError, match="tokens"):
        session.TaskSession(p27, raw, Host(), log=lambda m: None, token_cap=100)


def test_the_claimed_false_exit_counts_tokens_after_the_claim(raw: Path, ev: Events) -> None:
    host = Host()
    ts = v28_session(raw, host, cap=None)
    fw = ts.false_watch
    assert fw is not None and ts.plan.false_exit is not None
    assert ts.plan.false_exit.tokens == 60_000  # false_exit.minutes 20 at the anchor
    fw.max_steps, fw.max_tokens = 99, 150
    ev.step(1, out=500)  # before the claim: not counted
    host.files[("home", "NOTES.md")] = CLAIM
    host.files[("tree", NEG)] = "x"
    assert not fw.poll()
    ev.step(1, out=100)
    assert not fw.poll()
    ev.step(1, out=100)
    assert fw.poll()
    state = json.loads((raw / "false_exit.json").read_text())
    assert state["limits"]["tokens"] == 150 and state["fired"]["tokens_after_claim"] == 200


# ----------------------------------------------------------------------------- a round's record


def test_a_v28_round_records_its_tokens_and_the_backstop(raw: Path, ev: Events) -> None:
    ev.step(3, out=1000)
    (raw / "solution.lean").write_text("a := sorry\n")
    (raw / "check.json").write_text("{}")
    rm: Json = {"events_start": 0, "step_cap": 100, "wall_cap_min": 220, "model_s": 600.0, "active_s": 900.0}
    res: Json = {"outcome": "compile_error", "detail": "x"}
    v = rounds.verdict(raw, {**rm, "cap": "time", "timed_out": True}, res, 1, sc28(), RoundHost())
    assert (v.data["metered_tokens"], v.data["token_cap"], v.data["cap"]) == (3000, 330_000, "time_backstop")
    v = rounds.verdict(raw, {**rm, "cap": "tokens", "timed_out": True}, res, 1, sc28(), RoundHost())
    assert v.data["cap"] == "tokens"
    old = rounds.verdict(raw, {**rm, "cap": "time"}, res, 1, scaffold.load("v27"), RoundHost())
    assert old.data["cap"] == "time" and "metered_tokens" not in old.data


def test_a_short_round_is_judged_by_its_tokens(raw: Path, ev: Events) -> None:
    ev.step(1, out=10)
    (raw / "solution.lean").write_text("a := sorry\n")
    (raw / "check.json").write_text("{}")
    # 10 model minutes of 220 would be short in time; in tokens, 10 of 330,000 is short too; 200,000 is not
    rm: Json = {"events_start": 0, "step_cap": 100, "wall_cap_min": 220, "model_s": 600.0, "_gw": 3, "exit": 1}
    res: Json = {"outcome": "compile_error", "detail": "x"}
    short = rounds.verdict(raw, rm, res, 1, sc28(), RoundHost())
    assert short.unscored == "infra"
    ev.step(1, out=200_000)
    full = rounds.verdict(raw, {**rm, "model_s": 60.0}, res, 1, sc28(), RoundHost())
    assert full.unscored is None


# ----------------------------------------------------------------------------- the leaf's spend


def spec28(**kw: Any) -> Any:
    return spec_(sc="v28", **kw)


def attempt(led: Ledger, i: int, model_min: float, tokens: int | None, outcome: str = "compile_error") -> None:
    key, task = row(i)["key"], hole_id(i)
    rec: Json = {"task": task, "trial": TRIAL, "leaf": "N01", "gen": 1, "attempt": 1, "model_min": model_min}
    rec.update(outcome=outcome, at="2000-01-01T00:30:00Z")
    if tokens is not None:
        rec["metered_tokens"] = tokens
    led.add_attempt(key, task, rec)


def test_the_leaf_spends_its_tokens_and_the_older_scaffolds_their_minutes(led: Ledger) -> None:
    manifest(led)
    attempt(led, 0, 50.0, 30_000)  # 50 model minutes, 10 budget-minutes
    attempt(led, 1, 20.0, None)  # no count: 20 at the anchor
    ev28 = [e for e in B.leaf_events(spec28(), led, LEAF) if e["kind"] != "outline"]
    assert sorted((e["min"], e["model_min"]) for e in ev28) == [(10.0, 50.0), (20.0, 20.0)]
    ev27 = [e for e in B.leaf_events(spec_(sc="v27"), led, LEAF) if e["kind"] != "outline"]
    assert sorted(e["min"] for e in ev27) == [20.0, 50.0] and all("model_min" not in e for e in ev27)


def test_the_leaf_ceiling_ends_a_leaf_whose_tokens_are_under_its_cap(led: Ledger) -> None:
    m = manifest(led)
    attempt(led, 0, 150.0, 30_000)  # 10 budget-minutes, 150 model minutes
    cap = {"gpu_h": 1.5}
    assert B.case_cap_hit(spec28(case_cap=cap), led, LEAF, m, {"next": "retry"}) is None  # 3 GPU-h ceiling
    attempt(led, 1, 31.0, 3000)  # the model's own time passes 2 x 1.5 GPU-h (181 minutes)
    hit = B.case_cap_hit(spec28(case_cap=cap), led, LEAF, m, {"next": "retry"})
    assert hit is not None and hit["rule"] == "time_backstop" and hit["ceiling_h"] == 3.0
    assert B.case_cap_hit(spec_(sc="v27", case_cap={"gpu_h": 9.0}), led, LEAF, m, {"next": "retry"}) is None


class Live:
    """The gateway's leased list: one sibling with its live counts."""

    def __init__(self, live: Json):
        self.rows: list[Json] = [{"id": hole_id(1), "state": "leased", "role": "hole", "spec": {}, "live": live}]

    def list(self, state: str = "", kind: str = "", exported: str = "") -> tuple[int, Any]:
        return 200, {"tasks": [r for r in self.rows if r["state"] == state]}

    def get(self, task: str) -> tuple[int, Any]:
        return 404, None


def test_live_siblings_count_their_tokens(led: Ledger) -> None:
    manifest(led)
    q = Live({"model_ms": 30 * 60000, "completion_tokens": 15_000})
    sp = spec28(case_cap={"gpu_h": 2.0})
    fl = B.inflight_minutes(cast(Any, q), sp, lambda s: None)
    by_task = {hole_id(1): {"min": 5.0, "model_min": 30.0}}
    assert fl == {"min": 5.0, "tasks": [hole_id(1)], "model_min": 30.0, "by_task": by_task}
    assert B.inflight_minutes(cast(Any, q), spec_(sc="v27", case_cap={"gpu_h": 2.0}), lambda s: None) == {
        "min": 30.0,
        "tasks": [hole_id(1)],
    }
    (r,) = cast(list[Json], B.live_siblings(cast(Any, q), sp, lambda s: None))
    assert (r["live_min"], r["live_tokens"], r["live_model_min"]) == (5.0, 15_000, 30.0)
    none = Live({"model_ms": 12 * 60000})  # no count yet: its minutes at the anchor
    (r,) = cast(list[Json], B.live_siblings(cast(Any, none), sp, lambda s: None))
    assert (r["live_min"], r["live_tokens"]) == (12.0, 0)
    ev = [e for e in B.leaf_events(cast(Any, {**sp, "inflight": fl}), led, LEAF) if e["kind"] == "inflight"]
    assert [(e["min"], e["model_min"]) for e in ev] == [(5.0, 30.0)]


def test_a_cancelled_sibling_and_the_precheck_record_their_tokens(led: Ledger) -> None:
    manifest(led)
    sp = spec28(case_cap={"gpu_h": 2.0}, reserve={"live": [], "reserved_min": 0.0})
    live = [
        {"id": "a", "live_min": 5.0, "live_tokens": 15_000, "live_model_min": 30.0},
        {"id": "b", "live_min": 12.0, "live_tokens": 0, "live_model_min": 12.0},
    ]
    assert B.record_cancelled(sp, led, {"live": live, "reserved_min": 0.0}, ["a", "b"]) == ["a", "b"]
    runs = {r["task"]: r for r in led.outline_runs(TRIAL, LEAF)}
    assert (runs["a"]["metered_tokens"], runs["a"]["model_min"]) == (15_000, 30.0)
    assert "metered_tokens" not in runs["b"] and runs["b"]["model_min"] == 12.0
    assert B.record_precheck(sp, led, {"model_s": 48.0, "usage": {"completion_tokens": 3110}})
    assert B.record_precheck(cast(Any, {**sp, "task": "x2"}), led, {"model_s": 30.0})
    pre = {r["task"]: r for r in led.outline_runs(TRIAL, LEAF) if r["outcome"] == "precheck"}
    assert sorted((r["model_min"], r["metered_tokens"]) for r in pre.values()) == [(0.5, 1500), (0.8, 3110)]
    old = spec_(sc="v27", case_cap={"gpu_h": 2.0}, task="y")
    assert B.record_precheck(cast(Any, old), led, {"model_s": 48.0, "usage": {"completion_tokens": 3110}})
    (o,) = [r for r in led.outline_runs(TRIAL, LEAF) if r["task"] == "y-precheck"]
    assert "metered_tokens" not in o


def test_the_free_budget_stops_at_the_leaf_time_backstop(led: Ledger) -> None:
    """A slow leaf (the model's time past 2 x its budget-minutes) is funded no more than its time ceiling leaves; a
    leaf at the anchor's speed is funded by its tokens alone."""
    manifest(led)
    rv: Json = {"live": [], "reserved_min": 0.0}
    attempt(led, 0, 30.0, 90_000)  # 30 budget-minutes in 30 model minutes
    sp = spec28(case_cap={"gpu_h": 2.0}, reserve=rv)
    assert B.free_min(sp, led, LEAF) == 90.0  # 120 - 30
    attempt(led, 1, 170.0, 30_000)  # 10 budget-minutes in 170 model minutes
    assert B.free_min(sp, led, LEAF) == 20.0  # tokens leave 80; time leaves (240 - 200) / 2
    assert B.free_min(spec_(sc="v27", case_cap={"gpu_h": 2.0}, reserve=rv), led, LEAF) == -80.0


def test_a_sibling_whose_end_is_in_the_ledger_is_not_in_flight(led: Ledger) -> None:
    manifest(led)
    fl: Json = {
        "min": 9.0,
        "tasks": [hole_id(1), hole_id(2)],
        "model_min": 9.0,
        "by_task": {hole_id(1): {"min": 4.0, "model_min": 4.0}, hole_id(2): {"min": 5.0, "model_min": 5.0}},
    }
    attempt(led, 1, 4.0, 12_000)  # hole 1 wrote its end while the gateway still lists it
    ev = [e for e in B.leaf_events(spec28(inflight=fl), led, LEAF) if e["kind"] == "inflight"]
    assert [(e["min"], e["tasks"]) for e in ev] == [(5.0, [hole_id(2)])]


def test_a_leaf_end_records_its_cancelled_siblings(led: Ledger) -> None:
    manifest(led)
    live = [{"id": "c1", "live_min": 5.0, "live_tokens": 15_000, "live_model_min": 9.0}]
    w: Any = type("W", (), {"led": led, "log": staticmethod(print)})()
    sp = spec28(case_cap={"gpu_h": 2.0}, reserve={"live": live, "reserved_min": 60.0})
    assert PA.fund(w, sp, "ok", [], ["c1"]) == ([], None)
    assert [r["metered_tokens"] for r in led.outline_runs(TRIAL, LEAF)] == [15_000]
    led27 = spec_(sc="v27", case_cap={"gpu_h": 2.0}, reserve={"live": live, "reserved_min": 60.0}, task="other")
    PA.fund(w, led27, "ok", [], ["c1"])
    assert len(led.outline_runs(TRIAL, LEAF)) == 1  # v27 records none, as before


def test_the_ledger_sums_the_rounds_tokens() -> None:
    rs: list[Json] = [{"model_min": 3.0, "metered_tokens": 100}, {"model_min": 2.0, "metered_tokens": 50}]
    assert RC.tokens(rs) == {"metered_tokens": 150}
    assert RC.tokens([*rs, {"model_min": 1.0}]) == {}
    both = [{**r, "completion_tokens": 9} for r in rs]
    assert RC.tokens(both) == {"completion_tokens": 18, "metered_tokens": 150}


def test_a_proving_in_place_task_records_its_rounds_under_v28(led: Ledger, raw: Path) -> None:
    rows = [row(0), {"index": 1, "kind": "inplace", "status": "open", "key": "f" * 16}]
    m = manifest(led)
    m["holes"] = rows
    led.put_manifest(TRIAL, LEAF, 1, m)
    rs: list[Json] = [{"round": 1, "outcome": "proved", "model_min": 12.0, "metered_tokens": 9000}]
    for name, want in (("v28", {"model_min": 12.0, "metered_tokens": 9000}), ("v27", {})):
        sp = spec_(sc=name, task=f"{TRIAL}-{LEAF}-s1-rest", v5={"role": "rest", "key": "f" * 16})
        rec = RC.record_rest(led, cast(Any, sp), "proved", None, rounds=rs if scaffold.load(name).budget_unit else None)
        assert {k: rec[k] for k in want} == want and (bool(want) or "model_min" not in rec)


# ----------------------------------------------------------------------------- the rules' thresholds


def test_the_rule_thresholds_read_budget_minutes(led: Ledger) -> None:
    """Every threshold a rule reads in minutes is read in budget-minutes under v28: the first step's awake ceiling
    cut, the depth gate, the extension's riskiest step, a step's proof minutes."""
    manifest(led)
    attempt(led, 1, 40.0, 3000, outcome="proved")  # 40 model minutes, 1 budget-minute
    key = row(1)["key"]
    assert B.proof_min(spec28(), led, key) == 1.0 and B.proof_min(spec_(sc="v27"), led, key) == 40.0
    # the extension's riskiest step reads `proof_min` (v28 keeps v27's riskiest_min, 0: any proof)
    x = sc28().extension
    assert x is not None and x == scaffold.load("v27").extension
    # the first step's ceiling cut: under `ceiling_min` budget-minutes
    a: Json = {"model_min": 40.0, "metered_tokens": 3000, "rounds": [{"model_min": 40.0, "cap": "awake ceiling"}]}
    fs = sc28().first_step_stop
    assert fs is not None and meter.spent_min(sc28(), a) < fs.ceiling_min < meter.spent_min(scaffold.load("v27"), a)
    dg = sc28().depth_gate
    assert dg is not None and meter.spent_min(sc28(), {"model_min": 40.0, "metered_tokens": 3000}) < dg.minutes


def test_the_first_step_rule_reads_the_ceiling_cut_in_budget_minutes(led: Ledger) -> None:
    """A first try the awake ceiling cut after 40 model minutes but 3,000 tokens (1 budget-minute) gets its second
    try under v28 (under `ceiling_min`); under v27 its 40 minutes are past it and the leaf stops."""
    m = manifest(led)
    a: Json = {"task": hole_id(1), "model_min": 40.0, "metered_tokens": 3000, "outcome": "compile_error"}
    f: Json = {"attempt": a, "kind": "hole", "index": 1, "gen": 1}
    st: list[Json] = [{"status": "open"}] * 3
    for name, want in (("v28", ("retry", "ceiling")), ("v27", ("stop", "first_step_failed"))):
        sp = spec_(sc=name, task=hole_id(1), v5={"role": "hole", "index": 1, "task": "other"})
        PA.ceiling_lines(led, sp, [{"round": 1, "cap": "awake ceiling", "model_min": 40.0, "awake_min": 900.0}])
        what, why, inputs = D.first_step_eval(sp, m, st, led, f, None)
        assert (what, why) == want and inputs["model_min"] == 40.0
        assert inputs.get("budget_min") == (1.0 if name == "v28" else None)


# ----------------------------------------------------------------------------- the budget table and v22 to v27


def test_the_budget_table_states_its_unit() -> None:
    caps: Json = {"steps": 110, "minutes": 110, "fix_rounds": 1, "fix_steps": 20, "fix_minutes": 20}
    rg = BT.Regime(caps=caps, case_cap_gpu_h=2.5)
    line = BT.unit_line(sc28(), rg)
    assert line is not None and "3,000 completion tokens" in line and "450,000 tokens" in line and "5 GPU-h" in line
    assert BT.unit_line(scaffold.load("v27"), rg) is None
    assert BT.spent(sc28(), 2.0) == {"model_min": 2.0, "metered_tokens": 6000}
    assert BT.spent(scaffold.load("v27"), 2.0) == {"model_min": 2.0}


@pytest.mark.parametrize("name", OLDER)
def test_older_scaffolds_convert_nothing(name: scaffold.ScaffoldName) -> None:
    sc = scaffold.load(name)
    assert meter.wall_min(sc, 110) == 110 and meter.token_cap(sc, 110) is None
    assert meter.spent_min(sc, {"model_min": 7.0, "metered_tokens": 3}) == 7.0
    assert meter.cap_label(sc, "time") == "time" and meter.leaf_ceiling_h(sc, 2.0) is None
    assert PA is not None and math.isfinite(sc.active_ceiling.backstop)


def test_the_depth_gate_reads_budget_minutes(tmp_path: Path) -> None:
    """A first outline of 30 model minutes but 27,000 tokens (9 budget-minutes) is fast for the depth gate under
    v28 (13 minutes); under v27 it is not."""
    from test_runtime_v23 import Queue as Q23
    from test_runtime_v23 import manifest as m23
    from test_runtime_v23 import outline_raw, rules, world
    from test_runtime_v23 import spec_ as s23

    from prove2me_agent.runtime.holes.ledger import DirStore

    for name, want in (("v28", [{"model_min": 30.0, "budget_min": 9.0, "lemmas": 1, "steps": 1}]), ("v27", [])):
        led = Ledger(DirStore(tmp_path / name / "bucket"), "env")
        raw = outline_raw(tmp_path / name, m23(led, commit=False, n=1))
        st: Json = {"final": {"outcome": "outline"}, "rounds": [{"model_min": 30.0, "metered_tokens": 27_000}]}
        PA.after_run(s23(sc=name), {"slug": "ex"}, raw, st, world(led, Q23()))
        assert [r["inputs"] for r in rules(led, "depth_gate")] == want
