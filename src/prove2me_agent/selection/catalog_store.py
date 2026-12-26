# SPDX-License-Identifier: Apache-2.0
"""The theorem catalog as a content-addressed snapshot in the object store, so a job can read it without the
repository the catalog is kept in.

    catalog/sha256-<hex>/catalog.tar.gz    the catalog folder, packed the same way every time (write-once)
    catalog/sha256-<hex>/manifest.json     its files, sizes and hashes, and the catalog's last refresh (write-once)
    catalog/latest.json                    the pointer: which snapshot is current (overwritten, written last)

`publish` packs a folder (`pack`: sorted paths, every mtime, uid and gid 0, fixed modes, gzip without a time stamp,
so the same catalog gives the same bytes and the same key), writes the tarball and the manifest with
`If-None-Match: *` (one that is there already is the same snapshot) and only then the pointer. A reader that sees a
pointer therefore always finds its tarball.

`fetch` reads the pointer, the tarball it names (its key must be the one its sha256 gives), checks the size and the
sha256, and unpacks it into a new folder: regular files and directories only, relative paths without `..`, at most
`MAX_UNPACKED_BYTES` and `MAX_FILES`. Anything else is a `CatalogStoreError`: a missing pointer, a mismatch or an
unsafe archive is never read as a catalog.

The store is the runtime's (`runtime.store.open_store`: P2M_S3_BUCKET and P2M_S3_REGION, or P2M_S3_DIR); this module
takes it as an argument and imports nothing of the harness.
"""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import io
import json
import re
import tarfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

Json = dict[str, Any]
POINTER_SCHEMA = "p2m-catalog-pointer/1"
MANIFEST_SCHEMA = "p2m-catalog-manifest/1"
PREFIX = "catalog/"
POINTER_KEY = PREFIX + "latest.json"
TAR = "catalog.tar.gz"
MANIFEST = "manifest.json"
MAX_TAR_BYTES = 256 << 20  # the compressed snapshot (a catalog of ~90 MB packs to well under this)
MAX_UNPACKED_BYTES = 1 << 30
MAX_FILES = 20_000
MAX_SOURCE = 200
HEX = re.compile(r"[0-9a-f]{64}")
TIME = "%Y-%m-%dT%H:%M:%SZ"


class CatalogStoreError(Exception):
    """A snapshot that cannot be published, fetched or trusted."""


class Reader(Protocol):
    def get_or_none(self, key: str) -> bytes | None: ...


class Writer(Reader, Protocol):
    def put_new(self, key: str, data: bytes) -> bool: ...

    def put(self, key: str, data: bytes) -> None: ...


def tar_key(sha: str) -> str:
    return f"{PREFIX}sha256-{sha}/{TAR}"


def manifest_key(sha: str) -> str:
    return f"{PREFIX}sha256-{sha}/{MANIFEST}"


def files_of(folder: Path) -> list[tuple[str, bytes]]:
    """Every regular file under `folder`, by its relative path, sorted. A link or a special file is refused: the
    snapshot holds what the folder holds, not what a link points at."""
    out: list[tuple[str, bytes]] = []
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder).as_posix()
        if p.is_symlink() or not (p.is_file() or p.is_dir()):
            raise CatalogStoreError(f"{rel}: not a regular file or folder (links are not packed)")
        if p.is_file():
            out.append((rel, p.read_bytes()))
    if not out:
        raise CatalogStoreError(f"{folder}: no files")
    return sorted(out)


def pack(entries: list[tuple[str, bytes]]) -> bytes:
    """The entries as one gzip'd tar, the same bytes for the same entries: sorted, directories implied by the paths,
    mtime, uid and gid 0, no user or group names, modes 0755 and 0644, and a gzip header without a time stamp."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tf:
        seen: set[str] = set()
        for path, data in sorted(entries):
            parts = path.split("/")
            for i in range(1, len(parts)):
                d = "/".join(parts[:i])
                if d not in seen:
                    seen.add(d)
                    tf.addfile(_info(d, tarfile.DIRTYPE, 0o755, 0))
            tf.addfile(_info(path, tarfile.REGTYPE, 0o644, len(data)), io.BytesIO(data))
    return gzip.compress(buf.getvalue(), compresslevel=9, mtime=0)


def _info(name: str, kind: bytes, mode: int, size: int) -> tarfile.TarInfo:
    ti = tarfile.TarInfo(name)
    ti.type, ti.mode, ti.size, ti.mtime = kind, mode, size, 0
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ""
    return ti


@dataclass(frozen=True)
class Packed:
    sha256: str
    data: bytes
    files: list[tuple[str, bytes]]

    @property
    def key(self) -> str:
        return tar_key(self.sha256)


def packed(folder: Path) -> Packed:
    fs = files_of(folder)
    data = pack(fs)
    return Packed(hashlib.sha256(data).hexdigest(), data, fs)


def manifest(p: Packed, meta: Json | None) -> Json:
    """The snapshot's manifest: a function of the tarball alone (no time, no source), so it is write-once too."""
    return {
        "schema": MANIFEST_SCHEMA,
        "sha256": p.sha256,
        "key": p.key,
        "bytes": len(p.data),
        "files": len(p.files),
        "catalog": {k: (meta or {}).get(k) for k in ("asof", "rev", "complete")},
        "list": [{"path": n, "bytes": len(b), "sha256": hashlib.sha256(b).hexdigest()} for n, b in p.files],
    }


