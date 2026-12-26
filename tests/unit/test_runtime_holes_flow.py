# SPDX-License-Identifier: Apache-2.0
"""The leaf's decisions on small invented ledgers: what a task's end writes (attempts, proofs, manifests, results),
what the leaf does next (the steps, the riskiest one first, retries, almost done, a repair outline, the assembly and
its repair, the budgets and the reserve), the step pre-check, the explanation, and the stages a worker calls
(`after_run`, `assemble`, `closed_hole`) with a fake gateway and no Lean."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any, cast

import pytest

from prove2me_agent.runtime import scaffold
from prove2me_agent.runtime.holes import after as PA
from prove2me_agent.runtime.holes import assemble as A
from prove2me_agent.runtime.holes import budget as B
from prove2me_agent.runtime.holes import decide as D
from prove2me_agent.runtime.holes import explain as X
from prove2me_agent.runtime.holes import extract as E
from prove2me_agent.runtime.holes import ledger as HL
from prove2me_agent.runtime.holes import precheck as P
from prove2me_agent.runtime.holes import record as RC
from prove2me_agent.runtime.holes import seed as SD
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes import tasks as TK
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger, prefix_of
from prove2me_agent.runtime.spec_types import ModelRun

Json = dict[str, Any]
LEAF = "p2m-abc123"
TRIAL = "t9"
SKEL1 = f"{TRIAL}-{LEAF}-s1"
SIGS = ("(n : ℕ) : n + 0 = n", "(n : ℕ) : 0 + n = n", "(n : ℕ) : n * 1 = n")
OUTLINE = (
    "import Mathlib\n\ntheorem s1 (n : ℕ) : n + 0 = n := by\n  sorry\n\n"
    "-- riskiest\ntheorem s2 (n : ℕ) : 0 + n = n := by\n  sorry\n\n"
    "theorem solution (n : ℕ) : n + 0 = 0 + n := by\n  rw [s1, s2]\n"
)


def base_text(n: int) -> str:
    blocks = "".join(f"namespace B0{i + 1}\ntheorem solution {SIGS[i]} := sorry\nend B0{i + 1}\n\n" for i in range(n))
    return f"import Mathlib\n\n{blocks}theorem solution (n : ℕ) : n + 0 = 0 + n := by\n  simp\n"


def spec(role: str = "skeleton", gen: int = 1, task: str = SKEL1, **kw: Any) -> ModelRun:
    v5: Json = {"role": role, "gen": gen, "task": task, **kw.pop("v5", {})}
    return cast(
        ModelRun,
        {
            "v": 2,
            "scaffold": "v22",
            "trial": TRIAL,
            "leaf": "N01",
            "leaf_id": LEAF,
            "group": "g1",
            "theorem": "Ex.thm",
            "selection": "sel1",
            "order": 4,
            "task": task,
            "date": "2000-01-01",
            "caps": {"steps": 90, "minutes": 60, "fix_rounds": 2, "fix_steps": 40, "fix_minutes": 20},
            "v5": v5,
            **kw,
        },
    )


def row(gen: int, i: int, **kw: Any) -> Json:
    key = f"{gen:x}{i:x}" + "a" * 14
    hl: Json = {"hole": {"drop": [], "sig": SIGS[i], "sig_key": f"sig{i}", "key": key}, "extra_defs": {}}
    return {
        "index": i,
        "kind": "lemma",
        "status": "open",
        "key": key,
        "sig": SIGS[i],
        "goal": f"⊢ {SIGS[i]}",
        "block": f"B0{i + 1}",
        "line": 3 + 4 * i,
        "leaf": hl,
        **kw,
    }


def manifest(led: Ledger, gen: int = 1, n: int = 2, commit: bool = True, sp: ModelRun | None = None, **kw: Any) -> Json:
    rows: list[Json] = kw.pop("holes", None) or [row(gen, i) for i in range(n)]
    m: Json = {
        "v": 1,
        "trial": TRIAL,
        "leaf": LEAF,
        "task": f"{TRIAL}-{LEAF}-s{gen}",
        "gen": gen,
        "env": "env",
        "slug": "ex",
        "outline": OUTLINE,
        "base": base_text(len(rows)),
        "holes": rows,
        "n": len(rows),
        "lemmas": sum(r["kind"] == "lemma" for r in rows),
        "inplace": sum(r["kind"] != "lemma" for r in rows),
        "at": "2000-01-01T00:00:00Z",
        "spec": RC.manifest_spec(sp or spec()),
        **kw,
    }
    if commit:
        led.put_manifest(TRIAL, LEAF, gen, m)
    return m


def record(
    spec: Json,
    tid: str,
    title: str,
    order: int,
    role: ST.SpecRole,
    *,
    gen: int | None = None,
    parent: str | None = None,
    needs: Iterable[str] = (),
    retry_of: str | None = None,
    replaces: str | None = None,
    hole_key: str | None = None,
    hole_index: int | None = None,
) -> Json:
    outline = gen is not None and tid != ST.skel_id(
        cast(ModelRun, spec), gen
    )  # an outline's own record has no outline label
    labels: Json = {"trial": spec["trial"], **({"outline": str(gen)} if outline else {})}
    out: Json = {"id": tid, "title": title, "order": order, "role": role, "spec": spec, "labels": labels}
    for k, v in (("parent", parent), ("retry_of", retry_of), ("replaces", replaces), ("hole_key", hole_key)):
        if v:
            out[k] = v
    if list(needs):
        out["needs"] = list(needs)
    if hole_index is not None:
        out["hole_index"] = hole_index
    return out


class Queue:
    """The gateway's queue: the leaf's live tasks; creates and cancels recorded."""

    def __init__(self, rows: Iterable[Json] = (), fail: bool = False) -> None:
        self.rows, self.fail = list(rows), fail
        self.created: list[Json] = []
        self.cancelled: list[str] = []

    def list(self, state: str = "", kind: str = "", exported: str = "") -> tuple[int, Any]:
        if self.fail:
            raise OSError("down")
        return 200, {"tasks": [r for r in self.rows if not state or r.get("state") == state]}

    def get(self, task: str) -> tuple[int, Any]:
        r = next((r for r in self.rows if r["id"] == task and r.get("spec")), None)
        return (200, {"task": r}) if r else (404, {})

    def create(self, task: Json) -> tuple[int, Any]:
        new = task["id"] not in {t["id"] for t in self.created}
        self.created.append(task)
        return (201 if new else 200), {}

    def call(self, method: str, path: str = "", body: Json | None = None) -> tuple[int, Any]:
        self.cancelled.append(path.rsplit("/", 2)[-2])
        return 200, {}

    def cancel(self, task: str, reason: str = "") -> tuple[int, Any]:
        self.cancelled.append(task)
        return 200, {}

    @staticmethod
    def _t(task: str) -> str:
        return f"/v1/projects/prove2me/tasks/{task}"


@pytest.fixture(autouse=True)
def frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter(f"2000-01-01T00:{m:02d}:00Z" for m in range(1, 60))
    monkeypatch.setattr(E, "now", lambda: next(clock))


def ids(tasks: list[Json]) -> list[str]:
    return [str(t["id"]) for t in tasks]


def attempt(led: Ledger, key: str, task: str, **kw: Any) -> None:
    led.add_attempt(key, task, {"task": task, "trial": TRIAL, "leaf": "N01", "gen": 1, "model_min": 10.0, **kw})


# ----------------------------------------------------------------------------- statuses and the plain decision


def test_a_steps_status_from_its_tries(led: Ledger) -> None:
    r = row(1, 0)
    assert ST.hole_status(led, {"kind": "inplace"}) == {"status": "inplace"}
    assert ST.hole_status(led, r)["status"] == "open"
    attempt(led, r["key"], "a1", outcome="check_error", failure="infra", free_retry=True)
    attempt(led, r["key"], "a2", outcome="refused", failure="sorry")
    assert ST.hole_status(led, r)["status"] == "open"
    st = ST.hole_status(led, r, end_rule=True)
    assert st["status"] == "failed" and st["refused"]
    attempt(led, r["key"], "a3", outcome="compile_error", failure="compile_error", stalled=False)
    assert ST.hole_status(led, r)["status"] == "failed"
    attempt(led, r["key"], "a4", outcome="disproved", failure="false")
    assert ST.hole_status(led, r)["status"] == "false"
    led.put_proof(r["key"], {"text": "x", "task": "a5"})
    assert ST.hole_status(led, r)["status"] == "proved"
    assert not ST.ends({"outcome": "refused", "mode": "disproof"}) and ST.ends({"claimed_false": {"claim": "x"}})
    assert not ST.ends({"outcome": "compile_error", "stalled": False})


def test_the_plain_decision(led: Ledger) -> None:
    m = manifest(led, inplace=0)
    open2 = [{"status": "open", "attempts": 0}] * 2
    assert ST.decide(m, open2, "none", None, 3)["next"] == "wait"
    d = ST.decide(m, [{"status": "open", "attempts": 1}, {"status": "proved"}], "none", None, 3)
    assert d == {"next": "retry", "holes": [0], "progress": (1, 2)}
    assert ST.decide(m, [{"status": "proved"}] * 2, "none", None, 3)["next"] == "assemble"
    assert ST.decide(m, [{"status": "failed"}, {"status": "proved"}], "none", None, 3)["next"] == "reskeleton"
    last = ST.decide({**m, "gen": 3}, [{"status": "false"}, {"status": "open"}], "none", None, 3)
    assert last["next"] == "done" and last["outcome"] == "holes_failed"
    asm: Json = {"outcome": "assembly_failed", "attempt": 1}
    assert ST.decide(m, [{"status": "proved"}] * 2, "none", asm, 3)["outcome"] == "assembly_failed"
    assert ST.decide(m, [{"status": "proved"}] * 2, "none", asm, 3, True) == {
        "next": "assemble",
        "attempt": 2,
        "progress": (2, 2),
        "holes": [],
    }
    with pytest.raises(ValueError, match="unknown decision"):
        ST.next_of({"next": "dance"})
    assert [ST.makes_tasks(n) for n in ST.NEXTS].count(True) == 6


def test_ids_limits_and_the_ledger_layout(led: Ledger) -> None:
    assert ST.skel_id(spec(), 2) == f"{TRIAL}-{LEAF}-s2" and ST.hole_task_id(SKEL1, 0, 2) == f"{SKEL1}-h01-a2"
    with pytest.raises(ValueError, match="leaf id"):
        ST.skel_id({**spec(), "leaf_id": "N01"}, 1)
    with pytest.raises(ValueError, match="count from 1"):
        ST.skel_id(spec(), 0)
    assert ST.limits({**spec(), "free_gens": 3, "repair_gens": 1}) == (2, 5)
    assert prefix_of({"trial": "bench-x", "ledger_isolate": True}) == "holes/bench/bench-x/"
    assert prefix_of({"trial": "t9"}) == "holes/"
    with pytest.raises(scaffold.ScaffoldError):
        ST.scaffold_of(cast(ModelRun, {"scaffold": "v1"}))
    assert ST.role_of(cast(ModelRun, {"v5": {"role": "hole"}})) == "hole" and ST.role_of(cast(ModelRun, {})) is None
    m = manifest(led)
    assert led.manifests(TRIAL, LEAF)[0]["gen"] == 1 and led.manifests(TRIAL, "p2m-000000") == []
    assert led.trials() == [TRIAL] and led.manifests_under(TRIAL, LEAF)[0]["task"] == SKEL1
    legacy = Ledger(led.st, "env", legacy=lambda lg, t, leaf: lg.manifests_under(t, LEAF))
    assert legacy.manifests(TRIAL, "p2m-000000")[0]["gen"] == 1
    assert led.put_assembly(TRIAL, LEAF, 1, {"outcome": "assembly_failed"})
    assert led.put_assembly(TRIAL, LEAF, 1, {"outcome": "proved"}, attempt=2)
    assert not led.put_assembly(TRIAL, LEAF, 1, {"outcome": "proved"}, attempt=2)
    assert (led.assembly(TRIAL, LEAF, 1) or {})["attempt"] == 2 and led.assembly(TRIAL, LEAF, 2) is None
    assert ST.manifest_of(led, spec(), 1) == m and ST.asm_repair_key(m) != A.rest_key(m)


# ----------------------------------------------------------------------------- the first tasks of an outline


def test_the_riskiest_step_runs_alone_first_while_the_slots_are_full(led: Ledger) -> None:
    m = manifest(led)  # the outline marks step 2 `-- riskiest`
    assert ST.riskiest(m) == ("hole", 1)
    tasks = D.first_tasks(spec(), m, led, 4, record)
    assert ids(tasks) == [f"{SKEL1}-h02"]
    assert tasks[0]["labels"][TK.HOLE_STATES] == "1=wait:2 2=task"
    spare = {"free": 5, "queued": 1}
    rel = D.first_tasks(spec(), m, led, 4, record, capacity=spare)
    assert ids(rel) == [f"{SKEL1}-h01", f"{SKEL1}-h02"]
    assert rel[0]["spec"]["riskiest_released"] == {"free": 5, "queued": 1, "tasks": 2}
    assert D.spare_release({"free": 1, "queued": 0}, 2) is None and D.spare_release({"free": "x"}, 1) is None
    assert D.spare_release(None, 1) is None and D.spare_release({"free": 0, "queued": 0}, 0) is None
    busy = D.first_tasks(spec(), m, led, 4, record, busy=[m["holes"][1]["key"]], capacity=spare)
    assert ids(busy) == [f"{SKEL1}-h01"]


def test_the_pre_check_orders_the_first_tasks(led: Ledger) -> None:
    pc: Json = {"steps": {"0": {"verdict": "doubtful", "why": "?"}}, "order": [0]}
    m = manifest(led, precheck=pc)
    assert ST.flagged(m) == [0] and ST.verdict_of(m, 0) == "doubtful" and ST.verdict_of(m, 1) is None
    assert ST.riskiest(m) == ("hole", 0) and ST.riskiest(m, precheck=False) == ("hole", 1)
    assert ids(D.first_tasks(spec(), m, led, 4, record)) == [f"{SKEL1}-h01"]


def test_the_in_place_task_runs_first_and_alone(led: Ledger) -> None:
    rows = [row(1, 0), {"index": 1, "kind": "inplace", "status": "open"}]
    m = manifest(led, holes=rows)
    assert ST.riskiest(m) == ("rest", None)
    tasks = D.first_tasks(spec(), m, led, 4, record)
    assert ids(tasks) == [f"{SKEL1}-rest"]
    assert tasks[0]["spec"]["v5"]["key"] == A.rest_key(m)
    assert tasks[0]["labels"][TK.HOLE_STATES] == "1=wait:inplace 2=inplace"


def test_an_outline_whose_steps_are_closed_goes_to_the_assembly(led: Ledger) -> None:
    rows = [row(1, 0, status="proved", reused="prepass:simp"), row(1, 1, status="proved", by="formalpedia:Nat.x")]
    m = manifest(led, holes=rows)
    for r in rows:
        led.put_proof(r["key"], {"text": "t", "task": SKEL1, "by": "prepass:simp"})
    tasks = D.first_tasks(spec(), m, led, 4, record)
    assert ids(tasks) == [f"{SKEL1}-asm"] and tasks[0]["order"] == 4
    assert tasks[0]["labels"][TK.HOLE_STATES] == "1=prepass:simp 2=known:Nat.x"
    assert TK.asm_order(cast(ModelRun, {"order": 4, "leaf_group": "x"}), 4) == 4


# ----------------------------------------------------------------------------- after a hole task


def hole_spec(i: int, gen: int = 1, att: int = 1, **kw: Any) -> ModelRun:
    tid = ST.hole_task_id(f"{TRIAL}-{LEAF}-s{gen}", i, att)
    return spec("hole", gen, tid, v5={"index": i, "attempt": att, "key": row(gen, i)["key"]}, **kw)


def end_hole(led: Ledger, i: int, outcome: str, att: int = 1, **kw: Any) -> Json:
    return RC.record_hole(led, hole_spec(i, att=att), {"outcome": outcome}, kw.pop("proof", None), {}, [], **kw)


def test_a_proved_step_and_the_held_steps_start(led: Ledger) -> None:
    manifest(led, n=3)
    end_hole(led, 1, "proved", proof="theorem solution := rfl")
    d, tasks = D.advance(spec(), led, 4, record)
    assert d is not None and d["next"] == "start" and ids(tasks) == [f"{SKEL1}-h01", f"{SKEL1}-h03"]


def test_a_failed_step_is_tried_again_then_ends_the_outline(led: Ledger) -> None:
    m = manifest(led, n=2)
    end_hole(led, 1, "compile_error")  # stalled (one round): ends the step
    d, tasks = D.advance(spec(), led, 4, record)
    assert d is not None and d["next"] == "retry" and d.get("almost") and ids(tasks) == [f"{SKEL1}-h02-a2"]
    assert tasks[0]["retry_of"] == f"{SKEL1}-h02"
    end_hole(led, 1, "timeout", att=2)
    d, tasks = D.advance(spec(), led, 4, record)
    assert d is not None and d["next"] == "reskeleton" and ids(tasks) == [f"{TRIAL}-{LEAF}-s2"]
    failed = tasks[0]["spec"]["v5"]["failed"]
    assert failed[0]["index"] == 1 and failed[0]["why"] == "failed" and tasks[0]["replaces"] == m["task"]


def test_a_refused_step_ends_with_what_its_task_said(led: Ledger) -> None:
    manifest(led, n=2)
    end_hole(led, 0, "proved", proof="p")
    rec = end_hole(led, 1, "refused", notes_text="The step is false for n = 0.")
    assert rec["ends_hole"] and rec["said"].startswith("The step")
    d, tasks = D.advance(spec(), led, 4, record)
    assert d is not None and d["next"] == "reskeleton"
    f = tasks[0]["spec"]["v5"]["failed"][0]
    assert f["why"] == "refused" and "false" in f["said"]
    assert ST.said_false(led, row(1, 1)) and ST.refused_said(led, row(1, 1)) is not None


def test_a_disproved_step_is_false_and_its_evidence_travels(led: Ledger) -> None:
    manifest(led, n=2)
    rec = end_hole(led, 1, "disproved", disproof_text="theorem solution_neg : ¬ ... := by decide")
    assert rec["failure"] == "false" and rec["disproof_text"].startswith("theorem")
    d, tasks = D.advance(spec(), led, 4, record)
    # step 1 was held back behind it, never tried: the next outline repairs this one
    assert d is not None and d["next"] == "reskeleton" and d["repair"]["false"] == [1]
    f = tasks[0]["spec"]["v5"]["failed"][0]
    assert f["why"] == "false" and "disproof" in f


def test_a_claimed_false_step_fails_and_the_next_task_may_not_claim_again(led: Ledger) -> None:
    manifest(led, n=2)
    claim: Json = {"claim": "false at 0", "counterexample": "n = 0", "step": 4}
    rec = end_hole(led, 0, "compile_error", claim=claim, notes_text="see claim")
    assert rec["failure"] == "claimed_false" and rec["claimed_false"]["claim"] == "false at 0"
    assert ST.claimed_attempt(led, row(1, 0)) is not None
    assert ST.hole_status(led, row(1, 0), end_rule=True)["status"] == "failed"


def test_a_repair_outline_when_a_model_proved_a_step(led: Ledger) -> None:
    manifest(led, n=2)
    end_hole(led, 0, "proved", proof="p")
    end_hole(led, 1, "timeout")
    end_hole(led, 1, "no_solution", att=2)
    d, tasks = D.advance(spec(), led, 4, record)
    assert d is not None and d["repair"] == {"depth": 1, "from_gen": 1, "holes": [1], "false": []}
    s2 = tasks[0]["spec"]
    assert s2["repair_gens"] == 1 and s2["repair_depth"] == 1 and s2["v5"]["repair"]["from_gen"] == 1
    assert "repair" in tasks[0]["title"]
    assert D.repair_due({**spec(), "repair_depth": 2}, manifest(led, commit=False), [], "none", led, [1]) is None


def test_the_check_error_is_a_free_retry_once(led: Ledger) -> None:
    manifest(led, n=2)
    rec = end_hole(led, 0, "check_error", files={"solution.lean": "x" * (RC.KEPT_MAX + 1), "gone": None})
    assert rec["free_retry"] and rec["failure"] == "infra" and rec["kept"]["truncated"] == ["solution.lean"]
    sp = hole_spec(0, att=2)
    second = RC.record_hole(led, sp, {"outcome": "check_error"}, None, {}, [], files={})
    assert not second["free_retry"]
    assert RC.check_error_infra(led, "k", spec(), "proved", None, None) == {}


def test_the_stall_fields() -> None:
    assert RC.stall_fields([{"errors": [3, 1]}, {"errors": 2}]) == {"errors_by_round": [3, 2], "stalled": False}
    assert RC.stall_fields([{"errors": 2}, {"errors": 2}, {"unscored": True}])["stalled"]
    assert RC.stall_fields([{"errors": None}])["stalled"]


# ----------------------------------------------------------------------------- the in-place task


def rest_spec(m: Json, att: int = 1, **v5: Any) -> ModelRun:
    tid = f"{SKEL1}-rest" + (f"-a{att}" if att > 1 else "")
    return spec("rest", 1, tid, v5={"key": A.rest_key(m), **({"attempt": att} if att > 1 else {}), **v5})


def test_the_in_place_task_almost_done_gets_one_more_try_from_its_last_file(led: Ledger) -> None:
    rows = [row(1, 0), {"index": 1, "kind": "inplace", "status": "open"}]
    m = manifest(led, holes=rows)
    end_hole(led, 0, "proved", proof="p")
    rounds: list[Json] = [{"model_min": 3}]
    RC.record_rest(led, rest_spec(m), "compile_error", m["base"], {}, None, rounds=rounds, left=1, errors="e")
    d, tasks = D.advance(spec(), led, 4, record)
    assert d is not None and d["next"] == "rest" and d["almost"] and ids(tasks) == [f"{SKEL1}-rest-a2"]
    assert tasks[0]["spec"]["v5"]["seed_last"] and tasks[0]["retry_of"] == f"{SKEL1}-rest"
    fields = SD.rest_fields(tasks[0]["spec"], led)
    assert fields["v13_seed_last"] and fields["v5_blocks"] == ["B01"]


def test_the_in_place_task_proved_the_leaf(led: Ledger, tmp_path: Path) -> None:
    rows = [row(1, 0), {"index": 1, "kind": "inplace", "status": "open"}]
    m = manifest(led, holes=rows, plan="## Goal\nShow it.\n\n## Method\nInduction on n.\n")
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "solution.lean").write_text("import Mathlib\n\ntheorem solution : True := trivial\n")
    (raw / "check.json").write_text(json.dumps({"outcome": "proved", "axioms": []}))
    q = Queue([{"id": f"{SKEL1}-h01", "state": "queued"}, {"id": f"{TRIAL}-{LEAF}-s2", "state": "queued"}])
    w = world(led, q)
    v5 = PA.after_run(rest_spec(m), {"slug": "ex"}, raw, {"final": {"outcome": "proved"}, "rounds": []}, w)
    assert v5["result"] == "proved" and v5["next"] == "done"
    assert v5["cancelled"] == [f"{SKEL1}-h01", f"{TRIAL}-{LEAF}-s2"]  # the next outline, queued, too
    res = led.result(TRIAL, LEAF) or {}
    assert res["outcome"] == "proved" and res["role"] == "rest"
    text = (raw / "explanation.md").read_text()
    assert "Induction on n." in text and "`s1`, `s2`" in text
    d, tasks = D.advance(hole_spec(0), led, 4, record)
    assert d is not None and d["next"] == "done" and d["outcome"] == "proved" and tasks == []


# ----------------------------------------------------------------------------- the assembly and its repair


class Checks:
    def __init__(self, outcome: str) -> None:
        self.outcome, self.texts = outcome, list[str]()

    def __call__(self, lf: Json, text: str, out: Path, timeout: int | None = None, cpu_s: int | None = None) -> Json:
        self.texts.append(text)
        out.mkdir(parents=True, exist_ok=True)
        (out / "check.log").write_text("$ lake build\ntrace: x\nerror: ./Solutions/Sol_ex.lean:9:2: unsolved goals\n")
        return {"outcome": self.outcome, "detail": None if self.outcome == "proved" else "1 error", "axioms": []}


def ops(check: Checks) -> E.Ops:
    def no(*a: Any, **k: Any) -> Any:
        raise AssertionError("no Lean here")

    return E.Ops(build=no, verify=no, check=check, skeleton=no, try_build=no)


def world(led: Ledger, q: Queue | None = None, check: Checks | None = None, cap: Json | None = None) -> PA.World:
    def extract(sp: Any, lf: Json, text: str, out: Path) -> Json:
        raise AssertionError("the round's manifest is there")

    return PA.World(
        led=led,
        queue=q,
        record=record,
        ops=ops(check or Checks("proved")),
        extract=extract,
        capacity=lambda sp: cap,
        release="abc",
        safe_text=lambda x, n: str(x)[:n],
        log=lambda s: None,
        sleep=SLEPT.append,
    )


SLEPT: list[float] = []  # the waits between a create's tries (never slept here)


def prove_all(led: Ledger, m: Json) -> None:
    for r in m["holes"]:
        if r["kind"] == "lemma":
            text = f"import Mathlib\n\ntheorem solution {r['sig']} := by simp\n"
            led.put_proof(r["key"], {"text": text, "task": "x"})


def test_a_proved_assembly_and_its_explanation(led: Ledger, tmp_path: Path) -> None:
    m = manifest(led, plan="**Goal.** Show the sum commutes; the budget is 4 holes.\n\n**Approach.** Rewrite.\n")
    prove_all(led, m)
    d, tasks = D.advance(hole_spec(1), led, 4, record)
    assert d is not None and d["next"] == "assemble" and ids(tasks) == [f"{SKEL1}-asm"]
    sp = tasks[0]["spec"]
    r = PA.assemble(cast(ModelRun, {**sp, "task": f"{SKEL1}-asm"}), {"slug": "ex"}, tmp_path / "raw", world(led))
    assert r["outcome"] == "proved" and r["next"] is None and r["fp"] is None
    asm = led.assembly(TRIAL, LEAF, 1) or {}
    assert asm["outcome"] == "proved" and "simp" in asm["text"]
    text = (tmp_path / "raw" / "assembly" / "explanation.md").read_text()
    assert "Show the sum commutes." in text and "budget" not in text and "Rewrite." in text


def test_a_failed_assembly_gets_its_glue_repair_then_ends(led: Ledger, tmp_path: Path) -> None:
    m = manifest(led)
    prove_all(led, m)
    q = Queue()
    asp = spec("asm", 1, f"{SKEL1}-asm", v5={"attempt": 1})
    r = PA.assemble(asp, {"slug": "ex"}, tmp_path / "raw", world(led, q, Checks("compile_error")))
    assert r["outcome"] == "assembly_failed" and r["check_outcome"] == "compile_error"
    assert r["next"] is not None and r["next"]["next"] == "asm_repair"
    assert r["next"]["created"] == [f"{SKEL1}-rest"]
    rep = q.created[0]["spec"]
    assert rep["v5"]["asm_repair"] == {"try": 1, "from": "assembly"} and rep["v5"]["key"] == ST.asm_repair_key(m)
    assert rep["caps"]["fix_rounds"] == 0 and rep["leaf_caps"]["minutes"] == 60
    fields = SD.rest_fields(rep, led)
    assert fields["v5_lines"] == [] and "unsolved goals" in fields["v14_asm_repair"]["errors"]
    # the repair asks for step 2's statement to change: it goes back as a repair outline
    raw = tmp_path / "rep"
    raw.mkdir()
    (raw / "NOTES.md").write_text("RESTATE: step 2: needs n > 0\n")
    v5 = PA.after_run(rep, {"slug": "ex"}, raw, {"final": {"outcome": "compile_error"}, "rounds": []}, world(led, q))
    assert v5["restate"] == 2 and v5["next"] == "reskeleton"
    s2 = q.created[-1]
    assert s2["id"] == f"{TRIAL}-{LEAF}-s2" and s2["spec"]["v5"]["failed"][0]["why"] == "restate"
    assert RC.restate_of("RESTATE: step 0: x") is None and RC.restate_of(None) is None


def test_the_assembly_repair_after_the_in_place_task_and_its_limit(led: Ledger) -> None:
    rows = [row(1, 0), {"index": 1, "kind": "inplace", "status": "open"}]
    m = manifest(led, holes=rows)
    prove_all(led, m)
    last = base_text(1).replace("simp", "omega")  # the gaps filled, the lemma block kept
    RC.record_rest(led, rest_spec(m), "compile_error", last, {}, None, rounds=[], left=3, errors="error: x")
    st, rest = ST.statuses(led, spec(), m), ST.rest_status(led, m)
    due = D.asm_repair_due(spec(), m, st, rest, led)
    assert due is not None and due["asm_repair"]["from"] == "rest"
    text, errs = A.repair_seed(m, led, "rest")
    assert "omega" in text and errs == "error: x"
    sp = spec(v5={})
    for k in range(2):
        led.add_attempt(ST.asm_repair_key(m), f"r{k}", {"task": f"r{k}", "outcome": "compile_error"})
    assert D.asm_repair_due(sp, m, st, rest, led) is None
    with pytest.raises(ValueError, match="no file"):
        A.repair_seed(manifest(led, gen=2, commit=False, base="other"), led, "rest")


def test_the_assembly_runs_again_only_on_a_new_text(led: Ledger, tmp_path: Path) -> None:
    m = manifest(led)
    prove_all(led, m)
    A.assemble_leaf({"slug": "ex"}, m, led, Checks("refused"), tmp_path / "a", 1, E.now)
    asm = led.assembly(TRIAL, LEAF, 1)
    assert not D.asm_retry(m, led, asm)
    assert D.asm_retry(m, led, {**(asm or {}), "text_sha256": "0"})
    assert not D.asm_retry(m, led, {**(asm or {}), "attempt": 2}) and not D.asm_retry(m, led, None)
    assert not D.asm_retry(manifest(led, gen=2, commit=False), led, {"outcome": "assembly_failed", "attempt": 1})
    m3 = manifest(led, gen=3, commit=False)
    r = A.assemble_leaf({"slug": "ex"}, m3, led, Checks("proved"), tmp_path / "b", 1, E.now)
    assert r["outcome"] == "not_ready"


# ----------------------------------------------------------------------------- budgets, caps and the reserve


def test_the_lemma_budget_stops_new_model_work(led: Ledger) -> None:
    manifest(led, n=2)
    end_hole(led, 0, "proved", proof="p")
    for k in range(25):
        attempt(led, row(1, 1)["key"], f"x{k}", outcome="timeout", failure="timeout", at=f"2000-01-02T00:{k:02d}:00Z")
    b = B.lemma_budget(spec(), led, LEAF, False)
    assert b is not None and b["rule"] == "hours" and b["hours_since"] >= 4.0
    d, tasks = D.advance(spec(), led, 4, record)
    assert d is not None and d["outcome"] == "budget_spent" and d["stopped"] == "reskeleton" and tasks == []
    assert PA.decision_fields(d)["end"] == "budget_spent"
    assert not D.keeps_running(d) and D.keeps_running({"next": "done", "outcome": "case_cap", "stopped": "retry"})
    stop = D.outline_retry_stop(spec(), led)
    assert stop is not None and stop["outcome"] == "budget_spent"


def test_the_outline_budget_counts_accepted_outlines_since_the_last_proof(led: Ledger) -> None:
    for g in (1, 2):
        manifest(led, gen=g)
        RC.record_outline_run(led, spec(task=f"{TRIAL}-{LEAF}-s{g}", v5={"gen": g}), {"outcome": "outline"}, [])
    b = B.lemma_budget(spec(), led, LEAF, True)
    assert b is not None and b["rule"] == "outlines" and b["outlines_since"] == 2
    assert B.lemma_budget(spec(), led, LEAF, False) is None


def test_the_case_cap(led: Ledger) -> None:
    m = manifest(led)
    cap: Json = {"gpu_h": 0.1, "outlines": 1}
    sp = spec(case_cap=cap)
    attempt(led, row(1, 0)["key"], "a", outcome="timeout", model_min=7.0, at="2000-01-01T01:00:00Z")
    hit = B.case_cap_hit(sp, led, LEAF, m, {"next": "retry"})
    assert hit is not None and hit["rule"] == "gpu_h"
    assert B.case_cap_hit(sp, led, LEAF, m, {"next": "wait"}) is None
    sp2 = spec(case_cap={"outlines": 0, "gpu_h": 9})
    assert (B.case_cap_hit(sp2, led, LEAF, m, {"next": "reskeleton"}) or {})["rule"] == "outlines"
    d = D.gates(sp, m, led, LEAF, {"next": "retry", "holes": [0], "asm_repair": {}})
    assert d["outcome"] == "case_cap" and "asm_repair" not in d
    assert D.first_tasks(sp, m, led, 4, record) == []


def test_the_reserve_funds_new_tasks_from_what_is_left(led: Ledger) -> None:
    manifest(led)
    sp = spec(case_cap={"gpu_h": 1.0})
    live = [
        {"id": f"{SKEL1}-h01", "state": "leased", "role": "hole", "spec": hole_spec(0), "live": {"model_ms": 6e5}},
        {"id": f"{SKEL1}-asm", "state": "queued", "role": "asm"},
    ]
    q = Queue(live)
    rv = B.reserve_view(q, sp, lambda s: None, led)
    assert rv is not None and [r["id"] for r in rv["live"]] == [f"{SKEL1}-h01"] and rv["reserved_min"] > 0
    fl = B.inflight_minutes(q, sp, lambda s: None)
    assert fl is not None and fl["min"] == 10.0
    t = TK.next_tasks(sp, manifest(led, commit=False), {"next": "start", "holes": [1]}, led, 4, record)
    funded, rec = B.allot({**sp, "reserve": rv}, t, led, LEAF, lambda s: None)
    assert rec and (rec[0].get("deferred") or funded[0]["spec"].get("reserve_min"))
    assert B.reserve_view(Queue(fail=True), sp, lambda s: None, led) is None
    assert B.budget_min(spec()) is None and B.free_min(spec(), led, LEAF) is None
    w = world(led, Queue(fail=True))
    kept, frec = PA.fund(w, sp, "unknown", t)
    assert kept == [] and frec == {"unknown": True, "held": [t[0]["id"]]}
    assert PA.fund(w, sp, "off", t) == (t, None)


def test_the_reserve_trims_a_task_to_fit_and_the_round_plan_follows() -> None:
    sp = spec("hole", case_cap={"gpu_h": 1.0})
    full = B.full_cap_min(sp)
    assert full == 60 + (2 + scaffold.load("v22").fix_while_falling_extra) * 20
    c = B.clamp(sp, 120.0, 15.0)
    assert c["reserve_min"] == 120 and c["caps"]["minutes"] == 40
    assert c["leaf_caps"] == sp["caps"]  # its children start from the plan's caps, not the cut ones
    assert B.clamp(cast(ModelRun, c), 100.0, 15.0)["leaf_caps"] == sp["caps"] and "leaf_caps" not in B.clamp(
        sp, 1000.0, 15.0
    )
    tight = B.clamp(sp, 30.0, 15.0)
    assert tight["caps"]["fix_rounds"] == 0 and tight["caps"]["minutes"] == 30
    assert B.fit_rounds(4, 2, 60, 20, None) == (4, 2, True)
    assert B.fit_rounds(4, 2, 60, 20, 100) == (2, 2, False)
    assert B.fit_rounds(1, None, 60, 20, 100) == (1, None, False)
    assert B.precheck_min(spec()) == 10.0 and B.precheck_min(sp) == 0.0


# ----------------------------------------------------------------------------- after an outline task


def outline_raw(tmp_path: Path, m: Json | None, outcome: str = "outline", **files: str) -> Path:
    raw = tmp_path / "raw-outline"
    (raw / "outline").mkdir(parents=True, exist_ok=True)
    text = OUTLINE
    (raw / "solution.lean").write_text(text)
    (raw / "PLAN.md").write_text("## Goal\nThe theorem.\n")
    if m is not None:
        import hashlib

        (raw / "outline" / "outline.json").write_text(
            json.dumps({**m, "outline_sha256": hashlib.sha256(text.encode()).hexdigest()})
        )
    for k, v in files.items():
        (raw / k.replace("_", ".")).write_text(v)
    return raw


def test_an_accepted_outline_with_its_pre_check(led: Ledger, tmp_path: Path) -> None:
    m = manifest(led, commit=False)
    raw = outline_raw(tmp_path, m)
    asked: list[str] = []

    def ask(p: str) -> Json:
        asked.append(p)
        return {"text": "STEP 1: FALSE - n = 0\n**STEP 2**: FINE", "usage": {"t": 1}, "seconds": 12.0}

    q = Queue()
    st: Json = {"final": {"outcome": "outline"}, "rounds": [{"model_min": 4.0}]}
    v5 = PA.after_run(spec(), {"slug": "ex", "theorem_name": "Ex.thm"}, raw, st, world(led, q), ask=ask)
    assert v5["holes"] == 2 and v5["precheck"]["order"] == [0] and v5["created"] == [f"{SKEL1}-h01"]
    saved = led.manifests(TRIAL, LEAF)[0]
    assert saved["precheck"]["steps"]["0"]["verdict"] == "false" and saved["plan"].startswith("## Goal")
    assert led.outline_runs(TRIAL, LEAF)[0]["model_min"] == 4.0
    assert json.loads((raw / "precheck.json").read_text())["answer"].startswith("STEP 1")
    assert "STEP 2:" in asked[0]


def test_a_repair_outline_keeps_the_running_tasks_on_the_steps_it_kept(led: Ledger, tmp_path: Path) -> None:
    m1 = manifest(led)
    m2 = {**manifest(led, gen=2, commit=False), "holes": [m1["holes"][0], row(2, 1)]}
    raw = outline_raw(tmp_path, m2)
    q = Queue([{"id": f"{SKEL1}-h01", "state": "leased"}, {"id": f"{SKEL1}-h02", "state": "queued"}])
    sp = spec(task=f"{TRIAL}-{LEAF}-s2", v5={"gen": 2, "repair": {"depth": 1, "from_gen": 1}})
    v5 = PA.after_run(sp, {"slug": "ex"}, raw, {"final": {"outcome": "outline"}, "rounds": []}, world(led, q))
    assert v5["cancelled"] == [f"{SKEL1}-h02"]
    saved = led.manifests(TRIAL, LEAF)[1]
    assert saved["kept_running"] == [m1["holes"][0]["key"]]
    assert v5["created"] == [f"{TRIAL}-{LEAF}-s2-h02"]
    assert PA.siblings_kept(world(led, None), sp, saved) == (set(), [])


def test_an_outline_task_without_an_outline(led: Ledger, tmp_path: Path) -> None:
    raw = outline_raw(tmp_path, None, check_json=json.dumps({"outcome": "refused", "refused": ["sorry"]}))
    q = Queue()
    st: Json = {"final": {"outcome": "refused", "scored": True}, "rounds": [{"round": 1, "outcome": "refused"}]}
    v5 = PA.after_run(spec(), {"slug": "ex"}, raw, st, world(led, q))
    assert v5["rejected"] == "refused" and v5["created"] == [f"{TRIAL}-{LEAF}-s2"]
    v = q.created[0]["spec"]["v5"]
    assert "never wrote its outline" in v["rejected"] and v["rejected_history"][0]["outcome"] == "refused"
    # the gateway consumed the round: a new outline, free of the plan's count once
    q2 = Queue()
    v5 = PA.after_run(spec(), {"slug": "ex"}, raw, {"final": {"outcome": "infra"}, "rounds": []}, world(led, q2))
    assert v5["rejected"] == "infra" and q2.created[0]["spec"]["free_gens"] == 1
    # our check could not judge the outline here: the leaf stops
    st3: Json = {"final": {"outcome": "check_error", "unscored": "check_error_env"}, "rounds": []}
    v5 = PA.after_run(spec(), {"slug": "ex"}, raw, st3, world(led, Queue()))
    assert v5["stopped"] == "env_check_error" and v5["created"] == []
    assert PA.not_written({"outcome": "refused", "detail": "sorry"})
    assert not PA.not_written({"outcome": "refused", "file": "neg", "refused": ["sorry"]})


GATE_CHECK: Json = {
    "outcome": "degenerate_outline",
    "detail": "step 1 restates the theorem",
    "gate": {"rule": "restates", "holes": [0]},
}
ROUND1: Json = {"round": 1, "outcome": "refused", "detail": "d"}
# an outline task's end without an accepted outline -> what its run record keeps as `refusal`
UNACCEPTED: list[tuple[Json, Json, Json]] = [
    (  # our check refused the file
        {"final": {"outcome": "refused", "scored": True}, "rounds": [ROUND1]},
        {"outcome": "refused", "detail": "`X.mk` is declared already"},
        {"detail": "`X.mk` is declared already", "rounds": [{"round": 1, "outcome": "refused", "text": "d"}]},
    ),
    (  # the file is still the seeded statement
        {"final": {"outcome": "refused", "scored": True}, "rounds": []},
        {"outcome": "refused", "refused": ["sorry"]},
        {"not_written": True},
    ),
    (  # an outline rule (the gate), after a round that hit its time cap
        {
            "final": {"outcome": "degenerate_outline", "scored": True},
            "rounds": [{"round": 1, "outcome": "degenerate_outline", "detail": "restates", "cap": "time"}],
        },
        GATE_CHECK,
        {
            "detail": "step 1 restates the theorem",
            "rule": "restates",
            "time_cap": True,
            "cap": "time",
            "rounds": [{"round": 1, "outcome": "degenerate_outline", "text": "restates"}],
        },
    ),
    (  # the size limits
        {"final": {"outcome": "inline_proof", "scored": True}, "rounds": []},
        {"outcome": "inline_proof", "detail": "13 holes", "shape": {"rule": "too_many_holes", "text": "13 holes"}},
        {"detail": "13 holes", "rule": "too_many_holes"},
    ),
    (  # it does not compile, and the salvaged text was no outline either
        {"final": {"outcome": "compile_error", "scored": True}, "rounds": []},
        {
            "outcome": "compile_error",
            "detail": "unknown identifier",
            "shape": {"rule": "inline_proof", "text": "feedback"},
            "salvage": {"refused": {"outcome": "degenerate_outline", "detail": "main gone", "rule": "main_replaced"}},
        },
        {"detail": "unknown identifier", "rule": "main_replaced", "salvage_detail": "main gone"},
    ),
    (  # a fix round that changed nothing
        {"final": {"outcome": "no-progress", "check_outcome": "compile_error", "scored": True}, "rounds": []},
        {"outcome": "compile_error", "detail": "unknown identifier"},
        {"check_outcome": "compile_error", "detail": "unknown identifier"},
    ),
    (  # a fix round that left the seeded statement as it was
        {"final": {"outcome": "no-progress", "check_outcome": "refused", "scored": True}, "rounds": []},
        {"outcome": "refused", "refused": ["sorry"]},
        {"check_outcome": "refused", "not_written": True},
    ),
    (  # the harness's wall-clock backstop cut the last round
        {"final": {"outcome": "refused", "scored": True}, "rounds": [{"round": 1, "cap": "awake ceiling"}]},
        {"outcome": "refused", "detail": "sorry; axiom"},
        {"detail": "sorry; axiom", "cap": "awake ceiling"},
    ),
    (  # the last round was not the model's
        {
            "final": {"outcome": "infra"},
            "rounds": [{"round": 1, "unscored": "infra", "unscored_why": "context_overflow"}],
        },
        {},
        {"round_unscored": "context_overflow"},
    ),
    (  # no file
        {"final": {"outcome": "no_solution", "scored": True}, "rounds": []},
        {"outcome": "no_solution", "detail": "no Solutions/ex.lean"},
        {"detail": "no Solutions/ex.lean"},
    ),
    (  # the gateway consumed the round: the check on disk is an earlier round's, so it is not read
        {"final": {"outcome": "infra"}, "rounds": []},
        {"outcome": "refused", "detail": "stale"},
        {},
    ),
    (  # our check could not judge the outline here
        {"final": {"outcome": "check_error", "unscored": "check_error_env"}, "rounds": []},
        {"outcome": "check_error", "detail": "no toolchain"},
        {"unscored": "check_error_env", "detail": "no toolchain"},
    ),
]


def _keeps_nothing(spec: ModelRun, raw: Path, st: Json) -> Json:
    return {}


def _objects(tmp_path: Path, name: str) -> dict[str, Json]:
    root = tmp_path / name
    return {str(f.relative_to(root)): json.loads(f.read_text()) for f in sorted(root.rglob("*.json"))}


@pytest.mark.parametrize(("st", "check", "why"), UNACCEPTED)
def test_an_unaccepted_outline_keeps_its_notes_and_why_and_decides_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, st: Json, check: Json, why: Json
) -> None:
    """The run record keeps the task's notes and why it ended unaccepted; the decision (the result, the tasks created,
    every other ledger object) is the one made without them."""
    raw = outline_raw(tmp_path, None, check_json=json.dumps(check))
    (raw / "NOTES.md").write_text("\n  The definition clashes with the preamble.  \n" + "x" * 5000)
    got: list[tuple[Json, list[Json]]] = []
    for name in ("with", "without"):
        monkeypatch.setattr(E, "now", lambda: "2000-01-01T00:01:00Z")
        if name == "without":
            monkeypatch.setattr(PA, "outline_kept", _keeps_nothing)
        q = Queue()
        v5 = PA.after_run(spec(), {"slug": "ex"}, raw, st, world(Ledger(DirStore(tmp_path / name), "env"), q))
        got.append((v5, q.created))
    assert got[0] == got[1]
    have, bare = _objects(tmp_path, "with"), _objects(tmp_path, "without")
    run = f"holes/leaves/{TRIAL}/{LEAF}/runs/{SKEL1}.json"
    kept = {k: have[run].pop(k) for k in RC.OUTLINE_KEPT if k in have[run]}
    assert have == bare and not bare[run]["accepted"]
    assert kept["notes"].startswith("The definition clashes") and len(kept["notes"]) == ST.SAID_MAX
    assert kept.get("refusal", {}) == why


def test_an_outline_run_record_keeps_notes_for_an_accepted_outline_and_stays_small(led: Ledger, tmp_path: Path) -> None:
    raw = outline_raw(tmp_path, manifest(led, commit=False))
    (raw / "NOTES.md").write_text("Cut at the induction step.")
    st: Json = {"final": {"outcome": "outline"}, "rounds": [{"model_min": 4.0, "cap": "time"}]}
    PA.after_run(spec(), {"slug": "ex", "theorem_name": "Ex.thm"}, raw, st, world(led, Queue()))
    (run,) = led.outline_runs(TRIAL, LEAF)
    assert run["accepted"] and run["notes"] == "Cut at the induction step." and "refusal" not in run
    # a task that proved the leaf itself keeps nothing: nothing follows it
    assert RC.outline_keep({"outcome": "proved"}, [], "notes", GATE_CHECK) == {}
    assert RC.outline_keep({"outcome": "refused"}, [], "  \n", {}) == {}
    # every text is capped, and only the last rounds are kept: the record stays a few kilobytes
    long = "é" * 9000
    rounds: list[Json] = [{"round": n, "outcome": "refused", "text": long, "gen": 1, "x": 1} for n in range(1, 10)]
    check = {**GATE_CHECK, "outcome": "refused", "detail": long, "gate": {"rule": long}, "file": "neg"}
    check["salvage"] = {"refused": {"detail": long}}
    keep = RC.outline_keep({"outcome": "refused", "scored": True}, [{"cap": "box"}], long, check, rounds, True)
    why = keep["refusal"]
    assert [r["round"] for r in why["rounds"]] == [4, 5, 6, 7, 8, 9] and set(why["rounds"][0]) == {
        "round",
        "outcome",
        "text",
    }
    assert len(why["detail"]) == len(why["salvage_detail"]) == len(why["rounds"][0]["text"]) == RC.REFUSAL_TEXT_MAX
    assert len(why["rule"]) == RC.REFUSAL_RULE_MAX and why["file"] == "neg" and why["time_cap"] and why["not_written"]
    rec = RC.record_outline_run(led, spec(task="big"), {"outcome": "refused"}, [], {**keep, "other": long})
    assert "other" not in rec and len(json.dumps(rec, ensure_ascii=False).encode()) < 32 << 10


def test_the_budget_reads_an_outline_run_with_or_without_what_it_keeps(led: Ledger) -> None:
    """A record from before the kept fields, one with them and one with fields of another shape count the same."""
    rec: Json = {"task": SKEL1, "gen": 1, "trial": TRIAL, "leaf": "N01", "outcome": "refused", "accepted": False}
    rec.update(model_min=7.5, at="2000-01-01T00:20:00Z")
    led.put_outline_run(TRIAL, LEAF, SKEL1, rec)
    before = B.leaf_events(spec(), led, LEAF)
    for kept in ({"notes": "n", "refusal": {"detail": "d", "rounds": [{"round": 1}]}}, {"notes": 3, "refusal": "x"}):
        led.put_outline_run(TRIAL, LEAF, SKEL1, {**rec, **kept})
        assert B.leaf_events(spec(), led, LEAF) == before and before[0]["min"] == 7.5


def test_an_outline_probe_keeps_its_manifest_and_makes_nothing(led: Ledger, tmp_path: Path) -> None:
    m = {**manifest(led, commit=False), "rejected": {"rule": "few_holes"}}
    raw = outline_raw(tmp_path, None)
    (raw / "outline" / "outline.json").write_text(
        json.dumps({**m, "outline_sha256": __import__("hashlib").sha256(OUTLINE.encode()).hexdigest()})
    )
    v5 = PA.after_run(spec(probe=True), {"slug": "ex"}, raw, {"final": {"outcome": "refused"}}, world(led, Queue()))
    assert v5["rejected"] == "few_holes" and v5["created"] == []


# ----------------------------------------------------------------------------- a hole closed before its task


def test_a_hole_closed_already_ends_at_its_start(led: Ledger, tmp_path: Path) -> None:
    m = manifest(led)
    key = m["holes"][0]["key"]
    sp = hole_spec(0)
    w = world(led, Queue())
    assert PA.closed_by(led, sp) is None and PA.closed_hole(sp, tmp_path / "c", "raw/c", w) is None
    led.put_proof(key, {"text": "p", "task": "other-task"})
    res = PA.closed_hole(sp, tmp_path / "c", "raw/c", w)
    assert res is not None and res["closed_by"] == "other-task" and res["score"]["v5"]["next"] == "wait"
    assert json.loads((tmp_path / "c" / "closed.json").read_text())["closed_by"] == "other-task"
    assert PA.closed_by_text("a b") == "a_b" and PA.closed_by_text("x" * 300) == "x" * 200


def test_who_closed_a_step() -> None:
    def by(p: Json, task: str = "me") -> str | None:
        class L:
            def proof(self, key: str) -> Json | None:
                return p

        return PA.closed_by(L(), {**hole_spec(0), "task": task})  # pyright: ignore[reportArgumentType] - a ledger's proof() only

    assert by({"by": "formalpedia:Nat.x"}) == "reuse:formalpedia:Nat.x"
    assert by({"reused_from": "ABCDEF0123456789"}) == "reuse:ledger:h-abcdef012345"
    with pytest.raises(ValueError, match="not hex"):
        by({"reused_from": "zz"})
    assert by({"task": "t9-x-s1", "by": "prepass:simp"}) == "t9-x-s1"
    assert by({"by": "prepass:simp"}) == "reuse_prepass:simp" or by({"by": "prepass:simp"}) == "reuse:prepass:simp"
    assert by({"text": "t"}) == "reuse:ledger" and by({"task": "me"}) is None


# ----------------------------------------------------------------------------- the pre-check


def test_the_pre_check_parses_one_line_per_step() -> None:
    text = "STEP 1: FINE\n- **STEP 2:** DOUBTFUL — maybe\nSTEP 2: FALSE: n = 0\nSTEP 9: FALSE\nSTEP 3 fine"
    got = P.parse(text, [0, 1, 2])
    assert got == {"0": {"verdict": "fine", "why": ""}, "1": {"verdict": "false", "why": "n = 0"}}
    assert P.parse(None, [0]) == {}
    m: Json = {"holes": [row(1, 0)], "outline": "x"}
    assert P.precheck(scaffold.load("v22"), {}, m, lambda p: {}) is None
    m2: Json = {"holes": [row(1, 0), row(1, 1)], "outline": "y" * (P.OUTLINE_MAX + 10) + "\nz"}
    got2 = P.precheck(scaffold.load("v22"), {}, m2, lambda p: {"error": "URLError", "seconds": 1})
    assert got2 is not None and got2[0]["error"] == "URLError" and got2[0]["judged"] == 0


def test_the_pre_check_call_never_sends_the_key_on_a_redirect(tmp_path: Path) -> None:
    import io
    import urllib.error
    import urllib.request

    key = tmp_path / "key"
    key.write_text("sk-test\n")
    seen: list[urllib.request.Request] = []

    def opener(req: urllib.request.Request, timeout: float) -> io.BytesIO:
        seen.append(req)
        body = {"choices": [{"message": {"content": "STEP 1: FINE"}}], "usage": {"n": 1}}
        return io.BytesIO(json.dumps(body).encode())

    cfg = scaffold.load("v22").step_precheck
    ask = P.ask_gateway("http://gw/v1/", key, "m", cfg, {"X-Project": "p"}, opener, clock=lambda: 0.0)
    a = ask("hello")
    assert a == {"text": "STEP 1: FINE", "usage": {"n": 1}, "seconds": 0.0}
    req = seen[0]
    assert req.full_url == "http://gw/v1/chat/completions"
    assert req.unredirected_hdrs["Authorization"] == "Bearer sk-test" and "Authorization" not in req.headers
    assert json.loads(req.data or b"{}")["thinking_budget_tokens"] == cfg.thinking  # pyright: ignore[reportArgumentType]

    def down(req: urllib.request.Request, timeout: float) -> io.BytesIO:
        raise urllib.error.URLError("no")

    assert P.ask_gateway("http://gw", None, "m", cfg, {}, down, clock=lambda: 0.0)("x")["error"] == "URLError"


# ----------------------------------------------------------------------------- the explanation


def test_the_explanation_keeps_the_mathematics_only() -> None:
    plan = (
        "Intro text.\n\n# Goal\nProve the bound. The outline has 3 holes; it is classical.\n\n"
        "## Method\n1. Use `Nat.le_of_lt` here.\n2. This step fits the budget.\n\n## Risks\nNone.\n\n"
        "Target: the main inequality.\n"
    )
    fp: Json = {"imports": [{"module": "Theorems.Thm_A", "name": "A.b", "author": "x"}]}
    text = X.explanation(plan, OUTLINE, "import Theorems.Thm_A\n", fp, "t9", "v22")
    assert "Prove the bound. it is classical." in text and "holes" not in text
    assert "Use `Nat.le_of_lt` here." in text and "budget" not in text and "Risks" not in text
    assert "Lemmas, each proved in Lean: `s1`, `s2`." in text and "Uses `A.b` by x." in text
    assert X.plan_text(None) == "" and X.lemma_names(None) == []
    commented = "import Theorems.Thm_A /- the bound -/\n-- import Theorems.Thm_B\n"
    assert [i["name"] for i in X.imports_of(commented, fp)] == ["A.b"]  # as the submit step reads the imports
    assert X.footer("t9", "v22", [{"name": "N"}]).endswith("Uses `N`.")


# ----------------------------------------------------------------------------- the leaf's seeds and platform pins


def test_a_new_outline_is_offered_what_the_earlier_ones_found(led: Ledger) -> None:
    manifest(led)
    end_hole(led, 0, "proved", proof="p")
    RC.record_hole(led, hole_spec(1), {"outcome": "refused"}, None, {}, [], notes_text="Needs n > 0.")
    s2 = spec(task=f"{TRIAL}-{LEAF}-s2", v5={"gen": 2, "repair": {"depth": 1, "from_gen": 1, "holes": [1]}})
    f = SD.outline_fields(s2, led)
    assert f["seed_text"] == OUTLINE and f["v13_repair"]["from_task"] == SKEL1
    assert [x["sig"] for x in f["v13_offered"]["proved"]] == [SIGS[0]]
    assert SD.outline_fields(spec(), led) == {}
    with pytest.raises(SD.SeedMissing):
        SD.rest_fields(spec("rest", 3, f"{TRIAL}-{LEAF}-s3-rest", v5={"key": "k"}), led)
    assert SD.hole_pins({}, {"platform_imports": [{"module": "Theorems.Thm_A"}]}) == {
        "platform_imports": [{"module": "Theorems.Thm_A"}]
    }
    assert SD.hole_pins({"platform_imports": [1]}, {"platform_imports": [2]}) == {}


def test_the_assembly_keeps_a_pinned_import() -> None:
    text = "import Mathlib\nimport Theorems.Thm_A\nimport Theorems.Thm_B\n\ntheorem solution : True := trivial\n"
    out, dropped = A.drop_unlisted_imports(text, None, {"Theorems.Thm_A"})
    assert "Thm_A" in out and dropped == ["Theorems.Thm_B"]
    assert A.pinned_modules({"platform_imports": [{"module": "Theorems.Thm_A"}]}) == {"Theorems.Thm_A"}
    assert A.pinned_modules(None) == set()


# ----------------------------------------------------------------------------- the gateway stages


def test_creating_and_cancelling_through_the_gateway(led: Ledger) -> None:
    class Flaky(Queue):
        def create(self, task: Json) -> tuple[int, Any]:
            if task["id"].endswith("h01"):
                raise OSError("down")
            return (409, "nope") if task["id"].endswith("h02") else super().create(task)

        def call(self, method: str, path: str = "", body: Json | None = None) -> tuple[int, Any]:
            return 400, {}

    q = Flaky([{"id": f"{SKEL1}-h03", "state": "queued"}, {"id": f"{TRIAL}-{LEAF}-s2", "state": "queued"}])
    w = world(led, q)
    made = PA.create_tasks(w, [{"id": f"{SKEL1}-h01"}, {"id": f"{SKEL1}-h02"}, {"id": f"{SKEL1}-h03"}])
    assert made == [f"{SKEL1}-h03"]
    assert PA.cancel_stale(w, spec(task="other"), 1) == [f"{SKEL1}-h03"] and q.cancelled == [f"{SKEL1}-h03"]
    assert PA.create_tasks(world(led, None), [{"id": "x"}]) == []
    assert PA.cancel_stale(world(led, Queue(fail=True)), spec(), 1) == []


def test_what_a_session_said(tmp_path: Path) -> None:
    ev = [
        {"part": {"type": "text", "text": "Trying induction."}},
        {"properties": {"part": {"type": "text", "text": "The statement is false for n = 0."}}},
        "not json",
        {"part": {"type": "text", "text": "Giving up."}},
    ]
    (tmp_path / "events.jsonl").write_text("\n".join(json.dumps(e) if isinstance(e, dict) else e for e in ev))
    said = PA.said_from_events(tmp_path) or ""
    assert "called the step false: The statement is false" in said and said.endswith("Giving up.")
    assert PA.said_from_events(tmp_path / "none") is None
    (tmp_path / "NOTES.md").write_text("n" * (PA.NOTES_MAX + 5))
    assert len(PA.notes_head(tmp_path) or "") == PA.NOTES_MAX
    rows = PA.rejected_rows({"rounds": [{"round": 1, "outcome": "refused", "detail": "x"}] * 2}, 2, None)
    assert rows == [{"gen": 2, "round": 1, "outcome": "refused", "text": "x"}]
    assert PA.rejected_rows({"final": {}}, 1, "why")[0]["text"] == "why"
    (tmp_path / "check.log").write_text("error: Solutions/Sol_ex.lean:1:1: x\n")
    assert PA.rest_left(tmp_path, "namespace B01\nsorry\nend B01\nsorry\n", {"v5_blocks": ["B01"]}) == 2
    assert PA.rest_left(tmp_path / "none", None, {}) is None
    assert RC.error_count(None) is None


# ----------------------------------------------------------------------------- the stages, end to end


def model_raw(tmp_path: Path, name: str, **files: str) -> Path:
    raw = tmp_path / name
    raw.mkdir()
    for k, v in files.items():
        (raw / k.replace("__", ".")).write_text(v)
    return raw


def test_a_hole_task_end_records_its_try_and_decides(led: Ledger, tmp_path: Path) -> None:
    manifest(led, n=2)
    q = Queue([{"id": f"{SKEL1}-h01", "state": "queued"}])
    w = world(led, q)
    raw = model_raw(tmp_path, "h2", solution__lean="theorem solution := rfl", check__json='{"outcome": "proved"}')
    v5 = PA.after_run(hole_spec(1), {"slug": "ex"}, raw, {"final": {"outcome": "proved"}, "rounds": []}, w)
    assert v5["failure"] is None and v5["next"] == "start" and v5["created"] == [f"{SKEL1}-h01"]
    assert (led.proof(row(1, 1)["key"]) or {})["text"] == "theorem solution := rfl"
    assert led.attempts(row(1, 1)["key"])[0]["release"] == "abc"
    # step 1 refused, no NOTES.md: its session's words are kept, and the outline is done for
    ev = json.dumps({"part": {"type": "text", "text": "I cannot."}})
    raw1 = model_raw(tmp_path, "h1", events__jsonl=ev)
    v5 = PA.after_run(hole_spec(0), {"slug": "ex"}, raw1, {"final": {"outcome": "refused"}, "rounds": []}, w)
    assert v5["failure"] == "sorry" and v5["next"] == "retry"  # almost done: one more try
    assert "I cannot." in led.attempts(row(1, 0)["key"])[0]["said_session"]
    assert "cancelled" not in v5 and q.created[-1]["id"] == f"{SKEL1}-h01-a2"


def test_a_hole_task_that_ends_the_leaf_cancels_the_outlines_tasks(led: Ledger, tmp_path: Path) -> None:
    manifest(led, n=2, gen=1)
    manifest(led, n=2, gen=2)
    manifest(led, n=2, gen=3)
    s3 = f"{TRIAL}-{LEAF}-s3"
    q = Queue([{"id": f"{s3}-h01", "state": "leased"}, {"id": f"{s3}-h02", "state": "queued"}])
    sp = cast(ModelRun, {**hole_spec(1, gen=3), "repair_depth": 2})
    raw = model_raw(tmp_path, "h", solution_neg__lean="theorem solution_neg := by decide")
    v5 = PA.after_run(sp, {"slug": "ex"}, raw, {"final": {"outcome": "disproved"}, "rounds": []}, world(led, q))
    assert v5["failure"] == "false" and v5["next"] == "done"
    assert v5["cancelled"] == [f"{TRIAL}-{LEAF}-s3-h01"]


def test_an_outline_task_that_disproves_the_leaf_writes_its_explanation(led: Ledger, tmp_path: Path) -> None:
    raw = model_raw(tmp_path, "s", solution_neg__lean="theorem solution_neg : ¬ True := by simp\n")
    (raw / "PLAN.md").write_text("## Goal\nProve it by induction.\n\n## Method\nInduct on n.\n")
    (raw / "NOTES.md").write_text("FALSE: the bound fails at the first value\nCOUNTEREXAMPLE: n = 0 gives 1 > 0\n")
    (raw / "check.json").write_text(json.dumps({"outcome": "disproved", "file": "neg"}))
    v5 = PA.after_run(
        spec(), {"slug": "ex"}, raw, {"final": {"outcome": "disproved"}, "rounds": []}, world(led, Queue())
    )
    assert v5["result"] == "disproved" and v5["next"] == "done"
    text = (raw / "explanation.md").read_text()
    assert text.startswith(X.DISPROOF_LEAD) and "Counterexample: n = 0 gives 1 > 0" in text and "Disproof by" in text
    assert "induct" not in text.lower()  # never the proof plan


def test_a_disproof_without_a_reason_gets_no_explanation(led: Ledger, tmp_path: Path) -> None:
    raw = model_raw(tmp_path, "s", solution_neg__lean="theorem solution_neg : ¬ True := by simp\n")
    (raw / "PLAN.md").write_text("## Goal\nThe statement is false.\n\n## Method\nTake n = 0 and check it.\n")
    (raw / "check.json").write_text(json.dumps({"outcome": "disproved", "file": "neg"}))
    v5 = PA.after_run(
        spec(), {"slug": "ex"}, raw, {"final": {"outcome": "disproved"}, "rounds": []}, world(led, Queue())
    )
    assert v5["result"] == "disproved" and not (raw / "explanation.md").exists()


def test_an_in_place_task_end(led: Ledger, tmp_path: Path) -> None:
    rows = [row(1, 0), {"index": 1, "kind": "inplace", "status": "open"}]
    m = manifest(led, holes=rows)
    q = Queue()
    w = world(led, q)
    raw = model_raw(tmp_path, "r1", solution__lean="x", check__log="error: Solutions/Sol_ex.lean:1:1: e\n")
    st: Json = {"final": {"outcome": "check_error"}, "rounds": [{"model_min": 2.0}]}
    v5 = PA.after_run(rest_spec(m), {"slug": "ex"}, raw, st, w)
    assert v5["next"] == "rest" and v5["created"] == [f"{SKEL1}-rest-a2"]
    a = led.attempts(A.rest_key(m))[0]
    assert a["free_retry"] and a["kept"]["files"] == {"solution.lean": "x"}
    raw2 = model_raw(tmp_path, "r2", solution__lean="y", check__log="$ lake\nerror: Solutions/Sol_ex.lean:1:1: e\n")
    st2: Json = {"final": {"outcome": "compile_error"}}
    v5 = PA.after_run(rest_spec(m, att=2), {"slug": "ex", "v5_blocks": []}, raw2, st2, w)
    last = next(a for a in led.attempts(A.rest_key(m)) if a["task"].endswith("-a2"))
    assert last["errors"].startswith("error:") and last["left"] == 1 and last["last_text"] == "y"
    assert v5["next"] == "rest" and v5["created"][-1] == f"{SKEL1}-rest-a3"  # the free retry does not count


def test_an_outline_extracted_at_the_end_when_its_round_left_no_manifest(led: Ledger, tmp_path: Path) -> None:
    m = manifest(led, commit=False)

    def extract(sp: Any, lf: Json, text: str, out: Path) -> Json:
        return m

    raw = outline_raw(tmp_path, None)
    sp = spec(case_cap={"gpu_h": 1.0})

    def none_free(sp: Any) -> Json:
        return {"free": 0, "queued": 0}

    def ask(p: str) -> Json:
        return {"text": "STEP 2: DOUBTFUL", "seconds": 30.0}

    w = dataclasses.replace(world(led, Queue()), extract=extract, capacity=none_free)
    v5 = PA.after_run(sp, {"slug": "ex"}, raw, {"final": {"outcome": "outline"}, "rounds": []}, w, ask=ask)
    assert v5["created"] == [f"{SKEL1}-h02"] and v5["capacity"] == {"free": 0, "queued": 0}
    assert v5["reserve"]["allotted"][0]["task"] == f"{SKEL1}-h02"
    assert led.manifests(TRIAL, LEAF)[0]["plan"].startswith("## Goal")
    assert any(r["outcome"] == "precheck" and r["model_min"] == 0.5 for r in led.outline_runs(TRIAL, LEAF))

    # a refused extraction is never committed
    def refused(sp: Any, lf: Json, text: str, out: Path) -> Json:
        return {**m, "rejected": {"rule": "few"}}

    led2 = Ledger(DirStore(tmp_path / "b2"), "env")
    w2 = dataclasses.replace(w, extract=refused, led=led2)
    v5 = PA.after_run(spec(), {"slug": "ex"}, raw, {"final": {"outcome": "outline"}}, w2, ask=ask)
    assert led2.manifests(TRIAL, LEAF) == [] and v5["holes"] == 2


def test_the_stages_leave_other_roles_alone(led: Ledger, tmp_path: Path) -> None:
    w = world(led, None)
    v5 = PA.after_run(spec("asm", task=f"{SKEL1}-asm"), {}, tmp_path, {"final": {}}, w)
    assert v5 == {"role": "asm", "gen": 1, "created": []}
    assert PA.assemble(spec("asm", gen=5), {}, tmp_path, w)["outcome"] == "no_manifest"


def test_a_reuse_at_the_start_of_a_hole_task(led: Ledger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    m = manifest(led)
    r = m["holes"][0]
    led.put_statement(r["key"], {"sig_key": "sig0", "leaf": r["leaf"]})
    w = world(led, Queue())
    assert PA.reuse_at_start(w, hole_spec(0), tmp_path) is None  # no other context has the statement
    led.put_statement("ffff" + "0" * 12, {"sig_key": "sig0"})

    def boom(*a: Any) -> bool:
        raise RuntimeError("lean")

    monkeypatch.setattr(E, "reuse", boom)
    assert PA.reuse_at_start(w, hole_spec(0), tmp_path) is None

    def ok(hl: Json, led_: Ledger, ops_: E.Ops, out: Path, task: str) -> bool:
        led_.put_proof(r["key"], {"text": "p", "task": task, "reused_from": "ffff" + "0" * 12})
        return True

    monkeypatch.setattr(E, "reuse", ok)
    res = PA.closed_hole({**hole_spec(0), "hole_leaf": r["leaf"]}, tmp_path / "c", "raw/c", w)
    assert res is not None and res["closed_by"] == "reuse:ledger:h-ffff00000000"


def test_steps_the_reserve_deferred_start_once_nothing_is_left_to_wait_for(led: Ledger) -> None:
    plain = OUTLINE.replace("-- riskiest\n", "")
    m = manifest(led, n=3, outline=plain)
    sp = spec(case_cap={"gpu_h": 5.0}, reserve={"live": [], "reserved_min": 0})
    st = ST.statuses(led, sp, m)
    d = D.resume_deferred(sp, m, st, led, {"next": "wait", "holes": []})
    assert d["next"] == "start" and d["deferred"] == [0, 1, 2]
    live = {"live": [{"id": f"{SKEL1}-h01"}], "reserved_min": 10}
    d = D.resume_deferred({**sp, "reserve": live}, m, st, led, {"next": "wait", "holes": []})
    assert d["holes"] == [1, 2]
    attempt(led, row(1, 0)["key"], "x", outcome="timeout", failure="timeout")
    st = ST.statuses(led, sp, m)
    d = D.resume_deferred(sp, m, st, led, {"next": "retry", "holes": [0]})
    assert d["holes"] == [0, 1, 2] and d["deferred"] == [1, 2]
    assert D.resume_deferred(spec(), m, st, led, {"next": "wait"}) == {"next": "wait"}
    # the in-place task deferred too
    rows: list[Json] = [row(2, 0), {"index": 1, "kind": "inplace", "status": "open"}]
    m2 = manifest(led, gen=2, holes=rows, outline=plain, base="b2")
    attempt(led, rows[0]["key"], "y", outcome="timeout", failure="timeout")
    st2 = ST.statuses(led, sp, m2)
    d = D.resume_deferred(sp, m2, st2, led, {"next": "wait", "holes": []})
    assert d == {"next": "rest", "holes": [], "deferred": ["rest"]}
    d, tasks = D.advance(sp, led, 4, record)
    assert d is not None and ids(tasks) == [f"{TRIAL}-{LEAF}-s2-h01-a2", f"{TRIAL}-{LEAF}-s2-rest"]


def test_almost_done_needs_few_gaps_and_no_false_step(led: Ledger) -> None:
    m = manifest(led, n=3, outline=OUTLINE.replace("-- riskiest\n", ""))
    sp = spec()
    for i in (0, 1):
        attempt(led, row(1, i)["key"], f"f{i}", outcome="timeout", failure="timeout")
    st = ST.statuses(led, sp, m)
    assert D.almost_done(sp, m, st, "none", led) is None  # 2 gaps, 0 solved
    led.put_proof(row(1, 2)["key"], {"text": "p", "task": "z"})
    st = ST.statuses(led, sp, m)
    assert D.almost_done(sp, m, st, "none", led) is None  # 2 gaps, 1 solved
    attempt(led, row(1, 1)["key"], "f9", outcome="disproved", failure="false")
    st = ST.statuses(led, sp, m)
    assert D.almost_done(sp, m, st, "none", led) is None
    assert D.send_back(sp, m, 9, None) is None and D.send_back({**sp, "repair_gens": 2}, m, 0, None) is None
    back = D.send_back(sp, m, 0, "why")
    assert back is not None and back["restate"] == {"index": 0, "said": "why"}


# ----------------------------------------------------------------------------- the review's cases


def test_a_create_the_gateway_cannot_take_now_is_tried_again(led: Ledger, tmp_path: Path) -> None:
    class Busy(Queue):
        def __init__(self, fails: dict[str, list[int | None]]) -> None:
            super().__init__()
            self.fails, self.tries = fails, list[str]()

        def create(self, task: Json) -> tuple[int, Any]:
            self.tries.append(task["id"])
            left = self.fails.get(task["id"]) or []
            if left:
                code = left.pop(0)
                if code is None:
                    raise OSError("down")
                return code, "busy"
            return super().create(task)

    SLEPT.clear()
    q = Busy({"a": [None, 503], "b": [400], "c": [429] * 9})
    made = PA.create_tasks(world(led, q), [{"id": "a"}, {"id": "b"}, {"id": "c"}])
    assert made == ["a"] and q.tries.count("a") == 3 and q.tries.count("b") == 1  # a refusal is final
    assert q.tries.count("c") == len(PA.CREATE_WAITS_S) + 1 and [10.0, 30.0, *PA.CREATE_WAITS_S] == SLEPT
    # the decision's task never landed: the task's record names it
    manifest(led, n=2)
    q2 = Busy({f"{SKEL1}-h01": [None] * 9})
    raw = model_raw(tmp_path, "h2", solution__lean="theorem solution := rfl", check__json='{"outcome": "proved"}')
    v5 = PA.after_run(hole_spec(1), {"slug": "ex"}, raw, {"final": {"outcome": "proved"}, "rounds": []}, world(led, q2))
    assert v5["created"] == [] and v5["create_failed"] == [f"{SKEL1}-h01"]
    assert PA.created_fields(world(led, None), [{"id": "x"}]) == {"created": []}


def test_the_reserve_reads_the_lists_so_no_sibling_falls_between_them(led: Ledger) -> None:
    class Moving(Queue):
        """The sibling is leased at the first read and gives its lease back right after it."""

        def __init__(self) -> None:
            super().__init__([{"id": f"{SKEL1}-h01", "state": "leased", "role": "hole", "spec": hole_spec(0)}])

        def list(self, state: str = "", kind: str = "", exported: str = "") -> tuple[int, Any]:
            got = super().list(state)
            self.rows[0]["state"] = "queued"
            return got

    manifest(led)
    sp = spec(case_cap={"gpu_h": 1.0})
    live = B.live_siblings(Moving(), sp, lambda s: None)
    assert live is not None and [r["id"] for r in live] == [f"{SKEL1}-h01"]


def test_a_resumed_outline_follows_the_manifest_the_ledger_holds(led: Ledger) -> None:
    first = RC.commit_outline(led, {**manifest(led, commit=False), "precheck": {"order": [0]}}, spec())
    again = RC.commit_outline(led, {**manifest(led, commit=False), "precheck": {"order": [1]}}, spec())
    assert again == first and again["precheck"]["order"] == [0]
    assert (led.manifests(TRIAL, LEAF)[0]["precheck"] or {})["order"] == [0]


def test_a_leaf_result_cancels_a_newer_outline_and_an_outline_after_it_starts_nothing(
    led: Ledger, tmp_path: Path
) -> None:
    rows = [row(1, 0), {"index": 1, "kind": "inplace", "status": "open"}]
    m = manifest(led, holes=rows)
    s2 = f"{TRIAL}-{LEAF}-s2"
    raw = model_raw(tmp_path, "r", solution__lean="theorem solution : True := trivial", check__json="{}")
    q = Queue([{"id": s2, "state": "leased"}, {"id": f"{TRIAL}-{LEAF}-s3", "state": "queued"}])
    v5 = PA.after_run(rest_spec(m), {"slug": "ex"}, raw, {"final": {"outcome": "proved"}, "rounds": []}, world(led, q))
    assert v5["result"] == "proved" and v5["cancelled"] == [s2]  # the newest manifest is gen 1: up to outline 2
    # the repair outline ends anyway (its cancel came late): it starts nothing
    m2 = manifest(led, gen=2, commit=False)
    sp2 = spec(task=s2, v5={"gen": 2})
    st: Json = {"final": {"outcome": "outline"}, "rounds": []}
    q2 = Queue()
    v5 = PA.after_run(sp2, {"slug": "ex"}, outline_raw(tmp_path, m2), st, world(led, q2))
    assert v5["next"] == "done" and v5["end"] == "proved" and q2.created == [] and v5["created"] == []


def test_the_in_place_free_retry_once_and_never_after_the_end(
    led: Ledger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [row(1, 0), {"index": 1, "kind": "inplace", "status": "open"}]
    m = manifest(led, holes=rows)
    raw = model_raw(tmp_path, "r", solution__lean="x")
    st: Json = {"final": {"outcome": "check_error"}, "rounds": []}

    def asks_the_retry(sp: Json, led_: Ledger, order: int, rec: TK.TaskRecord, *_: Any) -> tuple[Json, list[Json]]:
        return {"next": "rest"}, TK.rest_retry(rest_spec(m), led_, order, rec)

    # the decision asked for the same retry: it is made (and funded) once
    monkeypatch.setattr(D, "advance", asks_the_retry)
    q = Queue()
    v5 = PA.after_run(rest_spec(m), {"slug": "ex"}, raw, st, world(led, q))
    assert v5["next"] == "rest" and ids(q.created) == [f"{SKEL1}-rest-a2"]

    # the decision ended the leaf: no retry, and the outline's open tasks go
    def ends_the_leaf(sp: Json, led_: Ledger, order: int, rec: TK.TaskRecord, *_: Any) -> tuple[Json, list[Json]]:
        return {"next": "done", "gen": 1}, []

    monkeypatch.setattr(D, "advance", ends_the_leaf)
    q2 = Queue([{"id": f"{SKEL1}-h01", "state": "queued"}])
    raw2 = model_raw(tmp_path, "r2", solution__lean="x")
    v5 = PA.after_run(rest_spec(m), {"slug": "ex"}, raw2, st, world(led, q2))
    assert v5["next"] == "done" and q2.created == [] and v5["cancelled"] == [f"{SKEL1}-h01"]


# ----------------------------------------------------------------------------- a step's ledger snapshot


class Counted(DirStore):
    """A folder store that counts its reads."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.reads: list[str] = []

    def get(self, key: str) -> bytes:
        self.reads.append("get")
        return super().get(key)

    def get_or_none(self, key: str) -> bytes | None:
        self.reads.append("get")
        return super().get_or_none(key)

    def list(self, prefix: str) -> list[str]:
        self.reads.append("list")
        return super().list(prefix)


