# SPDX-License-Identifier: Apache-2.0
# pyright: strict
"""The hole ledger's reads: one store call for an object (a missing key told from a refusal by every store), a folder
listing that walks only the prefix's directory, and a task step's snapshot, which fetches each object once and stays
right through the step's own writes and a write-once it lost."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from aisathome_harness.checkpoint import StoreError

from prove2me_agent.runtime import store as S
from prove2me_agent.runtime.holes import ledger as HL
from prove2me_agent.runtime.holes.ledger import DirStore, Ledger, Memo, Store

Json = dict[str, Any]
T, LEAF = "t9", "p2m-abc123"


class MemStore:
    """A store in a dict that counts its calls and can refuse a read."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.calls: list[tuple[str, str]] = []

    def get(self, key: str) -> bytes:
        self.calls.append(("get", key))
        return self.objects[key]

    def get_or_none(self, key: str) -> bytes | None:
        self.calls.append(("get", key))
        return self.objects.get(key)

    def put(self, key: str, data: bytes) -> None:
        self.calls.append(("put", key))
        self.objects[key] = data

    def put_new(self, key: str, data: bytes) -> bool:
        self.calls.append(("put_new", key))
        if key in self.objects:
            return False
        self.objects[key] = data
        return True

    def list(self, prefix: str) -> list[str]:
        self.calls.append(("list", prefix))
        return sorted(k for k in self.objects if k.startswith(prefix))

    def reads(self) -> int:
        return sum(op in ("get", "list") for op, _ in self.calls)


@pytest.fixture
def mem() -> MemStore:
    return MemStore()


def pair(mem: MemStore) -> tuple[Ledger, Ledger]:
    """(another host's ledger, this step's snapshot) over the same store."""
    other = Ledger(mem, "env")
    return other, other.snapshot()


# ----------------------------------------------------------------------------- one call for an object


def test_a_ledger_read_is_one_store_call(mem: MemStore) -> None:
    led = Ledger(mem, "env")
    assert led.proof("k") is None and mem.calls == [("get", "holes/env/k/proof.json")]
    led.put_proof("k", {"text": "p"})
    mem.calls.clear()
    assert led.proof("k") == {"text": "p"} and mem.calls == [("get", "holes/env/k/proof.json")]
    assert led.statement("k") is None and led.result(T, LEAF) is None and led.assembly_at(T, LEAF, 1, 2) is None
    assert [op for op, _ in mem.calls] == ["get"] * 4


@pytest.mark.parametrize("make", [DirStore, S.DirStore])
def test_a_folder_store_reads_a_missing_key_as_none(tmp_path: Path, make: Callable[[Path], Store]) -> None:
    st = make(tmp_path / "b")
    assert st.get_or_none("a/b.json") is None
    st.put("a/b.json", b"x")
    assert st.get_or_none("a/b.json") == b"x"
    assert st.get_or_none("a/b.json/c") is None  # a file where the key has a folder: no such key
    with pytest.raises((FileNotFoundError, StoreError)):  # `get` still raises as the store does
        st.get("a/none.json")


def test_the_runtime_folder_store_counts_the_read_and_refuses_a_bad_key(tmp_path: Path) -> None:
    st = S.DirStore(tmp_path)
    assert st.get_or_none("a/b") is None and st.calls == [("get", "a/b")]
    for key in ("/abs", "a/../b", "a/b.part"):
        with pytest.raises(StoreError, match="bad key"):
            st.get_or_none(key)


LISTING = "<ListBucketResult>{}<IsTruncated>false</IsTruncated></ListBucketResult>"


