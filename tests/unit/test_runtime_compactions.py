# SPDX-License-Identifier: Apache-2.0
"""v29: v28 with opencode's compaction requests counted in the caps (`budget_unit.compactions`,
`runtime/compactions.py`) and a retried round's model minutes counted once (`budget_unit.retry_own_min`). The
compactions in the session export and in opencode's database, a round's record, the live token watch, the retried
round's minutes, and v28 as it was."""

from __future__ import annotations

import copy
import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from aisathome_harness import loop
from test_runtime_watches import SLUG, Host, Loop, RoundHost

from prove2me_agent.runtime import compactions as C
from prove2me_agent.runtime import meter, rounds, scaffold, session

V29 = scaffold.name("v29")

Json = dict[str, Any]
SID = "ses_test"
T0 = 1_700_000_000_000
# a recorded hole task's round (a v28 bench): its steps' output tokens and its four compactions' summary requests; the
# gateway billed 245,168 completion tokens, the steps' events report 209,033
STEP_OUT = 209_033
COMPACTED = (1_385, 10_760, 11_322, 12_668)
# the DDL opencode 2.4.2 creates for its messages (as the harness's tests pin it)
DDL = """CREATE TABLE `session_message` (`id` text PRIMARY KEY, `session_id` text NOT NULL, `type` text NOT NULL,
         `seq` integer NOT NULL, `time_created` integer NOT NULL, `time_updated` integer NOT NULL,
         `data` text NOT NULL)"""


@pytest.fixture
def raw(tmp_path: Path) -> Path:
    d = tmp_path / "raw"
    d.mkdir()
    return d


class Ev:
    """A session's events as opencode 2.4's `run --format json` writes them (every event names its session)."""

    def __init__(self, path: Path):
        self.path, self.ts = path, T0
        path.write_bytes(b"")

    def add(self, e: Json) -> None:
        with open(self.path, "a") as fh:
            fh.write(json.dumps({**e, "sessionID": SID}, separators=(",", ":")) + "\n")

    def step(self, out: int, prompt: int = 1000) -> int:
        """One step; its step_finish's time."""
        self.ts += 1000
        self.add({"type": "step_start", "timestamp": self.ts})
        self.ts += 1000
        tk = {"input": prompt, "output": out, "reasoning": 0, "cache": {"read": 0, "write": 0}}
        self.add({"type": "step_finish", "timestamp": self.ts, "part": {"tokens": tk}})
        return self.ts

    @property
    def size(self) -> int:
        return self.path.stat().st_size


@pytest.fixture
def ev(raw: Path) -> Ev:
    return Ev(raw / "events.jsonl")


def comp(created: int, out: int, status: str = "completed") -> Json:
    """A compaction message as the session export holds it."""
    tk = {"input": 4000, "output": out, "reasoning": 0, "cache": {"read": 5000, "write": 0}}
    return {"id": f"msg_c{created}", "type": "compaction", "time": {"created": created}, "status": status, "tokens": tk}


def export(raw: Path, *msgs: Json) -> None:
    assistant = {"id": "msg_a", "type": "assistant", "time": {"created": T0}, "tokens": {"output": 7}}
    (raw / "session.json").write_text(json.dumps({"info": {"id": SID}, "messages": [assistant, *msgs]}))


def db(home: Path, rows: list[tuple[str, str, int, Json]], wal: bool = False) -> sqlite3.Connection:
    """opencode's database in a sandbox HOME, with (session, type, created, data) rows; the connection stays open (as
    opencode keeps it while the session runs), its changes in the -wal file with `wal`."""
    p = home / C.DB
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(p)
    if wal:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute(DDL)
    for i, (sid, typ, created, data) in enumerate(rows):
        row = (f"m{i}", sid, typ, i, created, created, json.dumps(data))
        con.execute("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)", row)
    con.commit()
    return con


def reader(home: Path, work: Path) -> Callable[[str], list[C.Compaction] | None]:
    def read(rel: str) -> bytes:
        return (home / rel).read_bytes()

    def of(sid: str) -> list[C.Compaction] | None:
        return C.from_db(read, sid, work)

    return of


# ----------------------------------------------------------------------------- the declaration