def test_a_decision_reads_each_ledger_object_once(tmp_path: Path) -> None:
    st = Counted(tmp_path / "bucket")
    led = Ledger(st, "env")
    m = manifest(led, n=3)
    keys = [r["key"] for r in m["holes"]]
    end_hole(led, 0, "proved", proof="theorem solution := rfl")
    attempt(led, keys[1], "a1", outcome="check_error", failure="infra", free_retry=True)
    attempt(led, keys[1], "a2", outcome="refused", failure="sorry")
    attempt(led, keys[2], "a3", outcome="check_error", failure="infra", free_retry=True)
    st.reads.clear()
    plain = D.advance(spec(), led, 4, record)
    direct = len(st.reads)
    st.reads.clear()
    snap = led.snapshot()
    assert D.advance(spec(), snap, 4, record) == plain and plain[0] is not None
    once = len(st.reads)
    # once: the leaf folder's listing, its manifest, its result and its runs' listing; per step its proof, its
    # tries' listing and each try (3 + 3 + 4); the in-place key's tries' listing. Without the snapshot each call site
    # reads its own (and before `get_or_none`, a listing came before each of those reads: 52)
    assert (direct, once) == (50, 15)
    st.reads.clear()
    assert D.advance(spec(), snap, 4, record) == plain and st.reads == []  # the same step deciding again: no read


