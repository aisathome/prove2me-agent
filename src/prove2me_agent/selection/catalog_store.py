# SPDX-License-Identifier: Apache-2.0
"""The theorem catalog as a content-addressed snapshot in the object store, so a job can read it without the
repository the catalog is kept in, and with it the other inputs a selection reads from that repository.

    catalog/sha256-<hex>/catalog.tar.gz    the catalog folder, packed the same way every time (write-once)
    catalog/sha256-<hex>/manifest.json     its files, sizes and hashes, and the catalog's last refresh (write-once)
    catalog/sha256-<hex>/inputs.tar.gz     optional: the selection's other inputs, packed the same way (write-once)
    catalog/sha256-<hex>/manifest.json     beside it, its files, sizes and hashes (write-once)
    catalog/latest.json                    the pointer: which snapshot is current (overwritten, written last)

The inputs tarball holds, at fixed paths, any of: `leaves.jsonl` (the leaf register, `auto --registry`),
`selections/<name>/selection.json` and `selections/<name>/mirror/**` (the earlier selections, `auto --selections`:
only the files `auto` reads and copies into a root, which are the files a trial bundle holds) and `taken-seed.json`
(the old state's frozen `taken`, `auto --taken-seed`). The pointer names it under `inputs` (sha256, key, bytes, files,
parts); a pointer without `inputs` is a catalog alone, as before.

`publish` packs a folder (`pack`: sorted paths, every mtime, uid and gid 0, fixed modes, gzip without a time stamp,
so the same catalog gives the same bytes and the same key), writes the tarballs and their manifests with
`If-None-Match: *` (one that is there already is the same snapshot) and only then the pointer. A reader that sees a
pointer therefore always finds its tarballs.

`fetch` reads the pointer, the tarball it names (its key must be the one its sha256 gives), checks the size and the
sha256, and unpacks it into a new folder: regular files and directories only, relative paths without `..`, at most
`MAX_UNPACKED_BYTES` and `MAX_FILES`; the inputs tarball the same way, into a folder of its own, and only at the
paths above. Anything else is a `CatalogStoreError`: a missing pointer, a mismatch or an unsafe archive is never read
as a catalog. A tarball is never held in memory, packed or unpacked: the store writes it to a file beside the folder
it unpacks into (removed afterwards), and it is hashed, measured, checked and unpacked from that file a piece at a
time, so a fetch costs the reader's memory little whatever the snapshot's size.

The store is the runtime's (`runtime.store.open_store`: P2M_S3_BUCKET and P2M_S3_REGION, or P2M_S3_DIR); this module
takes it as an argument and imports nothing of the harness.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import tarfile
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, Protocol, cast

Json = dict[str, Any]
POINTER_SCHEMA = "p2m-catalog-pointer/1"
MANIFEST_SCHEMA = "p2m-catalog-manifest/1"
INPUTS_MANIFEST_SCHEMA = "p2m-selection-inputs-manifest/1"
PREFIX = "catalog/"
POINTER_KEY = PREFIX + "latest.json"
TAR = "catalog.tar.gz"
INPUTS_TAR = "inputs.tar.gz"
MANIFEST = "manifest.json"
REGISTRY = "leaves.jsonl"  # the inputs tarball's paths
SELECTIONS = "selections"
TAKEN_SEED = "taken-seed.json"
PARTS = ("registry", "selections", "taken_seed")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
MAX_TAR_BYTES = 256 << 20  # the compressed snapshot (a catalog of ~90 MB packs to well under this)
MAX_UNPACKED_BYTES = 1 << 30
MAX_FILES = 20_000
MAX_SOURCE = 200
HEX = re.compile(r"[0-9a-f]{64}")
CHUNK = 1 << 20  # a tarball is read, hashed and unpacked this many bytes at a time
TIME = "%Y-%m-%dT%H:%M:%SZ"


class CatalogStoreError(Exception):
    """A snapshot that cannot be published, fetched or trusted."""


class Reader(Protocol):
    def get_or_none(self, key: str) -> bytes | None: ...

    def get_file_or_none(self, key: str, path: Path) -> bool:
        """The object into the file `path`, without holding it in memory; False when there is none."""
        ...


class Writer(Reader, Protocol):
    def put_new(self, key: str, data: bytes) -> bool: ...

    def put(self, key: str, data: bytes) -> None: ...


def tar_key(sha: str, name: str = TAR) -> str:
    return f"{PREFIX}sha256-{sha}/{name}"


def inputs_key(sha: str) -> str:
    return tar_key(sha, INPUTS_TAR)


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
    name: str = TAR

    @property
    def key(self) -> str:
        return tar_key(self.sha256, self.name)


def packed(folder: Path) -> Packed:
    return packed_entries(files_of(folder))


def packed_entries(entries: list[tuple[str, bytes]], name: str = TAR) -> Packed:
    """The entries packed, once they are within what `fetch` takes (CatalogStoreError otherwise): a snapshot every
    reader would refuse is never published."""
    fs = sorted(entries)
    if len(fs) > MAX_FILES:
        raise CatalogStoreError(f"{name}: {len(fs)} files, over the {MAX_FILES} a reader takes")
    if sum(len(b) for _, b in fs) > MAX_UNPACKED_BYTES:
        raise CatalogStoreError(f"{name}: its files hold more than the {MAX_UNPACKED_BYTES} bytes a reader takes")
    data = pack(fs)
    if len(gzip.decompress(data)) > MAX_UNPACKED_BYTES:
        raise CatalogStoreError(f"{name}: unpacks to more than the {MAX_UNPACKED_BYTES} bytes a reader takes")
    if len(data) > MAX_TAR_BYTES:
        raise CatalogStoreError(f"{name}: {len(data)} bytes, over the {MAX_TAR_BYTES} a snapshot may have")
    return Packed(hashlib.sha256(data).hexdigest(), data, fs, name)


# ----------------------------------------------------------------------------- the selection's other inputs


def selection_files(folder: Path) -> list[tuple[str, bytes]]:
    """What `auto` reads of a folder of earlier selections, under `selections/`: each `<name>/selection.json` and the
    files of its `<name>/mirror/` (the files a trial bundle holds). A sub-folder without a selection.json is not a
    selection and is left out, as is anything else beside selection.json and mirror/. A link where a packed file or
    folder would be is refused, and so is a selection name that is not a plain file name."""
    if not folder.is_dir():
        raise CatalogStoreError(f"{folder}: not a folder")
    out: list[tuple[str, bytes]] = []
    for d in sorted(folder.iterdir()):
        sel = d / "selection.json"
        if not (sel.is_file() or sel.is_symlink()):
            continue
        if not NAME.fullmatch(d.name):
            raise CatalogStoreError(f"{d.name[:80]!r}: not a selection name")
        mirror = d / "mirror"
        for p in (d, sel, mirror):
            if p.is_symlink():
                raise CatalogStoreError(f"{p.relative_to(folder).as_posix()}: a link (links are not packed)")
        out.append((f"{SELECTIONS}/{d.name}/selection.json", sel.read_bytes()))
        for p in sorted(mirror.rglob("*")) if mirror.is_dir() else []:
            rel = p.relative_to(folder).as_posix()
            if p.is_symlink() or not (p.is_file() or p.is_dir()):
                raise CatalogStoreError(f"{rel}: not a regular file or folder (links are not packed)")
            if p.is_file():
                out.append((f"{SELECTIONS}/{rel}", p.read_bytes()))
    if not out:
        raise CatalogStoreError(f"{folder}: no <name>/selection.json")
    return out


def seed_bytes(ids: list[str]) -> bytes:
    """A taken seed as `p2m-select export-taken` writes it: the ids sorted, once each."""
    return (json.dumps(sorted(set(ids)), indent=0) + "\n").encode()


def input_entries(registry: bytes | None, selections: Path | None, taken: list[str] | None) -> list[tuple[str, bytes]]:
    """The inputs tarball's entries (any of the three; at least one)."""
    out: list[tuple[str, bytes]] = []
    if registry is not None:
        out.append((REGISTRY, registry))
    if selections is not None:
        out += selection_files(selections)
    if taken is not None:
        out.append((TAKEN_SEED, seed_bytes(taken)))
    if not out:
        raise CatalogStoreError("no input to pack")
    return out


