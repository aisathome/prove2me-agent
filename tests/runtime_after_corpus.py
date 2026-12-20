# SPDX-License-Identifier: Apache-2.0
"""The holes' part of the test corpus: what followed each recorded task of the research runtime, decided again by
this package.

The corpus (tests/regression/README.md) holds `runtime/after-v22.json`: for every outline, hole, in-place and assembly
task of the recorded v21 runs (research's v21 and v22 differ in the prompt only), the task's spec, its leaf, the
ledger objects its end read (the ledger as it was before the task's end), the leaf's live tasks on the gateway, the
model capacity its decision met, the step pre-check's answer, the run's files the end reads, an assembly's Lean runs
with the answers Lean gave in the run (a tape), and the clock. `expected` is what the run left: the ledger objects the
task wrote and the tasks of the leaf its decision created (their ids, roles and caps), taken from the run's evidence
and the ledger alone, never from an implementation. The evidence cannot show a task created and never run (cancelled
while queued) or a cancel, so `research` holds what research's own replay of the case created (every id) and
cancelled; the package's must be the same (a submit task is the worker's, so it is left out).

From corpus-v6 it also holds `runtime/after-runs.json`, the same for the moderate-hard tasks of the later trials' runs
(research runtime v22's, and this package's own under v23 and v24), built from each task's evidence, the ledger after
the trial and the gateway's public task list: the spec its creator's replay made (the posted first outline's from its
leaf's manifest), the ledger as the task's end read it (the objects stamped no later than that end's last write), the
leaf's live tasks from the gateway's times. There `gateway` holds what the task list shows the decision created and
cancelled, tasks that never ran included. A case is in the part only when the package's replay under its recorded
scaffold equals what the run left.

`replay` runs the package's stage (`holes.after.after_run`, or `assemble`) on a case with a fake gateway, Lean from the
tape and the clock frozen. A proved assembly's submit task is the worker's (`submit.after_proved`), not the holes',
so the expectation's submit rows are left out here.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections import Counter
from pathlib import Path
from typing import Any, cast

import pytest
import recordings
import runtime_check_corpus as RCC

from prove2me_agent.runtime.check import outline as O
from prove2me_agent.runtime.check import verdict as V
from prove2me_agent.runtime.holes import after as PA
from prove2me_agent.runtime.holes import extract as E
from prove2me_agent.runtime.holes import record as RC
from prove2me_agent.runtime.holes import rules as RL
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger
from prove2me_agent.runtime.spec_types import ModelRun

FILE = "runtime/after-v22.json"  # in the corpus
SUMMARY = "runtime-after-v22.json"  # in tests/expected/
FIRST_VERSION = 5  # the first corpus version with this part
# from corpus-v6: the moderate-hard tasks of the later trials' runs (research runtime v22's, and this package's under
# v23 and v24), with what the gateway's task list shows each decision created and cancelled
RUNS_FILE = "runtime/after-runs.json"
RUNS_SUMMARY = "runtime-after-runs.json"
RUNS_VERSION = 6
RECORDED = "recorded"  # the runs part's `scaffold`: each case's own (its spec's), as it ran
# the recorded runs' scaffold -> the package's: research's v21 and v22 differ in the prompt only; the package's own
# runs ran its scaffolds
SAME_AS = {"v21": "v22", "v22": "v22", "v23": "v23", "v24": "v24", "v25": "v25"}
# wall-clock stamps, not decisions (the research replay's VOLATILE)
VOLATILE = {"s", "started_at", "run_finished_at", "build_s", "finished_at", "base_s", "at", "checked_at"}
STAMPS = {"release"}  # an attempt's runtime commit
SHOWN = 3

Json = dict[str, Any]


NOT_REPLAYED = (
    "NOT REPLAYED: the locked corpus is corpus-v{have}; the holes replay needs corpus-v{want}, which is not published "
    "yet. This is no pass: the package's after stage has not been compared with research v22's recorded decisions."
)


def load(file: str = FILE, first: int = FIRST_VERSION) -> Json:
    """A holes part of the corpus (`file`, in the corpus from corpus-v`first`), or skip the calling test with the
    reason."""
    have = RCC.locked_version()
    if have < first and not os.environ.get("P2M_CORPUS"):
        pytest.skip(NOT_REPLAYED.format(have=have, want=first))
    try:
        path = recordings.root() / file
        if not path.exists():
            raise recordings.Unavailable(f"no {file} in {path.parent.parent}")
    except recordings.Unavailable as e:
        msg = f"test corpus not available: {e} (see tests/regression/README.md)"
        if os.environ.get(recordings.REQUIRED) == "1" and RCC.locked_version() >= first:
            pytest.fail(msg)
        pytest.skip(msg)
    return cast(Json, json.loads(path.read_text(encoding="utf-8")))


def load_runs() -> Json:
    """The runs part (`RUNS_FILE`, from corpus-v6), or skip the calling test with the reason."""
    return load(RUNS_FILE, RUNS_VERSION)


def combined(*docs: Json) -> Json:
    """The cases of several holes parts as one (their case names are unique across the parts)."""
    return {"scaffold": "+".join(str(d["scaffold"]) for d in docs), "cases": [c for d in docs for c in d["cases"]]}


def steady(x: Any) -> Any:
    if isinstance(x, dict):
        return {k: steady(v) for k, v in cast(Json, x).items() if k not in VOLATILE}
    if isinstance(x, list):
        return [steady(v) for v in cast(list[Any], x)]
    return x


class Store(DirStore):
    """A folder store that remembers what was written."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.puts: list[str] = []

    def put(self, key: str, data: bytes) -> None:
        self.puts.append(key)
        super().put(key, data)

    def put_new(self, key: str, data: bytes) -> bool:
        ok = super().put_new(key, data)
        if ok:
            self.puts.append(key)
        return ok