class FakeS3(S.S3Store):
    """S3 answering a GET of an object with `get` (bytes, or the error's text after the key) and a listing with
    `listed` (keys, or an error's text)."""

    def __init__(self, get: bytes | str, listed: list[str] | str = "HTTP 403 AccessDenied") -> None:
        super().__init__("bucket", "region", "http://127.0.0.1:1")
        self.answer, self.listed, self.sent = get, listed, list[str]()

    def _request(
        self,
        method: str,
        key: str = "",
        query: dict[str, str] | None = None,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
        out: Path | None = None,
    ) -> bytes:
        self.sent.append("list" if query else "get")
        if query:
            if isinstance(self.listed, str):
                raise StoreError(f"GET bucket: {self.listed}")
            return LISTING.format("".join(f"<Contents><Key>{k}</Key></Contents>" for k in self.listed)).encode()
        if isinstance(self.answer, str):
            raise StoreError(f"{method} {key}: {self.answer}")
        if out is not None:  # the harness's streamed GET: into the file, nothing returned
            out.write_bytes(self.answer)
            return b""
        return self.answer


def test_s3_names_a_missing_key_and_one_get_is_enough() -> None:
    st = FakeS3(b"data")
    assert st.get_or_none("k") == b"data" and st.sent == ["get"]
    st = FakeS3("HTTP 404 NoSuchKey The specified key does not exist.")
    assert st.get_or_none("k") is None and st.sent == ["get"]


def test_s3_a_403_is_missing_only_when_a_listing_says_so() -> None:
    denied = "HTTP 403 AccessDenied Access Denied"
    st = FakeS3(denied, listed=["k2", "kk"])  # a role that may only list by prefix: the key is not there
    assert st.get_or_none("k") is None and st.sent == ["get", "list"]
    with pytest.raises(StoreError, match="GET k: HTTP 403"):  # the key is there and may not be read
        FakeS3(denied, listed=["k", "k2"]).get_or_none("k")
    with pytest.raises(StoreError, match="GET bucket: HTTP 403"):  # nothing may be read: no "not there"
        FakeS3(denied).get_or_none("k")
    with pytest.raises(StoreError, match="NoSuchBucket"):
        FakeS3("HTTP 404 NoSuchBucket", listed="HTTP 404 NoSuchBucket").get_or_none("k")
    st = FakeS3("HTTP 404 ", listed=[])  # a 404 that names no error: the listing says
    assert st.get_or_none("k") is None and st.sent == ["get", "list"]


def test_s3_a_key_written_between_the_read_and_the_listing_is_read_again() -> None:
    class Late(FakeS3):
        """The first GET is refused (the key is not there yet); the key is listed, and the second GET has it."""

        def get(self, key: str) -> bytes:
            if "get" not in self.sent:
                self.sent.append("get")
                raise StoreError(f"GET {key}: HTTP 403 AccessDenied Access Denied")
            return super().get(key)

    st = Late(b"data", listed=["k"])
    assert st.get_or_none("k") == b"data" and st.sent == ["get", "list", "get"]


def test_s3_reads_into_a_file_as_it_reads_into_memory(tmp_path: Path) -> None:
    """`get_file_or_none` is `get_or_none` with the object in a file: the same answers, and no file left behind by a
    read that found nothing or failed."""
    f = tmp_path / "object"
    st = FakeS3(b"data")
    assert st.get_file_or_none("k", f) is True and f.read_bytes() == b"data" and st.sent == ["get"]
    f.write_bytes(b"left by an earlier try")
    st = FakeS3("HTTP 404 NoSuchKey The specified key does not exist.")
    assert st.get_file_or_none("k", f) is False and st.sent == ["get"]
    denied = "HTTP 403 AccessDenied Access Denied"
    st = FakeS3(denied, listed=["k2", "kk"])
    assert st.get_file_or_none("k", f) is False and st.sent == ["get", "list"]
    for store in (FakeS3(denied, listed=["k", "k2"]), FakeS3(denied), FakeS3("HTTP 503 SlowDown", listed=[])):
        f.write_bytes(b"half an object")
        with pytest.raises(StoreError):
            store.get_file_or_none("k", f)
        assert not f.exists()  # what a failed read left is removed

    class Late(FakeS3):
        """The first GET is refused (the key is not there yet); the key is listed, and the second GET has it."""

        def get_file(self, key: str, path: Path) -> None:
            if "get" not in self.sent:
                self.sent.append("get")
                raise StoreError(f"GET {key}: HTTP 403 AccessDenied Access Denied")
            super().get_file(key, path)

    late = Late(b"data", listed=["k"])
    assert late.get_file_or_none("k", f) is True and f.read_bytes() == b"data" and late.sent == ["get", "list", "get"]