def packed_inputs(registry: bytes | None, selections: Path | None, taken: list[str] | None) -> Packed:
    entries = input_entries(registry, selections, taken)
    files = [n for n, _ in entries]
    dirs = {"/".join(n.split("/")[:i]) for n in files for i in range(1, n.count("/") + 1)}
    check_input_layout(sorted({*files, *dirs}), files)
    return packed_entries(entries, INPUTS_TAR)


def input_path_ok(name: str) -> bool:
    """A path the inputs tarball may hold (see the module text)."""
    if name in (REGISTRY, TAKEN_SEED, SELECTIONS):
        return True
    parts = name.split("/")
    if parts[0] != SELECTIONS or not NAME.fullmatch(parts[1] if len(parts) > 1 else ""):
        return False
    return len(parts) == 2 or parts[2:] == ["selection.json"] or parts[2] == "mirror"


def check_input_layout(names: list[str], files: list[str]) -> None:
    """The inputs tarball's members (`names`, folders included; `files`, its files) at the module text's paths only,
    and each `selections/<name>/` with its selection.json; CatalogStoreError otherwise."""
    bad = [n for n in names if not input_path_ok(n)]
    if bad:
        raise CatalogStoreError(f"a path the inputs may not hold: {bad[0][:120]!r}")
    has = set(files)
    for n in names:
        parts = n.split("/")
        if parts[0] == SELECTIONS and len(parts) > 1 and f"{SELECTIONS}/{parts[1]}/selection.json" not in has:
            raise CatalogStoreError(f"{SELECTIONS}/{parts[1]}: no selection.json")