class Queue:
    """The gateway as the case's decision saw it: the leaf's live tasks; creates and cancels recorded."""

    def __init__(self, rows: list[Json]) -> None:
        self.rows = rows
        self.created: list[Json] = []
        self.cancelled: list[str] = []

    def list(self, state: str = "", kind: str = "", exported: str = "") -> tuple[int, Any]:
        return 200, {"tasks": [r for r in self.rows if not state or r.get("state") == state]}

    def get(self, task: str) -> tuple[int, Any]:
        r = next((r for r in self.rows if r.get("id") == task and r.get("spec")), None)
        return (200, {"task": {"id": task, "spec": r["spec"]}}) if r else (404, {})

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


class Tape(RCC.Tape):
    """The check part's tape, with each workspace as the run made it: its Lean files (empty, but for the targets) and
    the modules it reported stubbed."""

    def __init__(self, calls: list[Json], clock: list[float], workspaces: list[Json]) -> None:
        super().__init__(calls, clock)
        self.workspaces = workspaces

    def workspace(
        self,
        ws: Path,
        closure: list[str],
        *,
        extra: dict[str, str] | None,
        fp: Json | None,
        targets: dict[str, str] | None,
    ) -> list[str]:
        if not self.workspaces:
            raise RCC.TapeMismatch("a workspace past the recorded ones")
        rec = self.workspaces.pop(0)
        if ws.exists():
            shutil.rmtree(ws)
        (ws / "Solutions").mkdir(parents=True)
        for rel in cast(list[str], rec["files"]):
            (ws / rel).parent.mkdir(parents=True, exist_ok=True)
            (ws / rel).write_text("")
        for mod, text in (targets or {}).items():
            (ws / (mod.replace(".", "/") + ".lean")).write_text(text)
        return list(cast(list[str], rec["stubbed"]))


def record(spec: Json, tid: str, title: str, order: int, role: ST.SpecRole, **rel: Any) -> Json:
    """The gateway record, as far as the decision's observation reads it (the worker's gateway module makes it)."""
    return {"id": tid, "title": title, "order": order, "spec": spec, "labels": {}, **rel}