def test_v29_is_v28_with_compactions_counted_and_a_retry_counted_once() -> None:
    d28, d29 = scaffold.declaration(scaffold.name("v28")), scaffold.declaration(V29)
    assert {k for k in d29 if d29[k] != d28[k]} == {"scaffold", "budget_unit"}
    on = {"compactions": True, "retry_own_min": True}
    assert d29["budget_unit"] == {**d28["budget_unit"], **on}
    assert scaffold.load("v28").budget_unit == scaffold.BudgetUnit(
        count="completion_tokens", tokens_per_min=3000, time_backstop=2, compactions=False, retry_own_min=False
    )
    assert scaffold.load("v29").claim_kind == scaffold.load("v28").claim_kind == "p2m-v17"
    for name in scaffold.SCAFFOLDS[: scaffold.SCAFFOLDS.index("v28")]:
        assert scaffold.load(name).budget_unit is None
    off = copy.deepcopy(d29)
    del off["budget_unit"]["compactions"]
    with pytest.raises(scaffold.ScaffoldError, match="budget_unit"):
        scaffold.from_dict(off)


# ----------------------------------------------------------------------------- where the compactions are read


def test_the_export_holds_each_compaction_with_its_tokens(raw: Path) -> None:
    export(raw, comp(T0 + 5, 1385), comp(T0 + 9, 0, "running"), {"info": comp(T0 + 12, 20)}, {"type": "compaction"})
    got = C.read_export(raw / "session.json")
    assert got == [
        C.Compaction(created_ms=T0 + 5, tokens=1385),
        C.Compaction(created_ms=T0 + 9, tokens=0),
        C.Compaction(created_ms=T0 + 12, tokens=20),
    ]
    assert C.read_export(raw / "nothing.json") is None
    (raw / "session.json").write_text("{not json")
    assert C.read_export(raw / "session.json") is None


def test_the_database_is_read_from_a_copy_for_its_session(tmp_path: Path) -> None:
    home = tmp_path / "home"
    db(
        home,
        [
            (SID, "assistant", T0 + 1, {"tokens": {"output": 99}}),
            (SID, "compaction", T0 + 2, {"status": "completed", "tokens": {"output": 1385, "reasoning": 15}}),
            ("ses_other", "compaction", T0 + 3, {"tokens": {"output": 5}}),
            (SID, "compaction", T0 + 4, {"time": {"created": T0 + 40}, "status": "running"}),
        ],
    ).close()
    work = tmp_path / "work"
    got = reader(home, work)(SID)
    assert got == [C.Compaction(created_ms=T0 + 2, tokens=1400), C.Compaction(created_ms=T0 + 40, tokens=0)]
    assert list(work.iterdir()) == []  # the copy is gone
    assert reader(tmp_path / "nohome", work)(SID) is None
    (home / C.DB).write_bytes(b"torn" * 100)
    assert reader(home, work)(SID) is None


def test_a_compaction_still_in_the_wal_is_read(tmp_path: Path) -> None:
    home = tmp_path / "home"
    con = db(home, [(SID, "compaction", T0 + 2, {"tokens": {"output": 50}})], wal=True)
    try:  # opencode holds the database open: the row is in the -wal file only
        assert (home / (C.DB + "-wal")).stat().st_size > 0
        assert reader(home, tmp_path / "work")(SID) == [C.Compaction(created_ms=T0 + 2, tokens=50)]
    finally:
        con.close()


# ----------------------------------------------------------------------------- a round's record


def rm_of(start: int = 0, **kw: Any) -> Json:
    return {"events_start": start, "step_cap": 100, "wall_cap_min": 220, "model_s": 600.0, "cap": "time", **kw}


def verdict(raw: Path, rm: Json, name: scaffold.ScaffoldName = V29, host: Any = None) -> Json:
    (raw / "solution.lean").write_text("a := sorry\n")
    (raw / "check.json").write_text("{}")
    res: Json = {"outcome": "compile_error", "detail": "x"}
    return rounds.verdict(raw, rm, res, 1, scaffold.load(name), host or RoundHost()).data


def test_a_round_counts_its_compactions_as_the_gateway_bills_them(raw: Path, ev: Ev) -> None:
    """The recorded round: its steps' 209,033 tokens and its four compactions' 36,135 are the 245,168 billed."""
    stamps = [ev.step(out) for out in (60_000, 50_000, 50_000, STEP_OUT - 160_000, 0)]
    export(raw, *(comp(t + 500, n) for t, n in zip(stamps, COMPACTED, strict=False)))
    d = verdict(raw, rm_of())
    assert (d["metered_tokens"], d["compaction_tokens"], d["compactions"]) == (245_168, 36_135, 4)
    d28 = verdict(raw, rm_of(), scaffold.name("v28"))
    assert d28["metered_tokens"] == STEP_OUT and "compaction_tokens" not in d28  # v28: the steps only


