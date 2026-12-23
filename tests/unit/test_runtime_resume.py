# SPDX-License-Identifier: Apache-2.0
"""v24's resume from the ledger (`holes/resume.py`) on small invented ledgers: which earlier outline a retried leaf
starts from, its checks (statement, environment), the three modes (adopt, repair, fresh), the outline adopted without
a model (its extraction again, its tasks, its result, a fallback), the record it leaves (the manifest's `resume`, the
rule line), a failed try's Lean errors kept for the next trial, and v22 unchanged by any of it. Each test runs under
every running scaffold that resumes (`RESUMING`)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest

from prove2me_agent.runtime import leaf as LF
from prove2me_agent.runtime import scaffold
from prove2me_agent.runtime.holes import after as PA
from prove2me_agent.runtime.holes import budget as B
from prove2me_agent.runtime.holes import extract as E
from prove2me_agent.runtime.holes import record as RC
from prove2me_agent.runtime.holes import resume as RS
from prove2me_agent.runtime.holes import rules as RL
from prove2me_agent.runtime.holes import seed as SD
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger
from prove2me_agent.runtime.spec_types import ModelRun

Json = dict[str, Any]
LEAF = "p2m-abc123"
OLD, NEW = "t8", "t9"
RESUMING = ["v27"]  # the resuming scaffold the tests below run under (`resuming`: each running one that resumes)
SIGS = ("(n : ℕ) : n + 0 = n", "(n : ℕ) : 0 + n = n", "(n : ℕ) : n * 1 = n")
OUTLINE = (
    "import Mathlib\n\ntheorem s1 (n : ℕ) : n + 0 = n := by\n  sorry\n\n"
    "theorem s2 (n : ℕ) : 0 + n = n := by\n  sorry\n\n"
    "theorem solution (n : ℕ) : n + 0 = 0 + n := by\n  rw [s1, s2]\n"
)
STATEMENT: Json = {
    "formal_statement": "theorem thm (n : ℕ) : n + 0 = 0 + n",
    "preamble": "import Mathlib",
    "closure": [],
}


@pytest.fixture(autouse=True, params=[n for n in scaffold.SCAFFOLDS if scaffold.load(n).resume is not None])
def resuming(request: pytest.FixtureRequest) -> None:
    RESUMING[0] = str(request.param)


def spec_(trial: str = NEW, sc: str = "", gen: int = 1, role: str = "skeleton", **kw: Any) -> ModelRun:
    sc = sc or RESUMING[0]
    task = f"{trial}-{LEAF}-s{gen}"
    v5: Json = {"role": role, "gen": gen, "task": task, **kw.pop("v5", {})}
    return cast(
        ModelRun,
        {
            "v": 2,
            "scaffold": sc,
            "trial": trial,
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


def row(i: int) -> Json:
    key = f"{i:x}" + "b" * 15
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
    }


def manifest(led: Ledger, trial: str = OLD, n: int = 2, sc: str = "", commit: bool = True, **kw: Any) -> Json:
    rows = [row(i) for i in range(n)]
    sp = spec_(trial, sc)
    m: Json = {
        "v": 1,
        "trial": trial,
        "leaf": LEAF,
        "task": sp["task"],
        "gen": 1,
        "env": led.env,
        "slug": "ex",
        "outline": OUTLINE,
        "base": "import Mathlib\n",
        "holes": rows,
        "n": n,
        "lemmas": n,
        "inplace": 0,
        "at": "2000-01-01T00:00:00Z",
        "spec": RC.manifest_spec(sp),
        **RS.manifest_fields(sp, STATEMENT),
        **kw,
    }
    if commit:
        led.put_manifest(trial, LEAF, 1, m)
    return m


def hole_task(trial: str, i: int) -> str:
    return ST.hole_task_id(f"{trial}-{LEAF}-s1", i)


def prove(led: Ledger, i: int, trial: str = OLD) -> None:
    key, task = row(i)["key"], hole_task(trial, i)
    led.put_proof(key, {"text": "p", "task": task})
    led.add_attempt(key, task, {"task": task, "trial": trial, "leaf": "N01", "gen": 1, "outcome": "proved"})


def fail(led: Ledger, i: int, trial: str = OLD, **kw: Any) -> None:
    key, task = row(i)["key"], hole_task(trial, i)
    rec: Json = {"task": task, "trial": trial, "leaf": "N01", "gen": 1, "outcome": "compile_error", **kw}
    led.add_attempt(key, task, {"failure": "compile_error", **rec})


@pytest.fixture
def led(tmp_path: Path) -> Ledger:
    return Ledger(DirStore(tmp_path / "bucket"), "env")


@pytest.fixture(autouse=True)
def frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter(f"2000-01-01T01:{m:02d}:00Z" for m in range(1, 60))
    monkeypatch.setattr(E, "now", lambda: next(clock))


def record(
    spec: Json, tid: str, title: str, order: int, role: ST.SpecRole, *, gen: int | None = None, **kw: Any
) -> Json:
    return {"id": tid, "title": title, "order": order, "role": role, "spec": spec, "labels": {"trial": spec["trial"]}}


class Queue:
    def __init__(self) -> None:
        self.created: list[Json] = []

    def list(self, state: str = "", kind: str = "", exported: str = "") -> tuple[int, Any]:
        return 200, {"tasks": []}

    def get(self, task: str) -> tuple[int, Any]:
        return 404, {}

    def create(self, task: Json) -> tuple[int, Any]:
        self.created.append(task)
        return 201, {}

    def call(self, method: str, path: str = "", body: Json | None = None) -> tuple[int, Any]:
        return 200, {}

    def cancel(self, task: str, reason: str = "") -> tuple[int, Any]:
        return 200, {}

    @staticmethod
    def _t(task: str) -> str:
        return f"/v1/projects/prove2me/tasks/{task}"


def world(led: Ledger, q: Queue | None = None, extract: Callable[..., Json] | None = None) -> PA.World:
    def no(*a: Any, **k: Any) -> Any:
        raise AssertionError("not here")

    return PA.World(
        led=led,
        queue=q,
        record=record,
        ops=E.Ops(build=no, verify=no, check=no, skeleton=no, try_build=no),
        extract=extract or no,
        capacity=lambda sp: None,
        release="abc",
        safe_text=lambda x, n: str(x)[:n],
        log=lambda s: None,
        sleep=lambda s: None,
    )


def again(led: Ledger, rejected: bool = False) -> Callable[..., Json]:
    """The extraction of the earlier outline under the new trial: its rows (same statements, same keys)."""

    def call(spec: ModelRun, lf: Json, text: str, out: Path) -> Json:
        assert text == OUTLINE
        if rejected:
            return {"rejected": {"rule": "statement_changed"}, "n": 0, "lemmas": 0, "inplace": 0}
        m = {k: v for k, v in manifest(led, NEW, commit=False).items() if k not in ("spec", "statement_sha256")}
        return {**m, "task": spec["task"]}

    return call


def rules(led: Ledger, rule: str) -> list[Json]:
    return [r for r in RL.lines(led, NEW, LEAF) if r["rule"] == rule]


# ----------------------------------------------------------------------------- the declaration


def test_the_resume_is_v24s_in_every_scaffold_that_resumes_and_v22_does_not() -> None:
    assert scaffold.load("v22").resume is None
    assert scaffold.load(cast(Any, RESUMING[0])).resume == scaffold.Resume(min_proved=1, errors_max=1500)


def test_v23_carries_nothing_into_a_first_outline(led: Ledger) -> None:
    manifest(led, sc="v22")
    prove(led, 0)
    assert SD.outline_fields(spec_(sc="v22"), led, STATEMENT) == {}
    assert RS.plan(spec_(sc="v22"), led, STATEMENT) == {}
    assert RS.manifest_fields(spec_(sc="v22"), STATEMENT) == {}


# ----------------------------------------------------------------------------- which earlier run, which mode


def test_no_earlier_trial_no_resume(led: Ledger) -> None:
    manifest(led, NEW)  # this trial's own outline does not count
    assert RS.plan(spec_(), led, STATEMENT) == {}
    assert SD.outline_fields(spec_(), led, STATEMENT) == {"v13_carry": True}  # v24 carries


def test_a_run_with_a_proved_step_and_no_failed_one_is_adopted(led: Ledger) -> None:
    manifest(led)
    prove(led, 0)  # step 2 never tried
    f = SD.outline_fields(spec_(), led, STATEMENT)
    rs = f["v24_resume"]
    assert rs["mode"] == "adopt" and rs["proved"] == [0] and rs["failed"] == [] and rs["false"] == []
    assert rs["from"] == {"trial": OLD, "gen": 1, "task": f"{OLD}-{LEAF}-s1", "env": "env"}
    assert rs["checks"] == {"statement": "same", "env": "same"}
    assert "seed_text" not in f and "v5_failed" not in f


def test_a_run_with_a_failed_step_is_repaired_with_its_notes_and_errors(led: Ledger) -> None:
    manifest(led)
    prove(led, 0)
    fail(led, 1, notes="Stuck on the induction step.", errors="error: unsolved goals\n⊢ 0 + n = n")
    f = SD.outline_fields(spec_(), led, STATEMENT)
    assert f["v24_resume"]["mode"] == "repair" and f["seed_text"] == OUTLINE
    assert f["v13_repair"] == {
        "from_task": f"{OLD}-{LEAF}-s1",
        "from_gen": 1,
        "from_trial": OLD,
        "holes": [1],
        "false": [],
    }
    (st,) = f["v5_failed"]
    assert st["index"] == 1 and st["why"] == "refused" and st["sig"] == SIGS[1]
    assert st["said"].startswith("Stuck on the induction step.") and "unsolved goals" in st["said"]


def test_a_run_without_a_proved_step_gets_a_fresh_outline_told_why(led: Ledger) -> None:
    manifest(led)
    fail(led, 0, said="Needs n > 0.")
    fail(led, 1)
    f = SD.outline_fields(spec_(), led, STATEMENT)
    assert f["v24_resume"]["mode"] == "fresh" and f["v24_resume"]["why"] == "no_proved_step"
    assert "seed_text" not in f and "v13_repair" not in f
    by = {x["index"]: x for x in f["v5_failed"]}
    assert by[0]["why"] == "refused" and by[0]["said"] == "Needs n > 0."
    assert by[1]["why"] == "failed" and "said" not in by[1]


def test_a_false_step_or_another_statement_means_fresh(led: Ledger, tmp_path: Path) -> None:
    manifest(led)
    prove(led, 0)
    key, task = row(1)["key"], hole_task(OLD, 1)
    led.add_attempt(key, task, {"task": task, "trial": OLD, "outcome": "disproved", "failure": "false"})
    assert RS.plan(spec_(), led, STATEMENT)["v24_resume"]["why"] == "false_step"
    other = {**STATEMENT, "formal_statement": "theorem thm (n : ℕ) : n = n"}
    led2 = Ledger(DirStore(tmp_path / "other"), "env")
    manifest(led2)
    prove(led2, 0)
    rs = RS.plan(spec_(), led2, other)["v24_resume"]
    assert (rs["mode"], rs["why"], rs["checks"]["statement"]) == ("fresh", "statement", "other")


def test_a_manifest_from_before_v24_has_no_statement_hash(led: Ledger) -> None:
    manifest(led, sc="v22")
    prove(led, 0)
    rs = RS.plan(spec_(), led, STATEMENT)["v24_resume"]
    assert rs["checks"]["statement"] == "unrecorded" and rs["mode"] == "adopt"  # the re-extraction checks it


def test_another_environment_means_fresh_with_its_notes(led: Ledger) -> None:
    old = Ledger(led.st, "env-old", led.prefix)
    manifest(old)
    prove(old, 0)
    fail(old, 1, notes="Missing lemma in this Mathlib.")
    rs = RS.plan(spec_(), led, STATEMENT)
    assert rs["v24_resume"]["mode"] == "fresh" and rs["v24_resume"]["why"] == "env"
    assert rs["v24_resume"]["proved"] == [0]  # read in its own environment's ledger
    (st,) = rs["v5_failed"]
    assert st["said"] == "Missing lemma in this Mathlib."


def test_the_run_with_most_proved_steps_is_chosen(led: Ledger) -> None:
    manifest(led, "t7", n=3)
    prove(led, 0, "t7")
    m8 = manifest(led, OLD, commit=False)
    for r in m8["holes"]:
        r["key"] = "c" + r["key"][1:]  # other statements: none of t7's proofs
    led.put_manifest(OLD, LEAF, 1, m8)
    assert RS.plan(spec_(), led, STATEMENT)["v24_resume"]["from"]["trial"] == "t7"
    led.put_proof(m8["holes"][0]["key"], {"text": "p", "task": "x"})
    assert RS.plan(spec_(), led, STATEMENT)["v24_resume"]["from"]["trial"] == OLD  # a tie: the newest
    assert RS.best([]) is None


def test_only_the_leafs_first_outline_resumes(led: Ledger) -> None:
    manifest(led)
    prove(led, 0)
    assert RS.plan(spec_(gen=2), led, STATEMENT) == {}
    assert RS.plan(spec_(probe=True), led, STATEMENT) == {}


def test_the_leaf_records_the_resume(led: Ledger, tmp_path: Path) -> None:
    manifest(led)
    prove(led, 0)
    lf = LF.task_leaf(spec_(), {**STATEMENT, "theorem_name": "Ex.thm"}, led, True)
    assert lf["v24_resume"]["mode"] == "adopt" and lf["v13_carry"] is True


# ----------------------------------------------------------------------------- adopted without a model


def adopt_lf(led: Ledger) -> Json:
    return {"slug": "ex", **STATEMENT, **RS.plan(spec_(), led, STATEMENT)}


def test_an_adopted_outline_starts_its_open_steps_without_a_model(led: Ledger, tmp_path: Path) -> None:
    manifest(led)
    prove(led, 0)
    lf, q, raw = adopt_lf(led), Queue(), tmp_path / "raw"
    res = PA.adopt_outline(spec_(), lf, raw, "ref", world(led, q, again(led)))
    assert res is not None and res["outcome"] == "adopted" and res["model_min"] == 0
    assert res["score"]["v5"]["reused"] == [0] and res["score"]["v5"]["created"] == [hole_task(NEW, 1)]
    m = ST.manifest_of(led, spec_(), 1)
    assert m is not None and m["resume"]["mode"] == "adopt" and m["statement_sha256"] == RS.statement_sha256(STATEMENT)
    (line,) = rules(led, "resume")
    assert line["outcome"] == {"mode": "adopt", "accepted": True, "steps": 2, "reused": [0], "adopted": True}
    assert line["inputs"]["from"]["trial"] == OLD
    assert [t["id"] for t in q.created] == [hole_task(NEW, 1)]
    q2 = Queue()
    assert PA.adopt_outline(spec_(), lf, raw, "ref", world(led, q2)) == res and q2.created == []  # ran again


def test_an_outline_the_extraction_refuses_falls_back_to_the_model(led: Ledger, tmp_path: Path) -> None:
    manifest(led)
    prove(led, 0)
    lf = adopt_lf(led)
    assert PA.adopt_outline(spec_(), lf, tmp_path / "raw", "ref", world(led, Queue(), again(led, True))) is None
    assert lf["v24_resume"]["mode"] == "fresh" and lf["v24_resume"]["fallback"] == "refused"
    (line,) = rules(led, "resume")
    assert line["outcome"]["accepted"] is False and line["outcome"]["fallback"] == "refused"
    assert ST.manifest_of(led, spec_(), 1) is None


def test_a_stored_outline_the_scan_refuses_is_never_compiled(led: Ledger, tmp_path: Path) -> None:
    manifest(led, outline=OUTLINE + '\nrun_cmd Lean.logInfo "x"\n')  # forbidden code that runs as it compiles
    prove(led, 0)
    lf = adopt_lf(led)
    assert PA.adopt_outline(spec_(), lf, tmp_path / "raw", "ref", world(led, Queue())) is None  # no extraction
    assert lf["v24_resume"]["mode"] == "fresh" and lf["v24_resume"]["fallback"] == "scan"
    (line,) = rules(led, "resume")
    assert line["outcome"]["accepted"] is False and line["outcome"]["fallback"] == "scan"
    assert ST.manifest_of(led, spec_(), 1) is None
    assert PA.outline_refusals(lf, OUTLINE) == []


def test_adopt_only_runs_for_the_adopt_mode_and_before_the_model(led: Ledger, tmp_path: Path) -> None:
    manifest(led)
    prove(led, 0)
    w = world(led, Queue())
    assert PA.adopt_outline(spec_(sc="v22"), adopt_lf(led), tmp_path / "a", "ref", w) is None
    assert PA.adopt_outline(spec_(), {"v24_resume": {"mode": "fresh"}}, tmp_path / "b", "ref", w) is None
    raw = tmp_path / "c"
    raw.mkdir()
    (raw / "rounds.json").write_text("{}")
    lf = adopt_lf(led)
    assert PA.adopt_outline(spec_(), lf, raw, "ref", w) is None and lf["v24_resume"]["fallback"] == "model_ran"


def test_a_model_outline_records_its_resume(led: Ledger, tmp_path: Path) -> None:
    manifest(led)
    fail(led, 0)
    raw = tmp_path / "raw"
    (raw / "outline").mkdir(parents=True)
    (raw / "solution.lean").write_text(OUTLINE)
    lf = {"slug": "ex", **STATEMENT, **RS.plan(spec_(), led, STATEMENT)}
    st: Json = {"final": {"outcome": "outline"}, "rounds": [{"model_min": 20.0}]}
    PA.after_run(spec_(), lf, raw, st, world(led, Queue(), again(led)))
    (line,) = rules(led, "resume")
    assert line["outcome"]["mode"] == "fresh" and line["outcome"]["accepted"] is True
    assert line["inputs"]["why"] == "no_proved_step"
    m = ST.manifest_of(led, spec_(), 1)
    assert m is not None and m["resume"]["mode"] == "fresh"


# ----------------------------------------------------------------------------- what a try keeps, what counts


def test_a_failed_try_keeps_leans_first_errors_when_it_resumes(led: Ledger, tmp_path: Path) -> None:
    for sc in ("v22", RESUMING[0]):
        lg = Ledger(DirStore(tmp_path / sc), "env")
        manifest(lg, NEW, sc=sc)
        raw = tmp_path / f"h-{sc}"
        raw.mkdir()
        (raw / "solution.lean").write_text("theorem s2 : True := by\n  sorry\n")
        (raw / "check.log").write_text("$ lake env lean x.lean\nwarning: x\nerror: unsolved goals\n⊢ 0 + n = n\n")
        v5: Json = {"index": 1, "attempt": 1, "key": row(1)["key"], "task": hole_task(NEW, 1)}
        sp = spec_(NEW, sc, role="hole", task=hole_task(NEW, 1), v5=v5)
        PA.after_run(sp, {"slug": "ex"}, raw, {"final": {"outcome": "compile_error"}, "rounds": []}, world(lg))
        (a,) = lg.attempts(row(1)["key"])
        assert (a.get("errors") == "error: unsolved goals\n⊢ 0 + n = n") == (sc != "v22")


def test_an_earlier_trials_proof_is_progress_when_it_resumes(led: Ledger) -> None:
    prove(led, 0)
    key = row(0)["key"]
    assert not B.task_proved(spec_(sc="v22"), led, key)
    assert B.task_proved(spec_(), led, key)


def test_the_statement_hash() -> None:
    assert RS.statement_sha256({}) is None
    h = RS.statement_sha256(STATEMENT)
    assert h == RS.statement_sha256(dict(STATEMENT)) and h != RS.statement_sha256({**STATEMENT, "closure": ["A.B"]})
    assert json.dumps(h).count('"') == 2


def test_the_in_place_gaps_count_as_the_in_place_task_ended(led: Ledger) -> None:
    from prove2me_agent.runtime.holes import assemble as A

    rows = [row(0), {"index": 1, "kind": "inplace", "status": "open", "line": 9}]
    m = manifest(led, commit=False)
    m.update(holes=rows, n=2, lemmas=1, inplace=1)
    led.put_manifest(OLD, LEAF, 1, m)
    prove(led, 0)
    rk = A.rest_key(m)
    led.add_attempt(rk, f"{OLD}-{LEAF}-s1-rest", {"task": "r", "trial": OLD, "outcome": "compile_error"})
    e = RS.best(RS.earlier_runs(spec_(), led))
    assert e is not None and (e.proved, e.failed) == ([0], [1])
    led.put_proof(rk, {"text": "p", "task": "r"})
    e = RS.best(RS.earlier_runs(spec_(), led))
    assert e is not None and (e.proved, e.failed) == ([0, 1], [])