def parts_of(names: list[str]) -> list[str]:
    """Which inputs the tarball's files hold, in PARTS order."""
    has = {
        "registry": REGISTRY in names,
        "selections": any(n.startswith(SELECTIONS + "/") for n in names),
        "taken_seed": TAKEN_SEED in names,
    }
    return [p for p in PARTS if has[p]]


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


def inputs_manifest(p: Packed) -> Json:
    return {
        "schema": INPUTS_MANIFEST_SCHEMA,
        "sha256": p.sha256,
        "key": p.key,
        "bytes": len(p.data),
        "files": len(p.files),
        "parts": parts_of([n for n, _ in p.files]),
        "list": [{"path": n, "bytes": len(b), "sha256": hashlib.sha256(b).hexdigest()} for n, b in p.files],
    }


def pointer(p: Packed, published_at: str, source: str | None, inputs: Packed | None = None) -> Json:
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
    if inputs is not None:
        out["inputs"] = {
            "sha256": inputs.sha256,
            "key": inputs.key,
            "bytes": len(inputs.data),
            "files": len(inputs.files),
            "parts": parts_of([n for n, _ in inputs.files]),
        }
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
    st: Writer,
    p: Packed,
    meta: Json | None,
    published_at: str,
    source: str | None,
    log: Callable[[str], None],
    inputs: Packed | None = None,
) -> Json:
    """The tarball, then its manifest (both write-once: a tarball already there is the same snapshot, by its key; a
    manifest already there is kept, its meta the first publisher's), then the inputs tarball and its manifest the same
    way, then the pointer, last. Returns the pointer."""
    for q, man in ((p, manifest(p, meta)), *(((inputs, inputs_manifest(inputs)),) if inputs is not None else ())):
        new = st.put_new(q.key, q.data)
        log(f"catalog-publish: {q.key} ({len(q.data)} bytes, {'stored' if new else 'already there'})")
        new = st.put_new(manifest_key(q.sha256), _dump(man))
        log(f"catalog-publish: {manifest_key(q.sha256)} ({'stored' if new else 'already there, kept'})")
    ptr = pointer(p, published_at, source, inputs)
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
    if "inputs" in ptr:
        _check_inputs(ptr["inputs"])
    return ptr