def test_a_compaction_belongs_to_the_round_after_it(raw: Path, ev: Ev) -> None:
    """Between two rounds (the next round's message grew the context): the later round's; after a round's last event:
    not that round's."""
    end1 = ev.step(100)
    export(raw, comp(end1 - 500, 10), comp(end1 + 500, 20))  # the second one after the round's last step
    r1 = verdict(raw, rm_of(0))
    assert (r1["metered_tokens"], r1["compactions"]) == (110, 1)
    start2 = ev.size
    ev.step(200)
    end2 = ev.step(300)
    export(raw, comp(end1 - 500, 10), comp(end1 + 500, 20), comp(end2 + 500, 40))
    r2 = verdict(raw, rm_of(start2))
    assert (r2["metered_tokens"], r2["compactions"]) == (520, 1)  # end2 + 500 came after the round: no round's yet
    (raw / "session.json").unlink()
    r2 = verdict(raw, rm_of(start2))
    assert (r2["metered_tokens"], r2["compaction_tokens"], r2["compactions"]) == (500, None, None)


# ----------------------------------------------------------------------------- the live token watch


def partial(raw: Path, start: int = 0) -> None:
    (raw / "run.json").write_text(json.dumps({"partial": True, "events_start": start, "wall_cap_min": 220}))


def test_the_watch_counts_a_compaction_once_the_context_falls(raw: Path, ev: Ev, tmp_path: Path) -> None:
    home = tmp_path / "home"
    rows: list[tuple[str, str, int, Json]] = []
    db(home, rows).close()
    partial(raw)
    calls: list[str] = []
    read = reader(home, tmp_path / "work")

    def counted(sid: str) -> list[C.Compaction] | None:
        calls.append(sid)
        return read(sid)

    w = meter.TokenWatch(raw, ev.path, 1000, 50.0, retry=False, now=0.0, reader=counted)
    t = ev.step(300, prompt=60_000)
    assert not w.poll() and calls == [SID]  # the first finished step reads the compactions: none
    ev.step(100, prompt=62_000)
    assert not w.poll() and calls == [SID]  # the context grew: no read
    con = sqlite3.connect(home / C.DB)
    con.execute(
        "INSERT INTO session_message VALUES ('c', ?, 'compaction', 9, ?, ?, ?)",
        (SID, t + 5, t + 5, json.dumps({"tokens": {"output": 700}})),
    )
    con.commit()
    con.close()
    ev.step(50, prompt=20_000)  # after the compaction: the context fell
    assert w.poll() and calls == [SID, SID]
    assert (w.tokens, w.compacted, w.total) == (450, 700, 1150)
    state = json.loads((raw / meter.TOKEN_STATE).read_text())
    assert (state["tokens"], state["step_tokens"], state["compaction_tokens"], state["compactions"]) == (
        1150,
        450,
        700,
        1,
    )
    assert state["fired"]["tokens"] == 1150


def test_a_failed_read_is_tried_again_and_v28_reads_nothing(raw: Path, ev: Ev) -> None:
    partial(raw)
    answers: list[list[C.Compaction] | None] = [None, [C.Compaction(created_ms=T0 + 1, tokens=900)]]
    w = meter.TokenWatch(raw, ev.path, 1000, 50.0, retry=False, now=0.0, reader=lambda sid: answers.pop(0))
    ev.step(200)
    assert not w.poll() and w.compaction_unread == 1
    ev.step(100)
    assert w.poll() and w.total == 1200
    w28 = meter.TokenWatch(raw, ev.path, 1000, 50.0, retry=False, now=0.0)
    assert not w28.poll() and w28.total == w28.tokens == 300
    assert "compaction_tokens" not in json.loads((raw / meter.TOKEN_STATE).read_text())


def test_a_compaction_before_the_round_is_not_the_rounds(raw: Path, ev: Ev) -> None:
    before = ev.step(100)
    start = ev.size
    partial(raw, start)
    old, own = C.Compaction(created_ms=before - 1, tokens=5000), C.Compaction(created_ms=before + 1, tokens=10)
    w = meter.TokenWatch(raw, ev.path, 1000, 50.0, retry=False, now=0.0, reader=lambda sid: [old, own])
    ev.step(20)
    assert not w.poll() and (w.after_ms, w.total) == (before, 30)