def replay(case: Json, tmp: Path, as_scaffold: str | None = None) -> Json:
    """The package's after stage on one case: {"writes", "next"}, as the expectation has them. `as_scaffold`: the
    case decided under that scaffold instead of the recorded one's (`SAME_AS`), and the result has every created
    task's gateway record too (`tasks`: its id, order and spec)."""
    store = Store(tmp / "bucket")
    for k, t in cast(Json, case["ledger"]).items():
        store.put(k, str(t).encode())
    store.puts.clear()
    root = str(case["prefix"])
    led = Ledger(store, str(case["env"]), prefix=root)
    raw = tmp / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    for rel, text in cast(Json, case.get("raw") or {}).items():
        (raw / rel).parent.mkdir(parents=True, exist_ok=True)
        (raw / rel).write_text(str(text))
    clock = [0.0]
    ck = V.Checker(
        lean=Tape(cast(list[Json], case["lean"]), clock, list(cast(list[Json], case["workspaces"]))),
        work=tmp / "work",
        env_key=str(case["env"]),
        build_timeout_s=600,
        clock=lambda: clock[0],
        stamp=lambda: str(case["stamp"]),
    )

    def extract(sp: Any, lf: Json, text: str, out: Path) -> Json:
        raise AssertionError("every recorded outline left its round's manifest")

    q = Queue(cast(list[Json], case["queue"]))
    w = PA.World(
        led=led,
        queue=q,
        record=record,
        ops=O.checker_ops(ck),
        extract=extract,
        capacity=lambda sp: cast(Json | None, case.get("capacity")),
        release=None,
        safe_text=lambda x, n: str(x)[:n],
        log=lambda s: None,
    )
    pre = cast(Json | None, case.get("pre"))

    def ask(prompt: str) -> Json:
        if pre is None:
            return {"error": "no recorded pre-check answer"}
        return {"text": pre.get("answer"), "usage": pre.get("usage") or {}, "seconds": pre.get("model_s")}

    spec = cast(ModelRun, case["spec"])
    real_now, real_scaffold = E.now, ST.scaffold_of
    E.now = lambda: str(case["stamp"])
    ST.scaffold_of = lambda sp: ST._scaffold(  # pyright: ignore[reportPrivateUsage]
        cast(Any, as_scaffold or SAME_AS[str(sp["scaffold"])])
    )
    try:
        if case["role"] == "asm":
            PA.assemble(spec, cast(Json, case["leaf"]), raw, w)
        else:
            PA.after_run(spec, cast(Json, case["leaf"]), raw, cast(Json, case["state"]), w, ask=ask)
    finally:
        E.now, ST.scaffold_of = real_now, real_scaffold
    writes: list[Json] = []
    for k in sorted(set(store.puts)):
        if k.startswith(root):
            rec: Any = json.loads(store.get(k))
            if isinstance(rec, dict):
                rec = {a: b for a, b in cast(Json, rec).items() if a not in STAMPS}
            writes.append({"key": k[len(root) :], "rec": rec})
    known = set(cast(list[str], case["known"]))
    nxt: dict[str, Json] = {}
    created = sorted({str(t["id"]) for t in q.created if "-submit-" not in str(t["id"])})
    for t in q.created:
        sp = cast(Json, t.get("spec") or {})
        role = ST.obj(sp.get("v5")).get("role")
        row: Json = {"id": t["id"], "role": role}
        if role != "asm":
            c = ST.obj(sp.get("caps"))
            row["caps"] = {"steps": c.get("steps"), "minutes": c.get("minutes"), "fix_rounds": c.get("fix_rounds")}
        if t["id"] in known:
            nxt[str(t["id"])] = row
    out: Json = {
        "writes": writes,
        "next": [nxt[k] for k in sorted(nxt)],
        "created": created,
        "cancelled": sorted(set(q.cancelled)),
    }
    if as_scaffold is not None:
        out["tasks"] = [{"id": t["id"], "order": t["order"], "spec": t.get("spec")} for t in q.created]
    return out