def test_the_folder_store_reads_into_a_file(tmp_path: Path) -> None:
    st = S.DirStore(tmp_path / "store")
    st.put("a/b", b"data")
    f = tmp_path / "object"
    assert st.get_file_or_none("a/b", f) is True and f.read_bytes() == b"data"
    assert st.get_file_or_none("a/none", tmp_path / "x") is False and not (tmp_path / "x").exists()
    assert st.get_file_or_none("a/b/c", tmp_path / "x") is False  # a file where the key has a folder
    with pytest.raises(StoreError, match="bad key"):
        st.get_file_or_none("../x", tmp_path / "x")
    with pytest.raises(FileNotFoundError):  # a file that cannot be written is not a missing key
        st.get_file_or_none("a/b", tmp_path / "no-folder" / "x")


def test_s3_any_other_failure_of_a_read_raises() -> None:
    for said in ("HTTP 400 ExpiredToken", "HTTP 401 ", "TimeoutError: timed out (after 4 tries)", "HTTP 503 SlowDown"):
        st = FakeS3(said, listed=[])
        with pytest.raises(StoreError):
            st.get_or_none("k")
        assert st.sent == ["get"]
    with pytest.raises(StoreError):  # another key's error text in this key's name is not this key's answer
        FakeS3("x: HTTP 404 NoSuchKey", listed=["k"]).get_or_none("k")


# ----------------------------------------------------------------------------- a folder's listing


def whole_walk(root: Path, prefix: str) -> list[str]:
    """The listing as a walk of the whole store (what `list_dir` must equal)."""
    files = (p for p in root.rglob("*") if p.is_file() and not p.name.endswith(HL.TMP_SUFFIX))
    return sorted(k for k in (str(p.relative_to(root)) for p in files) if k.startswith(prefix))


KEYS = (
    "holes/env/k1/statement.json",
    "holes/env/k1/attempts/t1.json",
    "holes/env/k1/attempts/t10.json",
    "holes/env/k1/attempts/.t2.json.x.part",
    "holes/env/k10/proof.json",
    "holes/env/by-sig/s1/k1",
    "holes/leaves/t9/p2m-a/gen1.json",
    "holes/leaves/t9/p2m-a/gen1-asm.json",
    "holes/leaves/t9/p2m-a/runs/r.json",
    "holes/leaves/t9/p2m-ab/gen1.json",
    "holesx/y",
    "top.json",
)
PREFIXES = (
    "",
    "h",
    "holes",
    "holes/",
    "holes/env/k1",
    "holes/env/k1/",
    "holes/env/k1/attempts/",
    "holes/env/k1/attempts/t1",
    "holes/env/k1/statement.json",
    "holes/leaves/t9/p2m-a",
    "holes/leaves/t9/p2m-a/gen1",
    "holes/leaves/t9/p2m-a/runs/",
    "holes/none/",
    "holes/env/k1/statement.json/",
    "top.json",
    "zzz",
    "holes//env/",
    "./holes/",
    "/holes/",
    "../",
    "holes/../holes/",
)


@pytest.mark.parametrize("make", [DirStore, S.DirStore])
def test_a_folder_listing_equals_the_whole_walk(tmp_path: Path, make: Callable[[Path], Store]) -> None:
    root = tmp_path / "b"
    assert make(root).list("holes/") == []
    for k in KEYS:
        (root / k).parent.mkdir(parents=True, exist_ok=True)
        (root / k).write_bytes(b"x")
    (root / "holes" / "empty").mkdir()
    st = make(root)
    for prefix in PREFIXES:
        assert st.list(prefix) == whole_walk(root, prefix), prefix
    assert st.list("holes/env/k1/attempts/") == ["holes/env/k1/attempts/t1.json", "holes/env/k1/attempts/t10.json"]
    assert st.list("holes/leaves/t9/p2m-a") == [k for k in sorted(KEYS) if k.startswith("holes/leaves/t9/p2m-a")]