def test_a_v29_session_hands_its_token_watch_the_reader(raw: Path) -> None:
    p = session.plan(
        scaffold.load("v29"), role="hole", slug=SLUG, claim_exit=True, seed_text=None, thinking_budget=None
    )
    with pytest.raises(session.SessionError, match="compactions"):
        session.TaskSession(p, raw, Host(), log=lambda m: None, token_cap=100)
    ts = session.TaskSession(p, raw, Host(), log=lambda m: None, token_cap=100, compactions=lambda sid: [])
    assert ts.token_watch is not None and ts.token_watch.reader is not None
    p28 = session.plan(
        scaffold.load("v28"), role="hole", slug=SLUG, claim_exit=True, seed_text=None, thinking_budget=None
    )
    ts28 = session.TaskSession(p28, raw, Host(), log=lambda m: None, token_cap=100, compactions=lambda sid: [])
    assert ts28.token_watch is not None and ts28.token_watch.reader is None

    def run(cmd: list[str], raw_: Path, left: float, /, **kw: Any) -> Json:
        return {"exit": 0}

    seg = ts.segment(run)([], raw, 1.0, nudge=None, loop=Loop("taken"))
    assert seg == {"exit": 0}


# ----------------------------------------------------------------------------- a retried round's minutes


class TimedHost(RoundHost):
    """The harness's own rule for a round's model time from an offset."""

    def model_s_from(self, raw: Path, rm: Json, start: int) -> float:
        return loop.model_used_s(raw / "events.jsonl", start, list(rm.get("segments") or []))


def long_step(ev: Ev, secs: int, out: int = 10) -> None:
    ev.ts += 1000
    ev.add({"type": "step_start", "timestamp": ev.ts})
    ev.ts += secs * 1000
    ev.add({"type": "step_finish", "timestamp": ev.ts, "part": {"tokens": {"input": 10, "output": out}}})


def test_a_retried_round_counts_its_minutes_once(raw: Path, ev: Ev) -> None:
    """The consumed attempt ran 10 model minutes and keeps its own record; the retry ran 5. The harness's `model_s`
    counts both, from the round's first start: v29 records the retry's 5 (v28 keeps the 15)."""
    long_step(ev, 600)
    off = ev.size
    long_step(ev, 300)
    rf = {"segment": 1, "events_offset": off, "steps": 1}
    rm = rm_of(model_s=900.0, retry_from=rf, segments=[{"events_offset": 0}, {"events_offset": off}])
    d = verdict(raw, rm, V29, TimedHost())
    assert (d["model_min"], d["model_min_from_start"]) == (5.0, 15.0)
    d28 = verdict(raw, rm, scaffold.name("v28"), TimedHost())
    assert d28["model_min"] == 15.0 and "model_min_from_start" not in d28
    d29 = verdict(raw, {k: v for k, v in rm.items() if k != "retry_from"}, V29, TimedHost())
    assert d29["model_min"] == 15.0 and "model_min_from_start" not in d29  # a round run once: as the harness says


def test_a_read_that_a_checkpoint_crossed_is_taken_again(tmp_path: Path) -> None:
    home = tmp_path / "home"
    db(home, [(SID, "compaction", T0 + 2, {"tokens": {"output": 50}})]).close()
    good = (home / C.DB).read_bytes()
    reads: list[str] = []

    def moving(rel: str) -> bytes:
        """The database file differs at its second read of the first try (a checkpoint wrote it)."""
        reads.append(rel)
        return b"old" if len(reads) == 1 else good if rel == C.DB else (home / rel).read_bytes()

    assert C.from_db(moving, SID, tmp_path / "w") == [C.Compaction(created_ms=T0 + 2, tokens=50)]
    assert reads.count(C.DB) == 4  # the first try's two, the second's two
    always: list[int] = []

    def churning(rel: str) -> bytes:
        always.append(1)
        return str(len(always)).encode() if rel == C.DB else b""

    assert C.from_db(churning, SID, tmp_path / "w") is None


def test_the_watch_reads_again_near_the_cap_and_every_few_steps(raw: Path, ev: Ev) -> None:
    """A compaction whose context fall a large tool result hid is still read."""
    partial(raw)
    calls: list[int] = []

    def counted(sid: str) -> list[C.Compaction] | None:
        calls.append(1)
        return []

    w = meter.TokenWatch(raw, ev.path, 100_000, 50.0, retry=False, now=0.0, reader=counted)
    for k in range(meter.TokenWatch.RECOUNT_STEPS):
        ev.step(10, prompt=1000 + k)
        w.poll()
    assert len(calls) == 1  # the first step only: no prompt fell
    ev.step(10, prompt=5000)
    w.poll()
    assert len(calls) == 2  # RECOUNT_STEPS steps since the last read
    ev.step(90_000, prompt=6000)  # now at 90 % of the cap
    w.poll()
    ev.step(10, prompt=7000)
    w.poll()
    assert len(calls) == 4  # every step near the cap