def primed(monkeypatch: pytest.MonkeyPatch, events: list[str]) -> None:
    """Every step's snapshot has read the leaf's result and its steps' proofs before the step begins, and each
    `forget` is noted in `events`."""
    step_world, forget = PA.step_world, HL.Snapshot.forget

    def early(w: PA.World, spec: ST.Spec) -> PA.World:
        w2 = step_world(w, spec)
        w2.led.result(TRIAL, LEAF)
        for i in range(2):
            w2.led.proof(row(1, i)["key"])
        return w2

    def noted(self: HL.Snapshot) -> None:
        events.append("forget")
        forget(self)

    monkeypatch.setattr(PA, "step_world", early)
    monkeypatch.setattr(HL.Snapshot, "forget", noted)


def test_the_reserve_reads_the_ledger_again_after_the_gateway_listing(led: Ledger) -> None:
    """A sibling that records its try and ends while the gateway is listed is in no listing: its minutes are read
    from the store after the listing, not from what the step's snapshot held before it."""
    manifest(led)
    sp = spec(case_cap={"gpu_h": 1.0})
    snap = led.snapshot()
    key = str(row(1, 0)["key"])
    assert snap.attempts(key) == []  # the step read the step's tries before the listing

    class Ending(Queue):
        def list(self, state: str = "", kind: str = "", exported: str = "") -> tuple[int, Any]:
            led.add_attempt(key, f"{SKEL1}-h01", {"task": f"{SKEL1}-h01", "outcome": "failed"})
            return super().list(state, kind, exported)

    _, state = PA.with_reserve(world(snap, Ending()), sp)
    assert state == "ok" and [a["task"] for a in snap.attempts(key)] == [f"{SKEL1}-h01"]