def test_a_folder_listing_walks_only_the_prefixs_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for k in KEYS:
        (tmp_path / k).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / k).write_bytes(b"x")
    walked: list[Path] = []
    rglob = Path.rglob

    def spy(self: Path, pattern: str) -> Any:
        walked.append(self)
        return rglob(self, pattern)

    monkeypatch.setattr(Path, "rglob", spy)
    assert len(DirStore(tmp_path).list("holes/env/k1/attempts/t1")) == 2
    assert S.DirStore(tmp_path).list("holes/leaves/t9/p2m-a/runs/") == ["holes/leaves/t9/p2m-a/runs/r.json"]
    assert DirStore(tmp_path).list("holes/none/x") == []
    assert walked == [tmp_path / "holes/env/k1/attempts", tmp_path / "holes/leaves/t9/p2m-a/runs"]


# ----------------------------------------------------------------------------- the memo


def test_the_memo_answers_again_without_the_store(mem: MemStore) -> None:
    mem.objects.update({"a/1": b"x", "a/2": b"y"})
    mo = Memo(mem)
    for _ in range(3):
        assert mo.get("a/1") == b"x" and mo.get_or_none("a/2") == b"y" and mo.get_or_none("a/3") is None
        assert mo.list("a/") == ["a/1", "a/2"]
    assert mem.calls == [("get", "a/1"), ("get", "a/2"), ("get", "a/3"), ("list", "a/")]
    mo.list("a/").append("mine")  # a caller's change to a listing is its own
    assert mo.list("a/") == ["a/1", "a/2"]


def test_the_memo_never_answers_get_for_a_key_it_saw_missing(mem: MemStore) -> None:
    mo = Memo(mem)
    assert mo.get_or_none("k") is None
    with pytest.raises(KeyError):  # the store's own error, as without the memo
        mo.get("k")
    mem.objects["k"] = b"late"
    assert mo.get_or_none("k") is None  # the step's view, until it forgets
    assert mo.get("k") == b"late" and mo.get_or_none("k") == b"late"


def test_a_write_corrects_the_memo(mem: MemStore) -> None:
    mo = Memo(mem)
    assert mo.get_or_none("a/1") is None and mo.list("a/") == [] and mo.list("a/1") == [] and mo.list("b/") == []
    mo.put("a/1", b"x")
    mem.calls.clear()
    assert mo.get_or_none("a/1") == b"x" and mem.calls == []  # the written bytes, no read
    assert mo.list("a/") == ["a/1"] and mo.list("a/1") == ["a/1"] and mo.list("b/") == []
    assert mem.calls == [("list", "a/"), ("list", "a/1")]  # the listings that name the key, not the other
    mo.put("a/1", b"y")  # a task's own object, written again
    assert mo.get("a/1") == b"y" and mem.objects["a/1"] == b"y"
    assert mo.put_new("a/2", b"z") and mo.get_or_none("a/2") == b"z" and mo.list("a/") == ["a/1", "a/2"]


def test_a_lost_write_once_is_read_from_the_store(mem: MemStore) -> None:
    mo = Memo(mem)
    assert mo.get_or_none("k") is None and mo.list("k") == []
    mem.objects["k"] = b"theirs"  # another host, after this step looked
    assert mo.get_or_none("k") is None
    assert not mo.put_new("k", b"mine")
    assert mo.get_or_none("k") == b"theirs" and mo.list("k") == ["k"] and mem.objects["k"] == b"theirs"
    mo2 = Memo(mem)  # a key never read before the lost write
    assert not mo2.put_new("k", b"mine") and mo2.get("k") == b"theirs"


def test_forget_drops_everything(mem: MemStore) -> None:
    mo = Memo(mem)
    assert mo.get_or_none("k") is None and mo.list("") == []
    mem.objects["k"] = b"x"
    assert mo.get_or_none("k") is None and mo.list("") == []
    mo.forget()
    assert mo.get_or_none("k") == b"x" and mo.list("") == ["k"]


