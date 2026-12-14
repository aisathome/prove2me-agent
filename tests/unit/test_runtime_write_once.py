# SPDX-License-Identifier: Apache-2.0
"""The hole ledger's write-once objects under concurrent writers: of several tasks writing one object, exactly one
writes it and the others read what it wrote (the folder stores' exclusive create, S3's conditional put)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any, cast

import pytest
from aisathome_harness.checkpoint import StoreError

from prove2me_agent.runtime import store as S
from prove2me_agent.runtime.holes import assemble as A
from prove2me_agent.runtime.holes import record as RC
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger, Store
from prove2me_agent.runtime.spec_types import ModelRun

Json = dict[str, Any]
WRITERS = 8
ROUNDS = 25


def race(writes: list[Callable[[], Any]]) -> list[Any]:
    """Each write in its own thread, all released at once."""
    gate = threading.Barrier(len(writes))

    def go(write: Callable[[], Any]) -> Any:
        gate.wait()
        return write()

    with ThreadPoolExecutor(len(writes)) as pool:
        return list(pool.map(go, writes))


def no_check(lf: Json, text: str, out: Path, timeout: int | None = None, cpu_s: int | None = None) -> Json:
    return {}


@pytest.mark.parametrize("kind", ["ledger", "runtime"])
def test_one_of_concurrent_writers_writes_the_object(tmp_path: Path, kind: str) -> None:
    """Many rounds of WRITERS racing for one key: one True each round, and the object is that writer's whole data;
    no temporary file is left or listed."""
    for r in range(ROUNDS):
        root = tmp_path / f"{kind}{r}"
        stores: list[Store] = [DirStore(root) if kind == "ledger" else S.DirStore(root) for _ in range(WRITERS)]
        data = [f"writer {i} ".encode() * 4096 for i in range(WRITERS)]
        won = race([partial(stores[i].put_new, "holes/k/proof.json", data[i]) for i in range(WRITERS)])
        assert won.count(True) == 1
        assert stores[0].get("holes/k/proof.json") == data[won.index(True)]
        assert stores[0].list("holes/") == ["holes/k/proof.json"]
        assert [p.name for p in (root / "holes" / "k").iterdir()] == ["proof.json"]


def spec_of(task: str) -> ModelRun:
    return cast(
        ModelRun,
        {
            "trial": "t9",
            "leaf": "N01",
            "leaf_id": "p2m-abc123",
            "scaffold": "v22",
            "task": task,
            "v5": {"task": task, "role": "rest", "gen": 1},
        },
    )


def test_concurrent_leaf_results_all_follow_the_first(tmp_path: Path) -> None:
    """Two (or more) tasks proving the leaf at once: one result is written, and every task gets that one back."""
    for r in range(ROUNDS):
        led = [Ledger(DirStore(tmp_path / f"b{r}"), "env") for _ in range(WRITERS)]
        recs = race(
            [
                partial(RC.record_result, led[i], spec_of(f"t{i}"), "proved", f"proof {i}", {"outcome": "proved"})
                for i in range(WRITERS)
            ]
        )
        held = led[0].result("t9", "p2m-abc123")
        assert held is not None and all(rec == held for rec in recs)
        assert held["text"] == f"proof {held['task'][1:]}"


def test_a_lost_assembly_returns_the_record_written_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    led = Ledger(DirStore(tmp_path / "b"), "env")
    m: Json = {"trial": "t9", "leaf": "p2m-abc123", "gen": 1}
    first: Json = {"outcome": "assembly_failed", "check_outcome": "refused", "detail": "first", "text": "x"}
    assert led.put_assembly("t9", "p2m-abc123", 1, first)
    proved: Json = {"outcome": "proved", "axioms": []}

    def assembly_check(*_a: object) -> tuple[str, None, Json]:
        return ("y", None, proved)

    monkeypatch.setattr(A, "assembly_check", assembly_check)
    r = A.assemble_leaf({}, m, led, no_check, tmp_path / "out", 1, lambda: "now")
    assert r["outcome"] == "assembly_failed" and r["detail"] == "first" and r["attempt"] == 1
    r2 = A.assemble_leaf({}, m, led, no_check, tmp_path / "out2", 2, lambda: "now")
    assert r2["outcome"] == "proved" and led.assembly_at("t9", "p2m-abc123", 1, 2) is not None


class FakeS3(S.S3Store):
    """The harness's S3 store whose requests answer from a script: None writes, a code raises like the harness."""

    def __init__(self, answers: list[int | None]) -> None:
        super().__init__("bucket", "region", "http://127.0.0.1:1")
        self.answers, self.sent = answers, list[Json]()

    def _request(
        self,
        method: str,
        key: str = "",
        query: dict[str, str] | None = None,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
        out: Path | None = None,
    ) -> bytes:
        self.sent.append({"method": method, "key": key, "headers": headers})
        code = self.answers.pop(0)
        if code is not None:
            raise StoreError(f"{method} {key}: HTTP {code} PreconditionFailed")
        return b""


def test_s3_write_once_is_a_conditional_put(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(S, "CONFLICT_WAIT_S", 0)
    st = FakeS3([None])
    assert st.put_new("holes/k/proof.json", b"x")
    assert st.sent == [{"method": "PUT", "key": "holes/k/proof.json", "headers": {"If-None-Match": "*"}}]
    assert not FakeS3([412]).put_new("k", b"x")  # there is one: another writer was first
    st = FakeS3([409, 409, None])  # another conditional put in flight: asked again
    assert st.put_new("k", b"x") and len(st.sent) == 3
    with pytest.raises(StoreError, match="HTTP 403"):
        FakeS3([403]).put_new("k", b"x")
    with pytest.raises(StoreError, match="HTTP 409"):
        FakeS3([409] * S.CONFLICT_TRIES).put_new("k", b"x")


def test_the_runtime_folder_store_refuses_a_bad_key(tmp_path: Path) -> None:
    st = S.DirStore(tmp_path)
    for key in ("/abs", "a/../b", "a/b.part"):
        with pytest.raises(StoreError, match="bad key"):
            st.put_new(key, b"x")
    assert st.put_new("a/b.json", b"x") and not st.put_new("a/b.json", b"y") and st.get("a/b.json") == b"x"
    assert ("put_new", "a/b.json") in st.calls
    assert isinstance(S.open_store({"P2M_S3_DIR": str(tmp_path)}), S.DirStore)
    s3 = S.open_store({"P2M_S3_BUCKET": "b", "P2M_S3_REGION": "r"})
    assert isinstance(s3, S.S3Store) and S.where(s3) == "s3://b"