def _check_inputs(raw: object) -> None:
    what = f"{POINTER_KEY}: inputs"
    if not isinstance(raw, dict):
        raise CatalogStoreError(f"{what}: not an object")
    x = cast(Json, raw)
    sha = x.get("sha256")
    if not isinstance(sha, str) or not HEX.fullmatch(sha):
        raise CatalogStoreError(f"{what}: sha256 {str(sha)[:80]!r} is not a sha256")
    if x.get("key") != inputs_key(sha):
        raise CatalogStoreError(f"{what}: key {str(x.get('key'))[:120]!r} is not {inputs_key(sha)}")
    for k in ("bytes", "files"):
        v = x.get(k)
        if not isinstance(v, int) or isinstance(v, bool) or v < 1:
            raise CatalogStoreError(f"{what}: {k} {v!r} is not a positive count")
    if int(x["bytes"]) > MAX_TAR_BYTES:
        raise CatalogStoreError(f"{what}: {x['bytes']} bytes, over the {MAX_TAR_BYTES} a snapshot may have")
    shown = str(x.get("parts"))[:80]
    parts = cast(list[object], x["parts"]) if isinstance(x.get("parts"), list) else []
    if not parts or parts != [p for p in PARTS if p in parts]:
        raise CatalogStoreError(f"{what}: parts {shown!r} is not a list of {', '.join(PARTS)}")


def unpack(
    data: bytes,
    dest: Path,
    max_bytes: int = MAX_UNPACKED_BYTES,
    max_files: int = MAX_FILES,
    layout: Callable[[list[str], list[str]], None] | None = None,
) -> list[str]:
    """A snapshot into the new folder `dest`: regular files and directories only, relative paths without `.`, `..`
    or backslashes, no name twice, at most `max_bytes` unpacked and `max_files` files, and a layout `layout` takes
    when it is given. Every member is checked before anything is written. Returns the files' paths."""
    return _unpack(lambda: io.BytesIO(data), dest, max_bytes, max_files, layout)


def unpack_file(
    path: Path,
    dest: Path,
    max_bytes: int = MAX_UNPACKED_BYTES,
    max_files: int = MAX_FILES,
    layout: Callable[[list[str], list[str]], None] | None = None,
) -> list[str]:
    """`unpack`, of the snapshot in the file `path`."""
    return _unpack(lambda: path.open("rb"), dest, max_bytes, max_files, layout)