# ----------------------------------------------------------------------------- the snapshot, write path by write path


def test_a_snapshot_is_the_ledger_it_reads(mem: MemStore) -> None:
    legacy: HL.Legacy = lambda lg, t, leaf: lg.manifests_under(t, "old")  # noqa: E731 - a one-line registry
    led = Ledger(mem, "env", prefix="holes/bench/b1/", legacy=legacy)
    led.put_manifest(T, "old", 1, {"gen": 1})
    snap = led.snapshot()
    assert (snap.env, snap.prefix, snap.legacy) == (led.env, led.prefix, led.legacy)
    assert snap.manifests(T, LEAF) == [{"gen": 1}]  # the legacy lookup reads through the snapshot too
    reads = mem.reads()
    assert snap.manifests(T, LEAF) == [{"gen": 1}] and mem.reads() == reads
    led.forget()  # a plain ledger holds nothing


def test_a_snapshots_records_are_the_callers_own(mem: MemStore) -> None:
    led, snap = pair(mem)
    led.put_proof("k", {"text": "p"})
    (snap.proof("k") or {})["text"] = "changed"
    assert snap.proof("k") == {"text": "p"}


def test_put_statement_through_a_snapshot(mem: MemStore) -> None:
    other, snap = pair(mem)
    assert snap.statement("k") is None and snap.same_statement("s") == []
    assert snap.put_statement("k", {"sig_key": "s", "by": "me"})
    reads = mem.reads()
    assert snap.statement("k") == {"sig_key": "s", "by": "me"} and mem.reads() == reads
    assert snap.same_statement("s") == ["k"]
    assert snap.statement("k2") is None and snap.same_statement("s") == ["k"]
    other.put_statement("k2", {"sig_key": "s", "by": "them"})
    assert not snap.put_statement("k2", {"sig_key": "s", "by": "me"})  # lost: the winner's record, and its by-sig key
    assert snap.statement("k2") == {"sig_key": "s", "by": "them"} and snap.same_statement("s") == ["k", "k2"]
    assert other.statement("k") == {"sig_key": "s", "by": "me"}


def test_put_proof_through_a_snapshot(mem: MemStore) -> None:
    other, snap = pair(mem)
    assert snap.proof("k") is None and snap.proof("k2") is None
    assert snap.put_proof("k", {"task": "me"})
    reads = mem.reads()
    assert snap.proof("k") == {"task": "me"} and mem.reads() == reads
    other.put_proof("k2", {"task": "them"})
    assert snap.proof("k2") is None  # this step's view: it looked before the other host wrote
    assert not snap.put_proof("k2", {"task": "me"})
    assert snap.proof("k2") == {"task": "them"} == other.proof("k2")


def test_add_attempt_through_a_snapshot(mem: MemStore) -> None:
    other, snap = pair(mem)
    other.add_attempt("k", "t0", {"task": "t0"})
    assert snap.attempts("k") == [{"task": "t0"}] and snap.attempts("k2") == []
    reads = mem.reads()
    assert snap.attempts("k") == [{"task": "t0"}] and mem.reads() == reads
    snap.add_attempt("k", "t1", {"task": "t1", "n": 1})
    assert snap.attempts("k") == [{"task": "t0"}, {"task": "t1", "n": 1}]
    assert mem.reads() == reads + 1  # the listing again; no object is fetched twice
    snap.add_attempt("k", "t1", {"task": "t1", "n": 2})  # a resumed task writes its own record again
    assert snap.attempts("k") == [{"task": "t0"}, {"task": "t1", "n": 2}] == other.attempts("k")
    other.add_attempt("k", "t2", {"task": "t2"})
    assert len(snap.attempts("k")) == 2
    snap.forget()
    assert len(snap.attempts("k")) == 3


