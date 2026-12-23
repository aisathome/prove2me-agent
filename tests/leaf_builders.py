# SPDX-License-Identifier: Apache-2.0
"""Builders for the holes' unit tests: an invented leaf (`LEAF` in trial `TRIAL`) with a three-step outline, its task
specs (`spec_`, a running scaffold's), its manifest in a ledger, and the gateway record a decision makes. A test
module that uses the `led` fixture imports it (`from leaf_builders import led as led`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest

from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger
from prove2me_agent.runtime.spec_types import ModelRun

Json = dict[str, Any]
LEAF = "p2m-abc123"
TRIAL = "t9"
SKEL1 = f"{TRIAL}-{LEAF}-s1"
SIGS = ("(n m : ℕ) : n + 0 + m = m + n", "(n : ℕ) : 0 + n = n", "(n : ℕ) : n * 1 = n")
OUTLINE = (
    "import Mathlib\n\ntheorem s1 (n : ℕ) : n + 0 = n := by\n  sorry\n\n"
    "-- riskiest\ntheorem s2 (n : ℕ) : 0 + n = n := by\n  sorry\n\n"
    "theorem s3 (n : ℕ) : n * 1 = n := by\n  sorry\n\n"
    "theorem solution (n : ℕ) : n + 0 = 0 + n := by\n  rw [s1, s2]\n"
)
CAPS: Json = {"steps": 90, "minutes": 60, "fix_rounds": 2, "fix_steps": 40, "fix_minutes": 20}


def spec_(role: str = "skeleton", gen: int = 1, task: str = SKEL1, sc: str = "v27", **kw: Any) -> ModelRun:
    v5: Json = {"role": role, "gen": gen, "task": task, **kw.pop("v5", {})}
    return cast(
        ModelRun,
        {
            "v": 2,
            "scaffold": sc,
            "trial": TRIAL,
            "leaf": "N01",
            "leaf_id": LEAF,
            "group": "g1",
            "theorem": "Ex.thm",
            "selection": "sel1",
            "order": 9004,
            "band": 9000,
            "task": task,
            "date": "2000-01-01",
            "caps": dict(CAPS),
            "v5": v5,
            **kw,
        },
    )


def row(i: int, gen: int = 1) -> Json:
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
    }


def manifest(led: Ledger, gen: int = 1, n: int = 3) -> Json:
    rows = [row(i, gen) for i in range(n)]
    m: Json = {
        "v": 1,
        "trial": TRIAL,
        "leaf": LEAF,
        "task": f"{TRIAL}-{LEAF}-s{gen}",
        "gen": gen,
        "env": "env",
        "slug": "ex",
        "outline": OUTLINE,
        "base": "import Mathlib\n",
        "holes": rows,
        "n": n,
        "lemmas": n,
        "inplace": 0,
        "at": "2000-01-01T00:00:00Z",
        "spec": {},
    }
    led.put_manifest(TRIAL, LEAF, gen, m)
    return m


def hole_id(i: int, att: int = 1, gen: int = 1) -> str:
    return ST.hole_task_id(f"{TRIAL}-{LEAF}-s{gen}", i, att)


def record(
    spec: Json, tid: str, title: str, order: int, role: ST.SpecRole, *, gen: int | None = None, **kw: Any
) -> Json:
    return {"id": tid, "title": title, "order": order, "role": role, "spec": spec, "labels": {"trial": spec["trial"]}}


@pytest.fixture
def led(tmp_path: Path) -> Ledger:
    return Ledger(DirStore(tmp_path / "bucket"), "env")