def pointer(p: Packed, published_at: str, source: str | None) -> Json:
    out: Json = {
        "schema": POINTER_SCHEMA,
        "sha256": p.sha256,
        "key": p.key,
        "bytes": len(p.data),
        "files": len(p.files),
        "published_at": published_at,
    }
    if source:
        out["source"] = source
    return out


def clean_source(source: str | None) -> str | None:
    """`--source`: one line of free text (a commit id, say), at most MAX_SOURCE characters; None when empty."""
    if source is None or not source.strip():
        return None
    s = " ".join(source.split())
    if len(s) > MAX_SOURCE:
        raise CatalogStoreError(f"--source: at most {MAX_SOURCE} characters")
    return s


def _dump(x: Json) -> bytes:
    return (json.dumps(x, indent=1, sort_keys=True) + "\n").encode()


def publish(
    st: Writer, p: Packed, meta: Json | None, published_at: str, source: str | None, log: Callable[[str], None]
) -> Json:
    """The tarball, then its manifest (both write-once: a tarball already there is the same snapshot, by its key; a
    manifest already there is kept, its meta the first publisher's), then the pointer, last. Returns the pointer."""
    new = st.put_new(p.key, p.data)
    log(f"catalog-publish: {p.key} ({len(p.data)} bytes, {'stored' if new else 'already there'})")
    new = st.put_new(manifest_key(p.sha256), _dump(manifest(p, meta)))
    log(f"catalog-publish: {manifest_key(p.sha256)} ({'stored' if new else 'already there, kept'})")
    ptr = pointer(p, published_at, source)
    st.put(POINTER_KEY, _dump(ptr))
    log(f"catalog-publish: {POINTER_KEY} now names sha256-{p.sha256[:12]}")
    return ptr


# ----------------------------------------------------------------------------- reading


def parse_time(s: object) -> dt.datetime | None:
    """`2000-01-01T10:00:00Z` (or without the Z, read as UTC); None when not a time."""
    if not isinstance(s, str) or not s.strip():
        return None
    try:
        v = dt.datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return (v if v.tzinfo else v.replace(tzinfo=dt.UTC)).astimezone(dt.UTC)


def check_pointer(raw: bytes) -> Json:
    try:
        d: object = json.loads(raw)
    except ValueError as e:
        raise CatalogStoreError(f"{POINTER_KEY}: not JSON ({e})") from None
    if not isinstance(d, dict):
        raise CatalogStoreError(f"{POINTER_KEY}: not an object")
    ptr = cast(Json, d)
    if ptr.get("schema") != POINTER_SCHEMA:
        raise CatalogStoreError(f"{POINTER_KEY}: schema {ptr.get('schema')!r}, not {POINTER_SCHEMA}")
    sha = ptr.get("sha256")
    if not isinstance(sha, str) or not HEX.fullmatch(sha):
        raise CatalogStoreError(f"{POINTER_KEY}: sha256 {str(sha)[:80]!r} is not a sha256")
    if ptr.get("key") != tar_key(sha):
        raise CatalogStoreError(f"{POINTER_KEY}: key {str(ptr.get('key'))[:120]!r} is not {tar_key(sha)}")
    for k in ("bytes", "files"):
        v = ptr.get(k)
        if not isinstance(v, int) or isinstance(v, bool) or v < 1:
            raise CatalogStoreError(f"{POINTER_KEY}: {k} {v!r} is not a positive count")
    if int(ptr["bytes"]) > MAX_TAR_BYTES:
        raise CatalogStoreError(f"{POINTER_KEY}: {ptr['bytes']} bytes, over the {MAX_TAR_BYTES} a snapshot may have")
    if parse_time(ptr.get("published_at")) is None:
        raise CatalogStoreError(f"{POINTER_KEY}: published_at {str(ptr.get('published_at'))[:40]!r} is not a time")
    return ptr


