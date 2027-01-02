# SPDX-License-Identifier: Apache-2.0
"""The catalog as a snapshot in the store (selection/catalog_store.py), with the selection's other inputs (the
register, the earlier selections, the taken seed): `p2m-select catalog-publish`, and `--catalog-from-store` in
`p2m-select auto` and `p2m-replenish run`, against a fake S3 and the folder store.

The catalog is test_auto's synthetic one; the replenisher's world is test_replenish's (the next trial is t36, and
its clock, T0, is 2000-01-08 09:00 UTC)."""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any, cast

import pytest
from test_auto import NOW, World, tid
from test_replenish import T0, TRIGGER_ONLY, Env, failed_t36, policy_doc, write_policy

from prove2me_agent.replenish import cli as rcli
from prove2me_agent.replenish import policy as RP
from prove2me_agent.replenish import run as R
from prove2me_agent.runtime import store as S
from prove2me_agent.runtime.store import DirStore, StoreError
from prove2me_agent.selection import auto_cli
from prove2me_agent.selection import catalog_store as CS
from prove2me_agent.selection import cli as select_cli

Json = dict[str, Any]
PUBLISHED = "2000-01-08T06:00:00Z"  # three hours before the runs' clock
EXAMPLE_POLICY = Path(__file__).resolve().parents[2] / "examples" / "replenish-policy.json"


class FakeS3(S.S3Store):
    """The runtime's S3 store over a dict: a conditional PUT is refused with 412 when the key is there, a missing key
    is 404 NoSuchKey. Every request is logged with its headers."""

    def __init__(self) -> None:
        super().__init__("example-bucket", "xx-north-1")
        self.objects: dict[str, bytes] = {}
        self.log: list[tuple[str, str, dict[str, str]]] = []
        self.to_file: list[str] = []  # the keys read into a file

    def _request(
        self,
        method: str,
        key: str = "",
        query: dict[str, str] | None = None,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
        out: Path | None = None,
    ) -> bytes:
        h = dict(headers or {})
        self.log.append((method, key, h))
        if method == "PUT":
            if h.get("If-None-Match") == "*" and key in self.objects:
                raise StoreError(f"PUT {key}: HTTP 412 PreconditionFailed")
            self.objects[key] = body
            return b""
        if method == "GET":
            if key not in self.objects:
                raise StoreError(f"GET {key}: HTTP 404 NoSuchKey")
            if out is not None:  # the harness's streamed GET: into the file, nothing returned
                out.write_bytes(self.objects[key])
                self.to_file.append(key)
                return b""
            return self.objects[key]
        raise AssertionError((method, key))