def _unpack(
    source: Callable[[], IO[bytes]],
    dest: Path,
    max_bytes: int,
    max_files: int,
    layout: Callable[[list[str], list[str]], None] | None,
) -> list[str]:
    """`unpack`, of the archive `source` opens (twice: once to measure it, once to read it), CHUNK bytes at a time:
    neither the archive nor a member is ever whole in memory."""
    total = 0
    try:
        with source() as raw, gzip.GzipFile(fileobj=raw) as gz:  # all of it, or up to one byte over the limit
            while total <= max_bytes:
                chunk = gz.read(min(CHUNK, max_bytes + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
    except (OSError, EOFError) as e:
        raise CatalogStoreError(f"not a gzip archive ({e})") from None
    if total > max_bytes:
        raise CatalogStoreError(f"the archive unpacks to more than {max_bytes} bytes")
    with contextlib.ExitStack() as stack:
        try:
            tf = stack.enter_context(tarfile.open(fileobj=stack.enter_context(source()), mode="r:gz"))
            members = tf.getmembers()
        except tarfile.TarError as e:
            raise CatalogStoreError(f"not a tar archive ({e})") from None
        files = _checked(members, max_bytes, max_files)
        if layout is not None:
            layout([m.name for m in members], [m.name for m in files])
        try:
            dest.mkdir(parents=True)
            for m in members:  # the members checked, from the archive they were read from
                if m.isdir():
                    (dest / m.name).mkdir(parents=True, exist_ok=True)
                    continue
                f = dest / m.name
                f.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(m)
                with f.open("wb") as out:
                    if src is not None:
                        shutil.copyfileobj(src, out, CHUNK)
        except (OSError, EOFError, tarfile.TarError) as e:  # a file where a later path needs a folder, say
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
    inputs: Path | None = None  # the inputs tarball, unpacked (when the pointer names one and it was asked for)

    @property
    def label(self) -> str:
        return str(self.pointer["sha256"])[:12]

    def record(self) -> Json:
        """What a run's report records: the snapshot, when it was published and how old it was."""
        inp = cast(Json | None, self.pointer.get("inputs"))
        return {
            "sha256": self.pointer["sha256"],
            "key": self.pointer["key"],
            "published_at": self.pointer["published_at"],
            "age_h": self.age_h,
            "files": self.pointer["files"],
            **({"source": self.pointer["source"]} if self.pointer.get("source") else {}),
            **({"inputs": {k: inp[k] for k in ("sha256", "key", "files", "parts")}} if inp else {}),
        }

    def take(self, *, registry: Path | None, selections: Path | None, taken: bool) -> dict[str, Path]:
        """The snapshot's inputs a run takes: each one the snapshot holds that the run was not given (`taken`: the
        run was given a taken seed or a state). Given flags win."""
        if self.inputs is None:
            return {}
        parts = cast(list[str], cast(Json, self.pointer["inputs"])["parts"])
        out: dict[str, Path] = {}
        if registry is None and "registry" in parts:
            out["registry"] = self.inputs / REGISTRY
        if selections is None and "selections" in parts:
            out["selections"] = self.inputs / SELECTIONS
        if not taken and "taken_seed" in parts:
            out["taken_seed"] = self.inputs / TAKEN_SEED
        return out


def age_hours(ptr: Json, now: dt.datetime) -> float:
    published = parse_time(ptr.get("published_at"))
    assert published is not None  # check_pointer
    return round(max(0.0, (now - published).total_seconds() / 3600), 1)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _object(st: Reader, x: Json, path: Path) -> None:
    """The tarball `x` (the pointer, or its `inputs`) names, into the file `path`, once its size and sha256 are the
    pointer's. It goes from the store to the file and is hashed from the file, never whole in memory."""
    if not st.get_file_or_none(str(x["key"]), path):
        raise CatalogStoreError(f"{x['key']}: named by {POINTER_KEY} but not in the store")
    size = path.stat().st_size
    if size != x["bytes"]:
        raise CatalogStoreError(f"{x['key']}: {size} bytes, the pointer says {x['bytes']}")
    if _sha256_file(path) != x["sha256"]:
        raise CatalogStoreError(f"{x['key']}: its sha256 is not the pointer's")


def _unpacked(
    st: Reader, x: Json, dest: Path, layout: Callable[[list[str], list[str]], None] | None = None
) -> list[str]:
    """The tarball `x` names, checked (`_object`) and unpacked into the new folder `dest` (`unpack_file`); its files'
    paths. The tarball is a file beside `dest` meanwhile, removed whatever happens."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{dest.name}-", suffix=".tar.gz.part", dir=dest.parent)
    os.close(fd)
    path = Path(name)
    try:
        _object(st, x, path)
        return unpack_file(path, dest, MAX_UNPACKED_BYTES, MAX_FILES, layout)
    finally:
        path.unlink(missing_ok=True)


def fetch(st: Reader, dest: Path, now: dt.datetime, inputs_dest: Path | None = None) -> Fetched:
    """The current snapshot, unpacked into the new folder `dest`, and its inputs (when the pointer names them) into
    the new folder `inputs_dest` when one is given. CatalogStoreError when there is no pointer, a tarball is missing,
    its size or sha256 is not the pointer's, or the archive is not safe to unpack."""
    raw = st.get_or_none(POINTER_KEY)
    if raw is None:
        raise CatalogStoreError(f"no {POINTER_KEY} in the store: publish one with p2m-select catalog-publish")
    ptr = check_pointer(raw)
    got = _unpacked(st, ptr, dest)
    if len(got) != ptr["files"]:
        raise CatalogStoreError(f"{ptr['key']}: {len(got)} files, the pointer says {ptr['files']}")
    inp = cast(Json | None, ptr.get("inputs"))
    if inp is None or inputs_dest is None:
        return Fetched(dest, ptr, age_hours(ptr, now))
    names = _unpacked(st, inp, inputs_dest, layout=check_input_layout)
    if len(names) != inp["files"]:
        raise CatalogStoreError(f"{inp['key']}: {len(names)} files, the pointer says {inp['files']}")
    if parts_of(names) != inp["parts"]:
        raise CatalogStoreError(f"{inp['key']}: it holds {parts_of(names)}, the pointer says {inp['parts']}")
    return Fetched(dest, ptr, age_hours(ptr, now), inputs_dest)


def read_pointer_file(path: Path, now: dt.datetime) -> Json:
    """`auto --catalog-pointer`: the pointer a folder was fetched by, as a report records it."""
    try:
        ptr = check_pointer(path.read_bytes())
    except OSError as e:
        raise CatalogStoreError(f"{path}: {e.strerror or e}") from None
    return Fetched(path, ptr, age_hours(ptr, now)).record()