def test_a_step_sees_what_the_extraction_wrote(led: Ledger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    m = manifest(led, commit=False)
    raw = outline_raw(tmp_path, None)

    def extract(sp: Any, lf: Json, text: str, out: Path) -> Json:
        for r in m["holes"]:  # the pre-pass closes both steps, in the ledger itself
            led.put_proof(r["key"], {"text": "t", "task": SKEL1, "by": "prepass:simp"})
        return m

    primed(monkeypatch, [])
    q = Queue()
    w = dataclasses.replace(world(led, q), extract=extract)
    v5 = PA.after_run(spec(), {"slug": "ex"}, raw, {"final": {"outcome": "outline"}, "rounds": []}, w)
    assert v5["created"] == [f"{SKEL1}-asm"]  # not the steps' tasks: their proofs are read after the extraction


def test_a_step_sees_a_result_made_during_its_pre_check(
    led: Ledger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = outline_raw(tmp_path, manifest(led, commit=False))

    def ask(p: str) -> Json:  # another task proves the leaf while the model answers
        led.put_result(TRIAL, LEAF, {"outcome": "proved", "task": "other"})
        return {"text": "STEP 1: FINE\nSTEP 2: FINE", "usage": {}, "seconds": 60.0}

    primed(monkeypatch, [])
    q = Queue()
    st: Json = {"final": {"outcome": "outline"}, "rounds": []}
    v5 = PA.after_run(spec(), {"slug": "ex"}, raw, st, world(led, q), ask=ask)
    assert (v5["next"], v5["end"], v5["by"]) == ("done", "proved", "other") and q.created == []


def test_a_step_forgets_after_each_wait(led: Ledger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    primed(monkeypatch, events)

    class Slow(Checks):
        def __call__(
            self, lf: Json, text: str, out: Path, timeout: int | None = None, cpu_s: int | None = None
        ) -> Json:
            events.append("lean")
            return super().__call__(lf, text, out, timeout, cpu_s)

    class Busy(Queue):
        def create(self, task: Json) -> tuple[int, Any]:
            if "create" not in events:
                events.append("create")
                return 503, "busy"
            return super().create(task)

    def wait(s: float) -> None:
        events.append("wait")

    m = manifest(led)
    prove_all(led, m)
    w = dataclasses.replace(world(led, Busy(), Slow("compile_error")), sleep=wait)
    r = PA.assemble(spec("asm", 1, f"{SKEL1}-asm", v5={"attempt": 1}), {"slug": "ex"}, tmp_path / "raw", w)
    assert r["next"] is not None and r["next"]["created"] == [f"{SKEL1}-rest"]
    assert events == ["lean", "forget", "create", "wait", "forget"]

    def reuse(hl: Json, led_: Ledger, ops_: E.Ops, out: Path, task: str) -> bool:
        events.append("lean")
        return False

    events.clear()
    monkeypatch.setattr(E, "reuse", reuse)
    led2 = Ledger(DirStore(tmp_path / "b2"), "env")
    r0 = manifest(led2)["holes"][0]
    led2.put_statement(r0["key"], {"sig_key": "sig0", "leaf": r0["leaf"]})
    led2.put_statement("ffff" + "0" * 12, {"sig_key": "sig0"})
    assert PA.closed_hole({**hole_spec(0), "hole_leaf": r0["leaf"]}, tmp_path / "c", "raw/c", world(led2)) is None
    assert events == ["lean", "forget"]