@pytest.fixture
def w(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.delenv("P2M_API_KEY", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    return World(tmp_path)


def publish_to(st: CS.Writer, folder: Path, at: str = PUBLISHED, source: str | None = None) -> Json:
    p = CS.packed(folder)
    return CS.publish(st, p, json.loads((folder / "meta.json").read_text()), at, source, lambda _m: None)


def use_store(monkeypatch: pytest.MonkeyPatch, st: CS.Writer) -> None:
    monkeypatch.setattr(auto_cli, "_open_store", lambda: st)


# ---------------------------------------------------------------------- packing


def test_the_same_catalog_packs_to_the_same_bytes(w: World, tmp_path: Path) -> None:
    a = CS.packed(w.catalog)
    assert CS.packed(w.catalog).sha256 == a.sha256
    copy = tmp_path / "copy"
    shutil.copytree(w.catalog, copy)
    for p in copy.rglob("*"):
        os.utime(p, (1_000_000_000, 1_000_000_000))
        p.chmod(0o700 if p.is_dir() else 0o600)
    b = CS.packed(copy)
    assert b.data == a.data and b.key == f"catalog/sha256-{a.sha256}/catalog.tar.gz"
    assert gzip.decompress(a.data)  # one gzip stream, no time stamp in its header
    assert a.data[4:8] == b"\0\0\0\0"
    with tarfile.open(fileobj=io.BytesIO(a.data), mode="r:gz") as tf:
        ms = tf.getmembers()
    assert [m.name for m in ms if m.isfile()] == sorted(n for n, _ in a.files)
    assert {(m.mtime, m.uid, m.gid, m.uname, m.gname) for m in ms} == {(0, 0, 0, "", "")}
    assert {m.mode for m in ms if m.isfile()} == {0o644} and {m.mode for m in ms if m.isdir()} == {0o755}
    (copy / "meta.json").write_text((copy / "meta.json").read_text() + " ")
    assert CS.packed(copy).sha256 != a.sha256


def test_a_link_in_the_catalog_is_not_packed(w: World) -> None:
    (w.catalog / "rows" / "link.jsonl.gz").symlink_to(w.catalog / "rows" / "2000-01-01-1.jsonl.gz")
    with pytest.raises(CS.CatalogStoreError, match="links are not packed"):
        CS.packed(w.catalog)


# ---------------------------------------------------------------------- publish


def test_publish_writes_the_tarball_then_the_manifest_then_the_pointer_last(
    w: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    s3 = FakeS3()
    use_store(monkeypatch, s3)
    assert select_cli.main(["catalog-publish", "--catalog", str(w.catalog), "--source", "commit 0123abc"]) == 0
    ptr = cast(Json, json.loads(capsys.readouterr().out))
    sha = CS.packed(w.catalog).sha256
    puts = [(k, h) for m, k, h in s3.log if m == "PUT"]
    assert puts == [
        (f"catalog/sha256-{sha}/catalog.tar.gz", {"If-None-Match": "*"}),
        (f"catalog/sha256-{sha}/manifest.json", {"If-None-Match": "*"}),
        ("catalog/latest.json", {}),
    ]
    assert json.loads(s3.objects["catalog/latest.json"]) == ptr
    assert ptr["schema"] == "p2m-catalog-pointer/1" and ptr["sha256"] == sha and ptr["source"] == "commit 0123abc"
    assert ptr["bytes"] == len(s3.objects[ptr["key"]]) and ptr["files"] == 4
    assert CS.parse_time(ptr["published_at"]) is not None and ptr["published_at"].endswith("Z")
    man = cast(Json, json.loads(s3.objects[f"catalog/sha256-{sha}/manifest.json"]))
    assert man["sha256"] == sha and man["catalog"]["complete"] is True and len(man["list"]) == 4
    assert {x["path"] for x in man["list"]} == {"meta.json", "readings/2000-01-1.jsonl", "rows/2000-01-01-1.jsonl.gz",
                                                "status/2000-01-1.jsonl"}  # fmt: skip


def test_a_snapshot_already_there_is_kept_and_the_pointer_moves(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = FakeS3()
    use_store(monkeypatch, s3)
    first = publish_to(s3, w.catalog, at="2000-01-01T00:00:00Z")
    tar = s3.objects[first["key"]]
    s3.log.clear()
    second = publish_to(s3, w.catalog, at="2000-01-02T00:00:00Z")
    assert second["sha256"] == first["sha256"] and s3.objects[first["key"]] is tar
    assert [(m, k) for m, k, _h in s3.log] == [  # both write-once puts met their object (412): fine
        ("PUT", first["key"]),
        ("PUT", CS.manifest_key(first["sha256"])),
        ("PUT", "catalog/latest.json"),
    ]
    assert json.loads(s3.objects["catalog/latest.json"])["published_at"] == "2000-01-02T00:00:00Z"


def test_a_failed_tarball_write_leaves_the_pointer_alone(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = FakeS3()
    s3.objects["catalog/latest.json"] = b"old"
    real = s3._request  # pyright: ignore[reportPrivateUsage]

    def refuse(method: str, key: str = "", *a: Any, **k: Any) -> bytes:
        if method == "PUT" and key.endswith(".tar.gz"):
            raise StoreError(f"PUT {key}: HTTP 403 AccessDenied")
        return real(method, key, *a, **k)

    monkeypatch.setattr(s3, "_request", refuse)
    use_store(monkeypatch, s3)
    with pytest.raises(SystemExit, match=r"catalog-publish: StoreError: .*403"):
        select_cli.main(["catalog-publish", "--catalog", str(w.catalog)])
    assert s3.objects == {"catalog/latest.json": b"old"}


def test_a_dry_run_packs_and_writes_nothing(
    w: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_store() -> CS.Writer:
        raise AssertionError("a dry run opens no store")

    monkeypatch.setattr(auto_cli, "_open_store", no_store)
    assert select_cli.main(["catalog-publish", "--catalog", str(w.catalog), "--dry-run"]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)["sha256"] == CS.packed(w.catalog).sha256 and "nothing written" in out.err


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"complete": False}, "has no finished refresh"),
        ({"rev": "0" * 40}, "lists environment 0000"),
        (None, "has no finished refresh"),
    ],
)
def test_publish_refuses_a_catalog_auto_cannot_read(
    w: World, monkeypatch: pytest.MonkeyPatch, change: Json | None, said: str
) -> None:
    use_store(monkeypatch, FakeS3())
    meta = w.catalog / "meta.json"
    if change is None:
        meta.unlink()
    else:
        meta.write_text(json.dumps({**json.loads(meta.read_text()), **change}))
    with pytest.raises(SystemExit, match=f"catalog-publish: .*{said}"):
        select_cli.main(["catalog-publish", "--catalog", str(w.catalog)])


def test_publish_refuses_unreadable_readings_and_a_missing_folder(w: World, tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="at most 200"):
        select_cli.main(["catalog-publish", "--catalog", str(w.catalog), "--source", "x" * 201, "--dry-run"])
    with pytest.raises(SystemExit, match="is not a folder"):
        select_cli.main(["catalog-publish", "--catalog", str(tmp_path / "none"), "--dry-run"])
    (w.catalog / "readings" / "2000-02-1.jsonl").write_text("{not json\n")
    with pytest.raises(SystemExit, match=r"catalog-publish: .*not a readings file"):
        select_cli.main(["catalog-publish", "--catalog", str(w.catalog), "--dry-run"])


# ---------------------------------------------------------------------- reading


def test_a_published_catalog_reads_back_the_same(w: World, tmp_path: Path) -> None:
    for st in (FakeS3(), DirStore(tmp_path / "store")):
        ptr = publish_to(st, w.catalog, source="abc")
        dest = tmp_path / f"got-{type(st).__name__}"
        got = CS.fetch(st, dest, dt.datetime(2000, 1, 8, 9, 30, tzinfo=dt.UTC))
        assert got.folder == dest and got.pointer == ptr and got.age_h == 3.5 and got.label == ptr["sha256"][:12]
        assert CS.files_of(dest) == CS.files_of(w.catalog)
        assert got.record() == {
            "sha256": ptr["sha256"],
            "key": ptr["key"],
            "published_at": PUBLISHED,
            "age_h": 3.5,
            "files": 4,
            "source": "abc",
        }


def leftovers(folder: Path) -> list[str]:
    """The downloads a fetch left beside the folders it unpacked into (none, whatever happened)."""
    return sorted(p.name for p in folder.rglob("*.part"))


def test_a_tarball_goes_from_the_store_to_a_file_never_into_memory(w: World, tmp_path: Path) -> None:
    """The fetch asks the store for the pointer's bytes only: each tarball is read into a file beside the folder it
    unpacks into, hashed and unpacked from there in pieces, and the file is removed."""

    class Dir(DirStore):
        def get_or_none(self, key: str) -> bytes | None:
            assert key == CS.POINTER_KEY, f"{key} was read into memory"
            return super().get_or_none(key)

    class S3(FakeS3):
        def get(self, key: str) -> bytes:
            assert key == CS.POINTER_KEY, f"{key} was read into memory"
            return super().get(key)

    for st in (S3(), Dir(tmp_path / "store")):
        inputs = CS.packed_inputs(b"", None, ["t1"])
        ptr = CS.publish(st, CS.packed(w.catalog), None, PUBLISHED, None, lambda _m: None, inputs)
        out = tmp_path / type(st).__name__
        got = CS.fetch(st, out / "catalog", T0, out / "inputs")
        assert CS.files_of(out / "catalog") == CS.files_of(w.catalog)
        assert got.inputs == out / "inputs" and (out / "inputs" / CS.TAKEN_SEED).read_bytes() == CS.seed_bytes(["t1"])
        assert sorted(p.name for p in out.iterdir()) == ["catalog", "inputs"] and leftovers(tmp_path) == []
        if isinstance(st, FakeS3):
            assert st.to_file == [ptr["key"], ptr["inputs"]["key"]]


def test_a_snapshot_is_unpacked_a_piece_at_a_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Members larger than a piece, and the size limit met exactly, through both forms of unpack."""
    monkeypatch.setattr(CS, "CHUNK", 7)
    body = bytes(range(256)) * 3
    data = tar_of([reg("rows/a", body), ("rows/deep", tarfile.DIRTYPE, "", b""), reg("rows/deep/b", b""), reg("c")])
    size = len(gzip.decompress(data))
    f = tmp_path / "snapshot.tar.gz"
    f.write_bytes(data)
    for n, names in enumerate((CS.unpack(data, tmp_path / "a", size), CS.unpack_file(f, tmp_path / "b", size))):
        dest = tmp_path / "ab"[n]
        assert names == ["rows/a", "rows/deep/b", "c"]
        assert (dest / "rows" / "a").read_bytes() == body and (dest / "rows" / "deep" / "b").read_bytes() == b""
        assert (dest / "c").read_bytes() == b"x"
    with pytest.raises(CS.CatalogStoreError, match=f"unpacks to more than {size - 1} bytes"):
        CS.unpack_file(f, tmp_path / "over", size - 1)
    assert not (tmp_path / "over").exists()


def test_a_fetched_tarball_meets_the_same_checks(w: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tarball the pointer names truly (its size and sha256) is still refused when it is unsafe, too large or holds
    too many files, and a fetch that is refused leaves neither a folder nor its download."""
    st, out = DirStore(tmp_path / "store"), tmp_path / "out"

    def point_at(data: bytes) -> None:
        sha = hashlib.sha256(data).hexdigest()
        st.put(CS.tar_key(sha), data)
        ptr = {"schema": CS.POINTER_SCHEMA, "sha256": sha, "key": CS.tar_key(sha), "bytes": len(data), "files": 1}
        st.put(CS.POINTER_KEY, json.dumps({**ptr, "published_at": PUBLISHED}).encode())

    for n, (members, said) in enumerate(
        (
            ([reg("rows/../../x")], "unsafe path"),
            ([("rows/link", tarfile.SYMTYPE, "/etc/passwd", b"")], "not a regular file"),
            ([reg("meta.json"), reg("meta.json")], "in the archive twice"),
        )
    ):
        point_at(tar_of(members))
        with pytest.raises(CS.CatalogStoreError, match=said):
            CS.fetch(st, out / f"bad{n}" / "catalog", T0)
        assert list((out / f"bad{n}").iterdir()) == []
    point_at(b"not gzip at all")
    with pytest.raises(CS.CatalogStoreError, match="not a gzip archive"):
        CS.fetch(st, out / "plain" / "catalog", T0)
    point_at(gzip.compress(b"gzip, but no tar inside" * 40, mtime=0))
    with pytest.raises(CS.CatalogStoreError, match="not a tar archive"):
        CS.fetch(st, out / "notar" / "catalog", T0)
    point_at(tar_of([reg("rows/big", b"\0" * 100_000)]))
    monkeypatch.setattr(CS, "MAX_UNPACKED_BYTES", 50_000)
    monkeypatch.setattr(CS, "MAX_FILES", 4)
    with pytest.raises(CS.CatalogStoreError, match="unpacks to more than 50000 bytes"):
        CS.fetch(st, out / "big" / "catalog", T0)
    point_at(tar_of([reg(f"f{i}") for i in range(5)]))
    with pytest.raises(CS.CatalogStoreError, match="holds 5 files, over 4"):
        CS.fetch(st, out / "many" / "catalog", T0)
    assert leftovers(tmp_path) == [] and not list(out.glob("*/catalog"))


def test_a_missing_pointer_or_tarball_is_a_loud_failure(w: World, tmp_path: Path) -> None:
    st = DirStore(tmp_path / "store")
    with pytest.raises(CS.CatalogStoreError, match=r"no catalog/latest\.json in the store"):
        CS.fetch(st, tmp_path / "a", T0)
    ptr = publish_to(st, w.catalog)
    (st.root / ptr["key"]).unlink()
    with pytest.raises(CS.CatalogStoreError, match=r"named by catalog/latest\.json but not in the store"):
        CS.fetch(st, tmp_path / "b", T0)
    assert not (tmp_path / "a").exists() and not (tmp_path / "b").exists() and leftovers(tmp_path) == []


def test_a_tarball_that_is_not_the_pointers_is_refused(w: World, tmp_path: Path) -> None:
    st = DirStore(tmp_path / "store")
    ptr = publish_to(st, w.catalog)
    tar = st.root / ptr["key"]
    good = tar.read_bytes()
    tar.write_bytes(good[:-1] + bytes([good[-1] ^ 1]))
    with pytest.raises(CS.CatalogStoreError, match="its sha256 is not the pointer's"):
        CS.fetch(st, tmp_path / "a", T0)
    tar.write_bytes(good + b"\0")
    with pytest.raises(CS.CatalogStoreError, match="bytes, the pointer says"):
        CS.fetch(st, tmp_path / "b", T0)
    tar.write_bytes(good)
    for bad, said in (
        ({**ptr, "key": "elsewhere/catalog.tar.gz"}, "is not catalog/sha256-"),
        ({**ptr, "sha256": "x" * 64}, "is not a sha256"),
        ({**ptr, "schema": "other/1"}, "schema 'other/1'"),
        ({**ptr, "published_at": "soon"}, "is not a time"),
        ({**ptr, "files": 0}, "files 0 is not a positive count"),
        ({**ptr, "files": ptr["files"] + 1}, "files, the pointer says"),
    ):
        st.put("catalog/latest.json", json.dumps(bad).encode())
        with pytest.raises(CS.CatalogStoreError, match=said):
            CS.fetch(st, tmp_path / "c" / said[:4], T0)
    st.put("catalog/latest.json", b"[1]")
    with pytest.raises(CS.CatalogStoreError, match="not an object"):
        CS.fetch(st, tmp_path / "d", T0)
    assert leftovers(tmp_path) == []  # a refused download is removed, like one that was unpacked


Member = tuple[str, bytes, str, bytes]  # name, type, link target, data


def tar_of(members: list[Member]) -> bytes:
    """A gzip'd tar of the members as given (made by hand: `pack` never writes an unsafe one)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, kind, target, data in members:
            ti = tarfile.TarInfo(name)
            ti.type, ti.linkname, ti.size = kind, target, len(data) if kind == tarfile.REGTYPE else 0
            tf.addfile(ti, io.BytesIO(data) if kind == tarfile.REGTYPE else None)
    return gzip.compress(buf.getvalue(), mtime=0)


def reg(name: str, data: bytes = b"x") -> Member:
    return (name, tarfile.REGTYPE, "", data)


@pytest.mark.parametrize(
    ("members", "said"),
    [
        ([reg("/etc/x")], "unsafe path"),
        ([reg("rows/../../x")], "unsafe path"),
        ([reg("./meta.json")], "unsafe path"),
        ([reg("a\\b")], "unsafe path"),
        ([("rows/link", tarfile.SYMTYPE, "/etc/passwd", b"")], "not a regular file"),
        ([reg("meta.json"), ("rows/hard", tarfile.LNKTYPE, "meta.json", b"")], "not a regular file"),
        ([("dev", tarfile.CHRTYPE, "", b"")], "not a regular file"),
        ([("fifo", tarfile.FIFOTYPE, "", b"")], "not a regular file"),
        ([reg("meta.json"), reg("meta.json")], "in the archive twice"),
    ],
)
def test_an_unsafe_archive_is_refused_before_anything_is_written(
    members: list[Member], said: str, tmp_path: Path
) -> None:
    with pytest.raises(CS.CatalogStoreError, match=said):
        CS.unpack(tar_of(members), tmp_path / "x")
    (tmp_path / "snapshot.tar.gz").write_bytes(tar_of(members))
    with pytest.raises(CS.CatalogStoreError, match=said):  # and from a file, as a fetch unpacks it
        CS.unpack_file(tmp_path / "snapshot.tar.gz", tmp_path / "x")
    assert not (tmp_path / "x").exists()


def test_an_oversized_archive_is_refused(tmp_path: Path) -> None:
    big = tar_of([reg("rows/big", b"\0" * 100_000)])
    with pytest.raises(CS.CatalogStoreError, match="unpacks to more than 50000 bytes"):
        CS.unpack(big, tmp_path / "x", max_bytes=50_000)
    many = tar_of([reg(f"f{i}") for i in range(5)])
    with pytest.raises(CS.CatalogStoreError, match="holds 5 files, over 4"):
        CS.unpack(many, tmp_path / "y", max_files=4)
    with pytest.raises(CS.CatalogStoreError, match="not a gzip archive"):
        CS.unpack(b"plain bytes", tmp_path / "z")
    assert not any((tmp_path / n).exists() for n in "xyz")
    assert CS.unpack(big, tmp_path / "ok") == ["rows/big"]
    with pytest.raises(CS.CatalogStoreError, match=r"could not be unpacked .*FileExistsError"):
        CS.unpack(big, tmp_path / "ok")  # a folder already there: the module's error, not a bare OSError


# ---------------------------------------------------------------------- p2m-select auto


def from_store_argv(w: World, *extra: str) -> list[str]:
    argv = w.argv(*extra)
    i = argv.index("--catalog")
    return [*argv[:i], "--catalog-from-store", *argv[i + 2 :]]


def test_auto_reads_the_catalog_from_the_store_and_records_it(
    w: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st = DirStore(tmp_path / "store")
    ptr = publish_to(st, w.catalog, source="abc")
    use_store(monkeypatch, st)
    assert select_cli.main(w.argv("--dry-run")) == 0
    by_folder = w.report()
    shutil.rmtree(w.out)
    assert select_cli.main(from_store_argv(w, "--dry-run")) == 0
    rep = w.report()
    assert rep["catalog_store"] == {
        "sha256": ptr["sha256"],
        "key": ptr["key"],
        "published_at": PUBLISHED,
        "age_h": 3.0,  # NOW, 09:00, against 06:00
        "files": 4,
        "source": "abc",
    }
    assert "catalog_store" not in by_folder
    assert {k: v for k, v in rep.items() if k != "catalog_store"} == by_folder  # the same selection
    assert NOW.startswith("2000-01-08T09:00")


def test_auto_from_the_store_fails_loudly_and_takes_one_source(
    w: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st = DirStore(tmp_path / "store")
    use_store(monkeypatch, st)
    with pytest.raises(SystemExit, match=r"auto: the catalog from the store: CatalogStoreError: no catalog/latest"):
        select_cli.main(from_store_argv(w, "--dry-run"))
    assert not w.out.exists()
    with pytest.raises(SystemExit) as e:  # argparse: one source
        select_cli.main([*w.argv("--dry-run"), "--catalog-from-store"])
    assert e.value.code == 2
    with pytest.raises(SystemExit, match="--catalog-pointer records"):
        select_cli.main(from_store_argv(w, "--dry-run", "--catalog-pointer", str(tmp_path / "p.json")))


def test_auto_records_the_pointer_a_folder_came_by(w: World, tmp_path: Path) -> None:
    ptr = CS.pointer(CS.packed(w.catalog), PUBLISHED, None)
    (tmp_path / "p.json").write_text(json.dumps(ptr))
    assert select_cli.main(w.argv("--dry-run", "--catalog-pointer", str(tmp_path / "p.json"))) == 0
    assert w.report()["catalog_store"]["age_h"] == 3.0 and "source" not in w.report()["catalog_store"]
    shutil.rmtree(w.out)
    (tmp_path / "p.json").write_text("{}")
    with pytest.raises(SystemExit, match=r"--catalog-pointer: .*schema"):
        select_cli.main(w.argv("--dry-run", "--catalog-pointer", str(tmp_path / "p.json")))


# ---------------------------------------------------------------------- p2m-replenish run


@pytest.fixture
def env(w: World, tmp_path: Path) -> Env:
    return Env(w, tmp_path)


def test_a_run_selects_from_the_stores_catalog_and_records_it(env: Env) -> None:
    ptr = publish_to(env.store, env.w.catalog)
    code, rep = env.run(catalog=None, catalog_from_store=True)
    assert code == 0 and rep["decision"] == "post" and rep["trial"] == "t36", rep
    assert rep["catalog_store"]["sha256"] == ptr["sha256"] and rep["catalog_store"]["age_h"] == 3.0
    assert f" catalog={ptr['sha256'][:12]} catalog_age_h=3 reason=" in rep["line"]
    run = env.w.tmp / "run1"
    auto_json = cast(Json, json.loads((run / "root-t36-run1" / "auto.json").read_text()))
    assert auto_json["catalog_store"] == rep["catalog_store"]  # the selection records the same snapshot
    assert not [d for d in run.glob("catalog-*") if d.is_dir()]  # the fetched folder is gone once auto read it
    assert json.loads((run / "catalog-pointer.json").read_text()) == ptr


@pytest.mark.skipif(not Path("/proc/self/status").is_file(), reason="the memory line reads /proc")
def test_a_run_says_its_memory_after_each_phase(env: Env, capsys: pytest.CaptureFixture[str]) -> None:
    publish_to(env.store, env.w.catalog)
    cache = env.w.tmp / "cache"
    cache.mkdir()
    code, rep = env.run(catalog=None, catalog_from_store=True, cache=cache)
    assert code == 0 and rep["decision"] == "post", rep

    def phases(lines: list[str], who: str) -> list[str]:
        mine = [ln for ln in lines if ln.startswith(f"{who}: mem phase=")]
        assert all(" rss_mb=" in ln and " hwm_mb=" in ln for ln in mine), mine
        return [ln.split()[2].removeprefix("phase=") for ln in mine]

    assert phases(env.lines, "replenish") == [
        "trigger",
        "catalog-fetch",
        "selected",
        "packed-screened",
        "uploaded",
        "posted",
    ]
    err = capsys.readouterr().err.splitlines()
    assert phases(err, "auto") == ["inputs", "caches", "new-half", "retries", "root-written"]
    caches = next(ln for ln in err if ln.startswith("auto: mem phase=caches "))
    assert " lookup_cache_bytes=" not in caches  # no cache file yet: no size to say
    code, rep = env.run(trigger_only=True)  # a run that only decides says the one line
    assert code == 0 and phases(env.lines, "replenish")[6:] == ["trigger"]


def test_a_run_with_no_snapshot_or_a_bad_one_is_an_error(env: Env) -> None:
    code, rep = env.run(catalog=None, catalog_from_store=True)
    assert code == 1 and rep["decision"] == "error" and "no catalog/latest.json in the store" in rep["reason"]
    assert rep["trial"] == "t36" and env.api.campaigns == {} and " catalog=- catalog_age_h=- " in rep["line"]
    ptr = publish_to(env.store, env.w.catalog)
    (env.store.root / ptr["key"]).write_bytes(b"\x1f\x8b not the snapshot")
    code, rep = env.run(catalog=None, catalog_from_store=True)
    assert code == 1 and rep["decision"] == "error" and "bytes, the pointer says" in rep["reason"]
    assert env.api.campaigns == {} and not [d for d in (env.w.tmp / "run2").glob("catalog-*") if d.is_dir()]


def test_a_catalog_older_than_the_policy_allows_stops_the_run(env: Env, tmp_path: Path) -> None:
    publish_to(env.store, env.w.catalog)
    doc = policy_doc(tmp_path)
    doc["limits"]["catalog_max_age_h"] = 2
    env.policy.write_text(json.dumps(doc))
    assert RP.load(env.policy).catalog_max_age_h == 2.0
    code, rep = env.run(catalog=None, catalog_from_store=True)
    assert code == 1 and rep["decision"] == "error", rep
    assert rep["reason"] == f"the catalog in the store is 3 h old (published {PUBLISHED}), over catalog_max_age_h 2"
    assert rep["catalog_store"]["age_h"] == 3.0 and "catalog_age_h=3 " in rep["line"] and env.api.campaigns == {}
    assert not (env.w.tmp / "run1" / "root-t36-run1").exists()  # stopped before the selection
    doc["limits"]["catalog_max_age_h"] = 4
    env.policy.write_text(json.dumps(doc))
    code, rep = env.run(catalog=None, catalog_from_store=True)
    assert code == 0 and rep["decision"] == "post", rep


def test_catalog_max_age_h_is_optional_and_unset_in_the_example(tmp_path: Path) -> None:
    assert RP.load(write_policy(tmp_path)).catalog_max_age_h is None
    limits = RP.schema()["properties"]["limits"]
    assert "catalog_max_age_h" in limits["properties"] and "catalog_max_age_h" not in limits["required"]
    assert "catalog_max_age_h" not in json.loads(EXAMPLE_POLICY.read_text())["limits"]
    doc = policy_doc(tmp_path)
    doc["limits"]["catalog_max_age_h"] = 0
    (tmp_path / "p.json").write_text(json.dumps(doc))
    with pytest.raises(RP.PolicyError, match="limits/catalog_max_age_h"):
        RP.load(tmp_path / "p.json")


def test_a_run_that_does_not_select_reads_no_catalog(env: Env) -> None:
    code, rep = env.run(catalog=None, catalog_from_store=True, hold="maintenance")
    assert code == 0 and rep["decision"] == "hold" and "catalog_store" not in rep
    assert " catalog=- catalog_age_h=- " in rep["line"]


def test_the_cli_takes_one_catalog_source(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[R.Args] = []

    def fake(a: R.Args, d: R.Deps) -> int:
        seen.append(a)
        return 0

    monkeypatch.setattr(R, "run", fake)
    pol = str(write_policy(tmp_path))
    assert rcli.main(["run", "--policy", pol, "--out", "o", "--catalog-from-store"]) == 0
    assert seen[-1].catalog_from_store and seen[-1].catalog is None
    assert rcli.main(["run", "--policy", pol, "--out", "o", "--catalog", "c"]) == 0
    assert not seen[-1].catalog_from_store
    with pytest.raises(SystemExit) as e:
        rcli.main(["run", "--policy", pol, "--out", "o", "--catalog", "c", "--catalog-from-store"])
    assert e.value.code == 2


def test_trigger_only_with_the_store_flag_needs_no_store_and_no_harness(tmp_path: Path) -> None:
    script = TRIGGER_ONLY.replace('["run", "--trigger-only",', '["run", "--trigger-only", "--catalog-from-store",')
    assert script != TRIGGER_ONLY
    pol = write_policy(tmp_path, approved=None)
    r = subprocess.run(
        [sys.executable, "-c", script, str(pol), str(tmp_path / "out")],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
        env={k: v for k, v in os.environ.items() if not k.startswith("P2M_S3_")},
    )
    assert r.returncode == 0, r.stderr
    assert "decision=post trial=- " in r.stdout and "catalog=- catalog_age_h=- " in r.stdout
    assert "(trigger only)" in r.stdout


def test_the_manifest_hashes_every_file(w: World) -> None:
    p = CS.packed(w.catalog)
    man = CS.manifest(p, {"asof": "x", "rev": "y", "complete": True, "rows": 8})
    assert man["catalog"] == {"asof": "x", "rev": "y", "complete": True}
    assert all(x["sha256"] == hashlib.sha256((w.catalog / x["path"]).read_bytes()).hexdigest() for x in man["list"])


# ---------------------------------------------------------------------- the selection's other inputs


def seed_file(w: World, ids: list[str]) -> Path:
    p = w.tmp / "seed.json"
    p.write_text(json.dumps(ids))
    return p


def publish_all(st: CS.Writer, w: World, taken: list[str] | None = None, at: str = PUBLISHED) -> Json:
    reg = (w.root / "leaves.jsonl").read_bytes()
    inputs = CS.packed_inputs(reg, w.root / "raw", taken)
    p = CS.packed(w.catalog)
    meta = json.loads((w.catalog / "meta.json").read_text())
    return CS.publish(st, p, meta, at, None, lambda _m: None, inputs)


def bare_store_argv(w: World, *extra: str) -> list[str]:
    """`auto --catalog-from-store` with no --registry and no --selections: the snapshot gives them."""
    argv = from_store_argv(w, *extra)
    for flag in ("--registry", "--selections"):
        i = argv.index(flag)
        argv = [*argv[:i], *argv[i + 2 :]]
    return argv


def test_the_inputs_hold_only_what_auto_reads_and_pack_the_same_way(w: World, tmp_path: Path) -> None:
    raw = w.root / "raw"
    (raw / "2000-01-01" / "api_pages.json.gz").write_bytes(b"a trial's other files")
    (raw / "2000-01-09").mkdir()  # a folder without a selection.json: not a selection
    (raw / "2000-01-09" / "summary.json").write_text("{}")
    (raw / "notes.md").write_text("x")
    names = [n for n, _ in CS.selection_files(raw)]
    want = sorted(
        f"selections/{p.relative_to(raw).as_posix()}"
        for p in raw.rglob("*")
        if p.is_file() and (p.name == "selection.json" or "mirror" in p.relative_to(raw).parts)
    )
    assert sorted(names) == want and len({n.split("/")[1] for n in names}) == 5
    a = CS.packed_inputs(b"{}\n", raw, ["b", "a", "a"])
    assert a.key == f"catalog/sha256-{a.sha256}/inputs.tar.gz" and a.data[4:8] == b"\0\0\0\0"
    assert dict(a.files)["taken-seed.json"] == b'[\n"a",\n"b"\n]\n'  # export-taken's format
    copy = tmp_path / "copy"
    shutil.copytree(raw, copy)
    for p in copy.rglob("*"):
        os.utime(p, (1_000_000_000, 1_000_000_000))
    assert CS.packed_inputs(b"{}\n", copy, ["a", "b"]).data == a.data
    assert CS.parts_of([n for n, _ in a.files]) == ["registry", "selections", "taken_seed"]
    (copy / "2000-01-01" / "mirror" / "link.lean").symlink_to(copy / "2000-01-01" / "selection.json")
    with pytest.raises(CS.CatalogStoreError, match="links are not packed"):
        CS.selection_files(copy)
    with pytest.raises(CS.CatalogStoreError, match=r"no <name>/selection\.json"):
        CS.selection_files(tmp_path / "copy" / "2000-01-09")
    with pytest.raises(CS.CatalogStoreError, match="no input to pack"):
        CS.packed_inputs(None, None, None)


def test_publish_writes_the_inputs_after_the_catalog_and_before_the_pointer(
    w: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    s3 = FakeS3()
    use_store(monkeypatch, s3)
    seed = seed_file(w, [tid(1)])
    args = ["catalog-publish", "--catalog", str(w.catalog), "--registry", str(w.root / "leaves.jsonl")]
    args += ["--selections", str(w.root / "raw"), "--taken-seed", str(seed)]
    assert select_cli.main(args) == 0
    ptr = cast(Json, json.loads(capsys.readouterr().out))
    sha = CS.packed(w.catalog).sha256
    inp = CS.packed_inputs((w.root / "leaves.jsonl").read_bytes(), w.root / "raw", [tid(1)])
    assert [k for m, k, _h in s3.log if m == "PUT"] == [
        f"catalog/sha256-{sha}/catalog.tar.gz",
        f"catalog/sha256-{sha}/manifest.json",
        f"catalog/sha256-{inp.sha256}/inputs.tar.gz",
        f"catalog/sha256-{inp.sha256}/manifest.json",
        "catalog/latest.json",
    ]
    assert ptr["schema"] == "p2m-catalog-pointer/1" and ptr["sha256"] == sha
    assert ptr["inputs"] == {
        "sha256": inp.sha256,
        "key": inp.key,
        "bytes": len(inp.data),
        "files": len(inp.files),
        "parts": ["registry", "selections", "taken_seed"],
    }
    man = cast(Json, json.loads(s3.objects[f"catalog/sha256-{inp.sha256}/manifest.json"]))
    assert man["schema"] == "p2m-selection-inputs-manifest/1" and len(man["list"]) == len(inp.files)
    assert select_cli.main([*args, "--dry-run"]) == 0  # the same bytes again: the same snapshot
    out = capsys.readouterr()
    assert json.loads(out.out)["inputs"] == ptr["inputs"] and "inputs (registry, selections, taken_seed)" in out.err


def test_publish_packs_the_states_taken_and_refuses_inputs_auto_cannot_read(
    w: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / "history.json.gz").write_bytes(gzip.compress(json.dumps({"taken": [tid(2), tid(1)]}).encode()))
    base = ["catalog-publish", "--catalog", str(w.catalog), "--dry-run"]
    assert select_cli.main([*base, "--state", str(state)]) == 0
    assert json.loads(capsys.readouterr().out)["inputs"]["parts"] == ["taken_seed"]
    with pytest.raises(SystemExit) as e:  # argparse: one seed
        select_cli.main([*base, "--state", str(state), "--taken-seed", str(seed_file(w, []))])
    assert e.value.code == 2
    bad_reg = tmp_path / "leaves.jsonl"
    bad_reg.write_text("{not json\n")
    bad_seed = seed_file(w, [])
    bad_seed.write_text('{"taken": []}')
    bad_sel = tmp_path / "raw" / "2000-01-01"
    bad_sel.mkdir(parents=True)
    (bad_sel / "selection.json").write_text("[1]")
    for flag, path, said in (
        ("--registry", bad_reg, "the inputs: "),
        ("--registry", tmp_path / "none.jsonl", "the inputs: .*No such file"),
        ("--taken-seed", bad_seed, "not a JSON list of theorem ids"),
        ("--selections", tmp_path / "raw", "selection.json: not an object"),
        ("--selections", tmp_path / "none", "not a folder"),
        ("--state", tmp_path, "no history.json.gz"),
    ):
        with pytest.raises(SystemExit, match=f"catalog-publish: .*{said}"):
            select_cli.main([*base, flag, str(path)])


def test_auto_takes_the_inputs_it_was_not_given_from_the_snapshot(
    w: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st = DirStore(tmp_path / "store")
    ptr = publish_all(st, w, taken=[tid(1)])
    use_store(monkeypatch, st)
    seed = seed_file(w, [tid(1)])
    assert select_cli.main(w.argv("--dry-run", "--taken-seed", str(seed))) == 0
    by_folder = w.report()
    shutil.rmtree(w.out)
    assert select_cli.main(bare_store_argv(w, "--dry-run")) == 0
    rep = w.report()
    assert rep["catalog_store"]["inputs"] == {
        **{k: ptr["inputs"][k] for k in ("sha256", "key", "files", "parts")},
        "used": ["registry", "selections", "taken_seed"],
    }
    assert {k: v for k, v in rep.items() if k != "catalog_store"} == by_folder  # the same selection
    assert rep["taken"]["only_in_old_state"] == [tid(1)]
    shutil.rmtree(w.out)
    # Given flags win: the register and the seed given here, the selections from the snapshot.
    other = seed_file(w, [])
    argv = bare_store_argv(w, "--dry-run", "--registry", str(w.root / "leaves.jsonl"), "--taken-seed", str(other))
    assert select_cli.main(argv) == 0
    rep = w.report()
    assert rep["catalog_store"]["inputs"]["used"] == ["selections"] and rep["taken"]["only_in_old_state"] == []


def test_a_root_written_from_the_snapshots_inputs_is_the_folders(
    w: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st = DirStore(tmp_path / "store")
    publish_all(st, w)
    use_store(monkeypatch, st)
    replay = ("--replay", "--recheck-from", str(w.recorded()))

    def tree() -> dict[str, bytes]:
        return {p.relative_to(w.out).as_posix(): p.read_bytes() for p in w.out.rglob("*") if p.is_file()}

    assert select_cli.main(w.argv(*replay)) == 0
    by_folder = tree()
    shutil.rmtree(w.out)
    assert select_cli.main(bare_store_argv(w, *replay)) == 0
    by_store = tree()
    assert by_store.keys() == by_folder.keys() and any(k.startswith("raw/2000-01-05-t35mh/mirror/") for k in by_store)
    assert {k: v for k, v in by_store.items() if k != "auto.json"} == {
        k: v for k, v in by_folder.items() if k != "auto.json"
    }


def test_a_pointer_whose_inputs_do_not_check_out_is_refused(w: World, tmp_path: Path) -> None:
    st = DirStore(tmp_path / "store")
    ptr = publish_all(st, w)
    inp = cast(Json, ptr["inputs"])
    got = CS.fetch(st, tmp_path / "plain", T0)  # inputs not asked for: the catalog alone
    assert got.inputs is None and got.take(registry=None, selections=None, taken=False) == {}
    cases: list[tuple[object, str]] = [
        ({**inp, "key": "catalog/elsewhere.tar.gz"}, "inputs: key"),
        ({**inp, "sha256": "x"}, "inputs: sha256 'x' is not a sha256"),
        ({**inp, "files": 0}, "inputs: files 0 is not a positive count"),
        ({**inp, "parts": ["selections", "registry"]}, "inputs: parts"),
        ({**inp, "parts": []}, "inputs: parts"),
        ({**inp, "parts": ["registry", "selections", "taken_seed"]}, "it holds .*, the pointer says"),
        ({**inp, "files": inp["files"] + 1}, "files, the pointer says"),
        ("x", "inputs: not an object"),
    ]
    for bad, said in cases:
        st.put("catalog/latest.json", json.dumps({**ptr, "inputs": bad}).encode())
        with pytest.raises(CS.CatalogStoreError, match=said):
            CS.fetch(st, tmp_path / "c" / said[:6] / "cat", T0, tmp_path / "c" / said[:6] / "inp")
    st.put("catalog/latest.json", json.dumps(ptr).encode())
    (st.root / inp["key"]).unlink()
    with pytest.raises(CS.CatalogStoreError, match=r"inputs\.tar\.gz: named by catalog/latest\.json but not"):
        CS.fetch(st, tmp_path / "d" / "cat", T0, tmp_path / "d" / "inp")
    # A tarball of the inputs that holds a path the layout has no place for is refused before it is unpacked.
    odd = tar_of([reg("leaves.jsonl"), reg("selections/2000-01-01/notes.md")])
    sha = hashlib.sha256(odd).hexdigest()
    st.put(CS.inputs_key(sha), odd)
    odd_ptr = {**inp, "sha256": sha, "key": CS.inputs_key(sha), "bytes": len(odd), "files": 2}
    st.put("catalog/latest.json", json.dumps({**ptr, "inputs": odd_ptr}).encode())
    with pytest.raises(CS.CatalogStoreError, match="a path the inputs may not hold: 'selections/2000-01-01/notes"):
        CS.fetch(st, tmp_path / "e" / "cat", T0, tmp_path / "e" / "inp")
    assert not (tmp_path / "e" / "inp").exists()


@pytest.mark.parametrize(
    ("name", "ok"),
    [
        ("leaves.jsonl", True),
        ("taken-seed.json", True),
        ("selections", True),
        ("selections/2000-01-01", True),
        ("selections/2000-01-01/selection.json", True),
        ("selections/2000-01-01/mirror/Definitions/Def_X.lean", True),
        ("selections/2000-01-01/notes.md", False),
        ("selections/.hidden/selection.json", False),
        ("meta.json", False),
        ("other/leaves.jsonl", False),
    ],
)
def test_the_inputs_layout(name: str, ok: bool) -> None:
    assert CS.input_path_ok(name) is ok


def test_a_run_selects_with_only_the_store_and_records_what_it_took(env: Env) -> None:
    ptr = publish_all(env.store, env.w)
    code, rep = env.run(catalog=None, catalog_from_store=True, registry=None, selections=None)
    assert code == 0 and rep["decision"] == "post" and rep["trial"] == "t36", rep
    assert rep["catalog_store"]["inputs"]["used"] == ["registry", "selections"]
    assert rep["catalog_store"]["inputs"]["sha256"] == ptr["inputs"]["sha256"]
    run = env.w.tmp / "run1"
    auto_json = cast(Json, json.loads((run / "root-t36-run1" / "auto.json").read_text()))
    assert auto_json["catalog_store"]["inputs"]["sha256"] == ptr["inputs"]["sha256"]
    assert not [d for d in run.glob("catalog-*") if d.is_dir()]  # the fetched folders are gone once auto read them
    code, rep = env.run(catalog=None, catalog_from_store=True)  # given flags win
    assert code == 0 and rep["catalog_store"]["inputs"]["used"] == [], rep


def test_a_selection_folder_without_its_selection_json_is_refused_both_ways(w: World, tmp_path: Path) -> None:
    with pytest.raises(CS.CatalogStoreError, match=r"selections/2000-01-09: no selection\.json"):
        CS.check_input_layout(
            ["selections", "selections/2000-01-09", "selections/2000-01-09/mirror", "selections/2000-01-09/mirror/a"],
            ["selections/2000-01-09/mirror/a"],
        )
    st = DirStore(tmp_path / "store")
    ptr = publish_all(st, w)
    odd = tar_of([reg("leaves.jsonl"), reg("selections/2000-01-09/mirror/a.lean")])
    sha = hashlib.sha256(odd).hexdigest()
    st.put(CS.inputs_key(sha), odd)
    inp = {**ptr["inputs"], "sha256": sha, "key": CS.inputs_key(sha), "bytes": len(odd), "files": 2}
    st.put("catalog/latest.json", json.dumps({**ptr, "inputs": inp}).encode())
    with pytest.raises(CS.CatalogStoreError, match=r"selections/2000-01-09: no selection\.json"):
        CS.fetch(st, tmp_path / "a" / "cat", T0, tmp_path / "a" / "inp")
    assert not (tmp_path / "a" / "inp").exists()


def test_inputs_over_the_readers_limits_are_refused_before_anything_is_written(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    s3 = FakeS3()
    use_store(monkeypatch, s3)
    n = len(CS.input_entries((w.root / "leaves.jsonl").read_bytes(), w.root / "raw", None))
    args = ["catalog-publish", "--catalog", str(w.catalog), "--registry", str(w.root / "leaves.jsonl")]
    args += ["--selections", str(w.root / "raw")]
    monkeypatch.setattr(CS, "MAX_FILES", n - 1)
    with pytest.raises(SystemExit, match=f"inputs.tar.gz: {n} files, over the {n - 1} a reader takes"):
        select_cli.main(args)
    monkeypatch.setattr(CS, "MAX_FILES", n)
    monkeypatch.setattr(CS, "MAX_UNPACKED_BYTES", 1000)
    with pytest.raises(SystemExit, match="more than the 1000 bytes a reader takes"):
        select_cli.main(args)
    assert s3.objects == {}
    monkeypatch.undo()
    use_store(monkeypatch, s3)
    assert select_cli.main(args) == 0  # within the limits: published, and every reader takes it
    assert CS.fetch(s3, w.tmp / "got" / "cat", T0, w.tmp / "got" / "inp").inputs is not None


def test_publish_refuses_inputs_with_personal_data_or_a_selection_that_is_not_utf8(w: World) -> None:
    sel = w.root / "raw" / "2000-01-01" / "selection.json"
    good = sel.read_bytes()
    base = ["catalog-publish", "--catalog", str(w.catalog), "--selections", str(w.root / "raw"), "--dry-run"]
    doc = json.loads(good)
    doc["note"] = "ask someone@example.org"
    sel.write_text(json.dumps(doc))
    with pytest.raises(SystemExit, match=r"personal data: selections/2000-01-01/selection\.json: email"):
        select_cli.main(base)
    sel.write_bytes(b"\xef\xbb\xbf" + good)  # a BOM: not what the selection's readers take
    with pytest.raises(SystemExit, match=r"the inputs: .*BOM"):
        select_cli.main(base)
    sel.write_bytes(json.dumps(json.loads(good)).encode("utf-16"))
    with pytest.raises(SystemExit, match="the inputs: 'utf-8' codec can't decode"):
        select_cli.main(base)


def test_runs_that_reuse_their_out_folder_rebuild_the_merged_selections(env: Env, tmp_path: Path) -> None:
    publish_all(env.store, env.w)
    assert env.run(catalog=None, catalog_from_store=True, registry=None, selections=None)[0] == 0  # posts t36
    failed_t36(env.api)
    out = tmp_path / "same-out"
    for _ in range(2):  # the second run meets the first's links, into a fetched folder removed since
        code, rep = env.run(
            out=out, dry_run=True, catalog=None, catalog_from_store=True, registry=None, selections=None
        )
        assert code == 0 and rep["decision"] == "post", rep
        assert rep["selections_from_bundles"] == ["2000-01-08-t36"]
        assert rep["catalog_store"]["inputs"]["used"] == ["registry", "selections"]
    links = sorted(p.name for p in (out / "selections").iterdir())
    assert "2000-01-08-t36" in links and "2000-01-05-t35mh" in links
    assert all(p.is_symlink() for p in (out / "selections").iterdir())