def expected_of(case: Json) -> Json:
    """What the case's decision must do: the run's ledger writes and the created tasks it ran, and every task it
    created and cancelled, from research's replay (`research`, the v22 part) or the gateway's task list (`gateway`,
    the runs part)."""
    want = cast(Json, case["expected"])
    made = cast(Json, case["research"] if "research" in case else case["gateway"])
    return {
        "writes": want["writes"],
        "next": [r for r in cast(list[Json], want["next"]) if r.get("role") != "submit"],
        "created": sorted(str(t) for t in cast(list[str], made["created"]) if "-submit-" not in str(t)),
        "cancelled": sorted(str(t) for t in cast(list[str], made["cancelled"])),
    }


def unshadowed(result: Json) -> Json:
    """A result without its shadow lines (`rules.shadow`: what a rule would have done). The recorded runs predate the
    shadow log, so they wrote none; v22 writes no rule lines at all."""

    def shadow(w: Json) -> bool:
        rec: object = w["rec"]
        return "/rules/" in str(w["key"]) and isinstance(rec, dict) and RL.shadow(cast(Json, rec))

    return {**result, "writes": [w for w in cast(list[Json], result["writes"]) if not shadow(w)]}


def unkept(result: Json) -> Json:
    """A result without what an outline's run record keeps for a later outline (`record.OUTLINE_KEPT`: its notes and
    why it was not accepted). The recorded runs predate those fields, and no decision reads them."""

    def bare(w: Json) -> Json:
        rec: object = w["rec"]
        if "/runs/" not in str(w["key"]) or not isinstance(rec, dict):
            return w
        return {**w, "rec": {k: v for k, v in cast(Json, rec).items() if k not in RC.OUTLINE_KEPT}}

    return {**result, "writes": [bare(w) for w in cast(list[Json], result["writes"])]}


def results(doc: Json, tmp: Path) -> dict[str, str]:
    """Each case: "ok", or the first difference from what the run left."""
    out: dict[str, str] = {}
    for k, case in enumerate(cast(list[Json], doc["cases"])):
        name = str(case.get("case") or case.get("task"))
        try:
            got = unkept(unshadowed(replay(case, tmp / f"c{k}")))
        except Exception as e:  # noqa: BLE001 - one case's error is its result
            out[name] = f"error: {type(e).__name__}: {e}"
            continue
        d = RCC.first_difference(steady(expected_of(case)), steady(got))
        out[name] = "ok" if d is None else d
    return out


def expected(summary: str = SUMMARY) -> Json:
    return cast(Json, json.loads((recordings.EXPECTED / summary).read_text(encoding="utf-8")))


def summary(doc: Json, res: dict[str, str]) -> Json:
    cases = cast(list[Json], doc["cases"])
    created: Counter[str] = Counter()
    for c in cases:
        for r in cast(list[Json], expected_of(c)["next"]):
            created[str(r["role"])] += 1
    return {
        "scaffold": doc["scaffold"],
        "counts": {
            "cases": len(cases),
            "roles": dict(sorted(Counter(str(c["role"]) for c in cases).items())),
            "writes": sum(len(cast(list[Any], expected_of(c)["writes"])) for c in cases),
            "created": dict(sorted(created.items())),
            "created_all": sum(len(cast(list[Any], expected_of(c)["created"])) for c in cases),
            "cancelled": sum(len(cast(list[Any], expected_of(c)["cancelled"])) for c in cases),
            "lean_runs": sum(len(cast(list[Any], c["lean"])) for c in cases),
            "prechecks": sum(c.get("pre") is not None for c in cases),
            **({"scaffolds": _scaffolds(cases)} if doc["scaffold"] == RECORDED else {}),
        },
        "same_as_research": sum(v == "ok" for v in res.values()),
        "digest": hashlib.sha256(json.dumps(res, sort_keys=True).encode()).hexdigest(),
    }


def _scaffolds(cases: list[Json]) -> dict[str, int]:
    return dict(sorted(Counter(str(cast(Json, c["spec"])["scaffold"]) for c in cases).items()))


def explain(res: dict[str, str]) -> str:
    bad = [(k, v) for k, v in res.items() if v != "ok"]
    return f"{len(bad)} of {len(res)} cases differ:\n" + "\n".join(f"  {k}: {v[:400]}" for k, v in bad[:SHOWN])