def unpack(data: bytes, dest: Path, max_bytes: int = MAX_UNPACKED_BYTES, max_files: int = MAX_FILES) -> list[str]:
    """A snapshot into the new folder `dest`: regular files and directories only, relative paths without `.`, `..`
    or backslashes, no name twice, at most `max_bytes` unpacked and `max_files` files. Every member is checked before
    anything is written. Returns the files' paths."""
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
            tar = gz.read(max_bytes + 1)
    except (OSError, EOFError) as e:
        raise CatalogStoreError(f"not a gzip archive ({e})") from None
    if len(tar) > max_bytes:
        raise CatalogStoreError(f"the archive unpacks to more than {max_bytes} bytes")
    try:
        with tarfile.open(fileobj=io.BytesIO(tar), mode="r:") as tf:
            members = tf.getmembers()
    except tarfile.TarError as e:
        raise CatalogStoreError(f"not a tar archive ({e})") from None
    files = _checked(members, max_bytes, max_files)
    try:
        dest.mkdir(parents=True)
        with tarfile.open(fileobj=io.BytesIO(tar), mode="r:") as tf:
            for m in tf.getmembers():
                if m.isdir():
                    (dest / m.name).mkdir(parents=True, exist_ok=True)
                    continue
                f = dest / m.name
                f.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(m)
                f.write_bytes(src.read() if src else b"")
    except (OSError, tarfile.TarError) as e:  # a file where a later path needs a folder, say
        raise CatalogStoreError(f"the archive could not be unpacked ({type(e).__name__}: {e})") from None
    return [m.name for m in files]


def _checked(members: list[tarfile.TarInfo], max_bytes: int, max_files: int) -> list[tarfile.TarInfo]:
    """The archive's files, once every member passed (see `unpack`)."""
    names: set[str] = set()
    files: list[tarfile.TarInfo] = []
    total = 0
    for m in members:
        name = m.name
        if not name or name.startswith("/") or "\\" in name or any(x in ("", ".", "..") for x in name.split("/")):
            raise CatalogStoreError(f"unsafe path in the archive: {name[:120]!r}")
        if name in names:
            raise CatalogStoreError(f"{name[:120]!r} is in the archive twice")
        names.add(name)
        if m.isdir():
            continue
        if not m.isfile():
            raise CatalogStoreError(f"not a regular file in the archive: {name[:120]!r}")
        total += m.size
        files.append(m)
    if total > max_bytes:
        raise CatalogStoreError(f"the archive's files hold more than {max_bytes} bytes")
    if len(files) > max_files:
        raise CatalogStoreError(f"the archive holds {len(files)} files, over {max_files}")
    return files


@dataclass(frozen=True)
class Fetched:
    folder: Path
    pointer: Json
    age_h: float

    @property
    def label(self) -> str:
        return str(self.pointer["sha256"])[:12]

    def record(self) -> Json:
        """What a run's report records: the snapshot, when it was published and how old it was."""
        return {
            "sha256": self.pointer["sha256"],
            "key": self.pointer["key"],
            "published_at": self.pointer["published_at"],
            "age_h": self.age_h,
            "files": self.pointer["files"],
            **({"source": self.pointer["source"]} if self.pointer.get("source") else {}),
        }


def age_hours(ptr: Json, now: dt.datetime) -> float:
    published = parse_time(ptr.get("published_at"))
    assert published is not None  # check_pointer
    return round(max(0.0, (now - published).total_seconds() / 3600), 1)


def fetch(st: Reader, dest: Path, now: dt.datetime) -> Fetched:
    """The current snapshot, unpacked into the new folder `dest`. CatalogStoreError when there is no pointer, the
    tarball is missing, its size or sha256 is not the pointer's, or the archive is not safe to unpack."""
    raw = st.get_or_none(POINTER_KEY)
    if raw is None:
        raise CatalogStoreError(f"no {POINTER_KEY} in the store: publish one with p2m-select catalog-publish")
    ptr = check_pointer(raw)
    data = st.get_or_none(str(ptr["key"]))
    if data is None:
        raise CatalogStoreError(f"{ptr['key']}: named by {POINTER_KEY} but not in the store")
    if len(data) != ptr["bytes"]:
        raise CatalogStoreError(f"{ptr['key']}: {len(data)} bytes, the pointer says {ptr['bytes']}")
    if hashlib.sha256(data).hexdigest() != ptr["sha256"]:
        raise CatalogStoreError(f"{ptr['key']}: its sha256 is not the pointer's")
    got = unpack(data, dest)
    if len(got) != ptr["files"]:
        raise CatalogStoreError(f"{ptr['key']}: {len(got)} files, the pointer says {ptr['files']}")
    return Fetched(dest, ptr, age_hours(ptr, now))


def read_pointer_file(path: Path, now: dt.datetime) -> Json:
    """`auto --catalog-pointer`: the pointer a folder was fetched by, as a report records it."""
    try:
        ptr = check_pointer(path.read_bytes())
    except OSError as e:
        raise CatalogStoreError(f"{path}: {e.strerror or e}") from None
    return Fetched(path, ptr, age_hours(ptr, now)).record()