def test_put_manifest_through_a_snapshot(mem: MemStore) -> None:
    other, snap = pair(mem)
    assert snap.manifests(T, LEAF) == [] and snap.trials() == []
    assert snap.put_manifest(T, LEAF, 1, {"gen": 1, "by": "me"})
    assert snap.manifests(T, LEAF) == [{"gen": 1, "by": "me"}] and snap.trials() == [T]
    other.put_manifest(T, LEAF, 2, {"gen": 2, "by": "them"})
    assert len(snap.manifests(T, LEAF)) == 1
    assert not snap.put_manifest(T, LEAF, 2, {"gen": 2, "by": "me"})
    assert snap.manifests_under(T, LEAF) == [{"gen": 1, "by": "me"}, {"gen": 2, "by": "them"}]
    reads = mem.reads()
    assert snap.manifests(T, LEAF)[1]["by"] == "them" and mem.reads() == reads


def test_put_assembly_through_a_snapshot(mem: MemStore) -> None:
    other, snap = pair(mem)
    assert snap.assembly(T, LEAF, 1) is None and snap.assembly_at(T, LEAF, 1, 1) is None
    assert snap.assembly_at(T, LEAF, 1, 2) is None
    assert snap.put_assembly(T, LEAF, 1, {"by": "me"})
    assert snap.assembly_at(T, LEAF, 1, 1) == {"by": "me", "attempt": 1} == snap.assembly(T, LEAF, 1)
    other.put_assembly(T, LEAF, 1, {"by": "them"}, attempt=2)
    assert snap.assembly_at(T, LEAF, 1, 2) is None and (snap.assembly(T, LEAF, 1) or {})["attempt"] == 1
    assert not snap.put_assembly(T, LEAF, 1, {"by": "me"}, attempt=2)
    assert snap.assembly_at(T, LEAF, 1, 2) == {"by": "them", "attempt": 2} == snap.assembly(T, LEAF, 1)


def test_put_result_through_a_snapshot(mem: MemStore) -> None:
    other, snap = pair(mem)
    assert snap.result(T, LEAF) is None and snap.result(T, "p2m-000000") is None
    assert snap.put_result(T, LEAF, {"task": "me"})
    reads = mem.reads()
    assert snap.result(T, LEAF) == {"task": "me"} and mem.reads() == reads
    other.put_result(T, "p2m-000000", {"task": "them"})
    assert snap.result(T, "p2m-000000") is None
    assert not snap.put_result(T, "p2m-000000", {"task": "me"})
    assert snap.result(T, "p2m-000000") == {"task": "them"}


def test_put_outline_run_through_a_snapshot(mem: MemStore) -> None:
    other, snap = pair(mem)
    assert snap.outline_runs(T, LEAF) == [] and snap.manifests(T, LEAF) == []
    snap.put_outline_run(T, LEAF, "s1", {"task": "s1", "model_min": 1})
    assert snap.outline_runs(T, LEAF) == [{"task": "s1", "model_min": 1}]
    snap.put_outline_run(T, LEAF, "s1", {"task": "s1", "model_min": 2})
    assert snap.outline_runs(T, LEAF) == [{"task": "s1", "model_min": 2}] == other.outline_runs(T, LEAF)
    assert snap.manifests(T, LEAF) == []  # a run is no manifest; the leaf folder's listing was read again


def test_a_snapshot_writes_the_bytes_the_ledger_writes(mem: MemStore) -> None:
    plain = MemStore()
    for led in (Ledger(plain, "env"), Ledger(mem, "env").snapshot()):
        led.put_statement("k", {"sig_key": "s", "é": 1})
        led.put_proof("k", {"text": "p"})
        led.add_attempt("k", "t", {"task": "t"})
        led.put_manifest(T, LEAF, 1, {"gen": 1})
        led.put_assembly(T, LEAF, 1, {"outcome": "proved"}, attempt=2)
        led.put_result(T, LEAF, {"outcome": "proved"})
        led.put_outline_run(T, LEAF, "s1", {"task": "s1"})
    assert plain.objects == mem.objects and len(mem.objects) == 8
    assert [c for c in plain.calls if c[0] != "get"] == [c for c in mem.calls if c[0] != "get"]
