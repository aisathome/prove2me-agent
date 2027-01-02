# SPDX-License-Identifier: Apache-2.0
"""The object store: task checkpoints, evidence and trial bundles, in the research runtime's formats unchanged.

So the research runtime and this package can resume each other's tasks, every key and every manifest field is the
research runtime's (RULES.md, part "Runtime"):

    ckpt/<trial>/<task>/latest.tar.zst + latest.json        the newest checkpoint and its manifest
    ckpt/<trial>/<task>/previous.tar.zst + previous.json    the one before (copied before each upload)
    evidence/<task>/<path>, evidence/<task>/_index.json     the task's evidence folder, changed files only, index last
    env/trial/sha256-<hex>/bundle.tar + manifest.json       a trial bundle (a selection's files by content hash)

A checkpoint packs four parts: `raw` (the evidence folder raw/<date>/<task>/), `tree` (work/trees/<task>/ws without
.lake/packages, relinked on restore), `run/home` (the sandbox HOME) and `run/state/git` (the base snapshot; the rest of
run/state is rebuilt). Its manifest adds the trial, the evidence date, the rounds checked and the steps so far to the
harness's fields. The machinery is the harness's (`aisathome_harness.checkpoint`, `aisathome_harness.aws`: SigV4 S3,
the instance role's credentials); this module gives the layout and the keys.

The hole ledger's write-once objects (`holes/ledger.py`) are written with `put_new`, which both stores here add to
the harness's: S3's conditional put (`If-None-Match: *`), a folder's exclusive create. Its reads use `get_or_none`,
one GET where S3 names the missing key (404 NoSuchKey); a role that may only list by prefix reads a missing key as
403, as it reads a refusal, so there a listing says which of the two it was. `get_file_or_none` is the same read
into a file (the harness's `get_file`), for an object too large to hold in memory.

The store's address is configuration: P2M_S3_BUCKET and P2M_S3_REGION (config part "store"), P2M_S3_ENDPOINT, or
P2M_S3_DIR, a directory that stands in for the bucket (dry runs). The local layout is under P2M_WORK: `raw/` (the
evidence folders and the fetched selections), `trees/`, `runs/`, `queue/` (this host's notes).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aisathome_harness import aws as HA
from aisathome_harness import checkpoint as K
from aisathome_harness.checkpoint import StoreError

from prove2me_agent.runtime import config
from prove2me_agent.runtime.holes.ledger import TMP_SUFFIX, create_once, list_dir

if TYPE_CHECKING:
    from aisathome_harness.checkpoint import Store as Store  # re-exported for the type checker only

__all__ = ["DirStore", "Paths", "StoreError"]

Log = Callable[[str], None]


def _print(msg: str) -> None:
    print(msg, flush=True)


_HTTP = re.compile(r": HTTP (\d{3})\b")  # the harness's StoreError names the status S3 refused with
CONFLICT_TRIES = 4  # S3 answers 409 while another conditional put of the key is in flight: ask again
CONFLICT_WAIT_S = 0.5


class S3Store(HA.S3Store):
    """The harness's S3 store, with an atomic write-once and a read that tells a missing key from a refusal."""

    def get_or_none(self, key: str) -> bytes | None:
        """One GET. 404 NoSuchKey: None. Any other 403 or 404 does not say whether the key is missing (a role that
        may only list by prefix reads a missing key as 403): a listing of the key says. When the key is listed it may
        have been written between the GET and the listing, so it is read once more, and that answer stands; when the
        listing is refused too, its error stands."""
        try:
            return self.get(key)
        except StoreError as e:
            said = str(e)
            if said.startswith(f"GET {key}: HTTP 404 NoSuchKey"):
                return None
            if not said.startswith((f"GET {key}: HTTP 403", f"GET {key}: HTTP 404")):
                raise
        if key not in self.list(key):
            return None
        return self.get(key)

    def get_file_or_none(self, key: str, path: Path) -> bool:
        """`get_or_none`, with the object written to the file `path` as it arrives (the harness's `get_file`), so an
        object of any size costs no memory: True when it is there, False for a missing key. A file a refused or
        failed read left is removed."""
        try:
            try:
                self.get_file(key, path)
                return True
            except StoreError as e:
                said = str(e)
                if said.startswith(f"GET {key}: HTTP 404 NoSuchKey"):
                    return False
                if not said.startswith((f"GET {key}: HTTP 403", f"GET {key}: HTTP 404")):
                    raise
            if key not in self.list(key):
                return False
            self.get_file(key, path)
            return True
        except BaseException:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
            raise

    def put_new(self, key: str, data: bytes) -> bool:
        """PUT with `If-None-Match: *`: S3 writes the object only if there is none (412 when there is: False). A PUT
        that reached S3 but whose answer was lost is retried by the harness and then meets its own object: False too,
        and the caller reads back its own record."""
        for i in range(CONFLICT_TRIES):
            try:
                self._request("PUT", key, body=data, headers={"If-None-Match": "*"})
                return True
            except StoreError as e:
                mt = _HTTP.search(str(e))
                code = mt.group(1) if mt else None
                if code == "412":
                    return False
                if code != "409" or i == CONFLICT_TRIES - 1:
                    raise
                time.sleep(CONFLICT_WAIT_S * (i + 1))
        raise AssertionError("unreachable")  # pragma: no cover


class DirStore(K.DirStore):
    """The harness's folder store, with an atomic write-once (an exclusive create), a read that answers None for a
    missing key, and a listing that walks only the prefix's directory."""

    def _file(self, key: str) -> Path:
        p = self.root / key
        if key.startswith("/") or ".." in key.split("/") or p.name.endswith(TMP_SUFFIX):
            raise StoreError(f"bad key {key!r}")
        return p

    def get_or_none(self, key: str) -> bytes | None:
        self.calls.append(("get", key))
        try:
            return self._file(key).read_bytes()
        except (FileNotFoundError, NotADirectoryError):  # no such file, or a file where the key has a folder
            return None

    def get_file_or_none(self, key: str, path: Path) -> bool:
        self.calls.append(("get", key))
        try:
            src = self._file(key).open("rb")
        except (FileNotFoundError, NotADirectoryError):  # as get_or_none
            return False
        with src, path.open("wb") as out:  # a file that cannot be written is the caller's error, not a missing key
            shutil.copyfileobj(src, out, 1 << 20)
        return True

    def put_new(self, key: str, data: bytes) -> bool:
        self.calls.append(("put_new", key))
        return create_once(self._file(key), data)

    def list(self, prefix: str) -> list[str]:
        self.calls.append(("list", prefix))
        return list_dir(self.root, prefix)


def open_store(env: Mapping[str, str]) -> S3Store | DirStore:
    """The configured store: P2M_S3_DIR (a directory), else the bucket (config part "store")."""
    d = config.tuning(env, "P2M_S3_DIR")
    if d:
        return DirStore(Path(d))
    st = config.store(env)
    return S3Store(st.bucket, st.region, config.tuning(env, "P2M_S3_ENDPOINT") or None)


def where(st: Store) -> str:
    """The store, for a log line."""
    return f"s3://{st.bucket}" if isinstance(st, HA.S3Store) else str(getattr(st, "root", st))


# ----------------------------------------------------------------------------- a task's paths


def raw_root(work: Path) -> Path:
    """The evidence folders (raw/<date>/<task>/) and the fetched selections (raw/<selection>/)."""
    return Path(work) / "raw"


@dataclass(frozen=True)
class Paths:
    """Where a task's state lives on this host."""

    raw: Path
    tree: Path
    run: Path
    work: Path
    task: str

    @classmethod
    def of(cls, work: Path, task: str, date: str) -> Paths:
        work = Path(work)
        return cls(
            raw_root(work) / date / task, work / "trees" / task / "ws", work / "runs" / f"p2m-{task}", work, task
        )

    @property
    def marker(self) -> Path:
        return self.work / "queue" / "ckpt" / f"{self.task}.json"

    def complete(self) -> bool:
        """The local copy can be resumed: its evidence, its tree and its HOME are here."""
        return (self.raw / "run.json").exists() and (self.tree / ".git").exists() and (self.run / "home").is_dir()

    def layout(self, remove: Callable[[Path], None] | None = None) -> K.Layout:
        return K.Layout(
            task=self.task,
            parts=[
                K.Part("raw", self.raw),
                K.Part("tree", self.tree, exclude=(".lake/packages",)),
                K.Part("run/home", self.run / "home"),
                K.Part("run/state/git", self.run / "state" / "git", optional=True, clear=self.run / "state"),
            ],
            notes=self.work / "queue",
            needs=(self.raw / "run.json", self.tree / ".git", self.run / "home"),
            work=str(self.work),
            remove=remove or shutil.rmtree,
        )


def ckpt_prefix(trial: str, task: str) -> str:
    return f"ckpt/{trial}/{task}/"


def evidence_prefix(task: str) -> str:
    return f"evidence/{task}/"


def forget(work: Path, task: str) -> None:
    """This host's note of a task's checkpoint (at the task's cleanup)."""
    (Path(work) / "queue" / "ckpt" / f"{task}.json").unlink(missing_ok=True)


def forget_evidence(work: Path, task: str) -> None:
    (Path(work) / "queue" / "evidence" / f"{task}.json").unlink(missing_ok=True)


def remote_manifest(st: Store, trial: str, task: str, which: str = "latest") -> dict[str, Any] | None:
    """The store's checkpoint manifest, or None when the task has none (a prefix listing: a missing key reads 403)."""
    return K.remote_manifest(st, ckpt_prefix(trial, task), which)


def progress(raw: Path) -> tuple[int, int]:
    """(rounds checked, steps so far) for the manifest."""
    try:
        rounds = len(json.loads((raw / "rounds.json").read_text()).get("rounds") or [])
    except (OSError, ValueError):
        rounds = 0
    try:
        steps = int(json.loads((raw / "run.json").read_text()).get("steps") or 0)
    except (OSError, ValueError, TypeError):
        steps = 0
    return rounds, steps


def save(st: Store, p: Paths, trial: str, date: str, why: str, worker: str = "", log: Log = _print) -> dict[str, Any]:
    """Pack the task and upload it as the newest checkpoint; its manifest. StoreError when it cannot."""
    if not p.complete():
        raise StoreError(f"{p.task}: nothing to checkpoint here (no run.json, tree or HOME)")
    rounds, steps = progress(p.raw)
    meta = {"trial": trial, "date": date, "rounds": rounds, "steps": steps}
    return K.save(st, p.layout(), ckpt_prefix(trial, p.task), why, worker=worker, meta=meta, log=log)


def restore(
    st: Store,
    p: Paths,
    trial: str,
    relink: Callable[[Path], None] | None = None,
    remove: Callable[[Path], None] | None = None,
    log: Log = _print,
) -> dict[str, Any] | None:
    """The store's newest checkpoint here when it is newer than this host's copy (or that is incomplete); its manifest,
    or None. `relink(tree)` rebuilds tree/.lake/packages; `remove(dir)` removes what the sandbox left root-owned.
    StoreError when a checkpoint exists but neither `latest` nor `previous` reads intact."""

    def label(m: dict[str, Any]) -> str:
        return f"{m.get('why')}, {m.get('rounds')} round(s), from {m.get('worker') or '?'}"

    after = (lambda: relink(p.tree)) if relink is not None else None
    return K.restore(st, p.layout(remove), ckpt_prefix(trial, p.task), after=after, log=log, label=label)


def _index_path(p: Paths) -> Path:
    return p.work / "queue" / "evidence" / f"{p.task}.json"


def sync_evidence(st: Store, p: Paths, date: str, log: Log = _print) -> int:
    """raw/<date>/<task>/ to evidence/<task>/: the changed files, then the index; the number of files sent."""
    return K.sync_evidence(st, p.raw, evidence_prefix(p.task), _index_path(p), {"task": p.task, "date": date}, log=log)


EVIDENCE_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
EVIDENCE_TASK = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")


def fetch_evidence(st: Store, task: str, root: Path, log: Log = _print) -> tuple[Path, int] | None:
    """evidence/<task>/ to root/<date>/<task>/ (files whose sha256 differs); (the folder, files fetched), or None.
    StoreError for a task name or an index date that is not one folder name (a stored index never picks the folder)."""
    if not EVIDENCE_TASK.fullmatch(task):
        raise StoreError(f"{task[:80]!r}: not a task id")

    def dest(ix: dict[str, Any]) -> Path:
        date = str(ix.get("date"))
        if not EVIDENCE_DATE.fullmatch(date):
            raise StoreError(f"{task}: the evidence index's date {date[:40]!r} is not a day (YYYY-MM-DD)")
        return Path(root) / date / task

    return K.fetch_evidence(st, evidence_prefix(task), dest, log=log)


# ----------------------------------------------------------------------------- trial bundles

BUNDLE_FORMAT = 1  # RELEASE.json eligibility `bundles`: the bundle format this release fetches
BUNDLE_PREFIX = "env/trial/"
TAR, MANIFEST = "bundle.tar", "manifest.json"
MARK = ".bundle"  # raw/<selection>/.bundle: the id of the bundle a fetched selection came from
BUNDLE_ID = re.compile(r"sha256-[0-9a-f]{64}")
SELECTION = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]{0,79}")
MAX_BUNDLE_BYTES = 64 << 20


class BundleError(Exception):
    """A bundle that cannot be fetched or trusted."""


def selection_ok(snap: object) -> bool:
    return isinstance(snap, str) and bool(SELECTION.fullmatch(snap)) and ".." not in snap


def bundle_ok(bid: object) -> bool:
    return isinstance(bid, str) and bool(BUNDLE_ID.fullmatch(bid))


def bundle_label(bid: str) -> str:
    """A task's public `bundle` label: the id's first 12 hex."""
    return bid[len("sha256-") :][:12]


def bundle_key(bid: str, name: str) -> str:
    return f"{BUNDLE_PREFIX}{bid}/{name}"


def _sha256(b: bytes) -> str:
    import hashlib

    return hashlib.sha256(b).hexdigest()


def unpack(tar: bytes, dest: Path) -> list[str]:
    """A bundle into the new directory `dest`: regular files and directories only, relative paths without `..`.
    Returns the files' paths. BundleError otherwise."""
    import io
    import tarfile

    dest.mkdir(parents=True)
    out: list[str] = []
    with tarfile.open(fileobj=io.BytesIO(tar), mode="r:") as tf:
        for m in tf.getmembers():
            name = m.name
            if not name or name.startswith("/") or "\\" in name or any(x in ("", ".", "..") for x in name.split("/")):
                raise BundleError(f"bad path in the bundle: {name!r}")
            if m.isdir():
                (dest / name).mkdir(parents=True, exist_ok=True)
                continue
            if not m.isfile():
                raise BundleError(f"not a regular file in the bundle: {name!r}")
            f = dest / name
            f.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(m)
            f.write_bytes(src.read() if src else b"")
            out.append(name)
    if "selection.json" not in out:
        raise BundleError("the bundle has no selection.json")
    return out


def _fetch_bundle(st: Store | None, bid: str) -> bytes:
    if st is None:
        raise BundleError("no store configured on this host (P2M_S3_BUCKET)")
    try:
        tar = st.get(bundle_key(bid, TAR))
    except (StoreError, OSError) as e:
        raise BundleError(f"fetch failed ({str(e)[:200]})") from None
    if len(tar) > MAX_BUNDLE_BYTES or _sha256(tar) != bid[len("sha256-") :]:
        raise BundleError("the fetched tar does not match its id")
    return tar


def _tree_files(d: Path) -> dict[str, bytes]:
    out = {"selection.json": (d / "selection.json").read_bytes()}
    m = d / "mirror"
    if m.is_dir():
        out.update({x.relative_to(d).as_posix(): x.read_bytes() for x in sorted(m.rglob("*")) if x.is_file()})
    return out


def _bundle_files(d: Path, names: list[str]) -> dict[str, bytes]:
    """The files a bundle's install is judged by, as they are under `d`: the bundle's own files (`names`, those
    present) and everything in mirror/ (a file the bundle lacks counts as a difference)."""
    out = {n: (d / n).read_bytes() for n in names if (d / n).is_file()}
    m = d / "mirror"
    if m.is_dir():
        out.update({x.relative_to(d).as_posix(): x.read_bytes() for x in sorted(m.rglob("*")) if x.is_file()})
    return out


def _install_beside(x: Path, d: Path, bid: str, names: list[str]) -> str | None:
    """The unpacked bundle `x` into the existing folder `d` (a date-named selection's folder can hold that day's
    evidence already); why not, or None. The mark is claimed first and atomically (a link fails when another install
    holds it), so two different bundles never mix; what a partial install left is kept only when it equals this
    bundle; selection.json, what makes the selection present, goes in last and only then."""
    files = [n for n in names if n != "selection.json"]
    want = _bundle_files(x, files)
    with contextlib.suppress(FileExistsError):  # held already: by this bundle (a partial install) or another
        os.link(x / MARK, d / MARK)
    have = (d / MARK).read_text().strip()
    if have != bid:
        return f"selection {d.name} is here from bundle {have}"
    for e in x.iterdir():
        if e.name not in (MARK, "selection.json") and not (d / e.name).exists():
            os.rename(e, d / e.name)
    if _bundle_files(d, files) != want:
        return f"raw/{d.name} holds files that differ from the bundle (a partial install?); remove them to go on"
    sel = d / "selection.json"
    if not sel.exists():
        os.rename(x / "selection.json", sel)
    elif sel.read_bytes() != (x / "selection.json").read_bytes():
        return f"raw/{d.name}/selection.json differs from the bundle's"
    return None


def ensure_bundle(spec: Mapping[str, Any], raw: Path, st: Store | None, log: Log = _print) -> str | None:
    """Make the selection of a claimed task's spec available as raw/<selection>/, from the bundle it names. None when
    it is (fetched now, before from the same bundle, or a copy here checked equal to the bundle once); else why not
    (the task is given back). A spec without `bundle` is left alone."""
    snap, bid = spec.get("selection"), spec.get("bundle")
    if not bid:
        return None
    if not (selection_ok(snap) and bundle_ok(bid)):
        return f"bundle {bid!r} of selection {snap!r}: not a bundle reference"
    assert isinstance(snap, str) and isinstance(bid, str)
    d = raw / snap
    what = f"bundle {bid} of selection {snap}"
    if (d / "selection.json").is_file():
        mark = d / MARK
        have = mark.read_text().strip() if mark.is_file() else None
        if have == bid:
            return None
        if have is not None:
            return f"selection {snap} is here from bundle {have}, the task wants {bid}"
        ok = d / f"{MARK}-checked-{bid[len('sha256-') :][:16]}"
        if ok.is_file():
            return None
        try:
            tar = _fetch_bundle(st, bid)
            with tempfile.TemporaryDirectory(dir=raw) as t:
                unpack(tar, Path(t) / "x")
                theirs = _tree_files(Path(t) / "x")
            if theirs != _tree_files(d):
                return f"{what}: this release's raw/{snap} differs from the bundle"
            ok.write_text(bid + "\n")
        except BundleError as e:
            return f"{what}: {e}"
        except OSError as e:
            return f"{what}: the release's copy could not be checked ({type(e).__name__})"
        return None
    raw.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{snap}.bundle-", dir=raw))
    try:
        tar = _fetch_bundle(st, bid)
        x = tmp / "x"
        names = unpack(tar, x)
        try:
            got: object = json.loads((x / "selection.json").read_text())
        except ValueError:
            return f"{what}: its selection.json is not JSON"
        named = got.get("snapshot") if isinstance(got, dict) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType] - JSON
        if named not in (None, snap):
            return f"bundle {bid} is selection {named}, the task names {snap}"
        (x / MARK).write_text(bid + "\n")
        if not d.exists():
            try:
                os.rename(x, d)  # atomic; a worker beside this one may have put it there first
            except OSError:
                if not (d / "selection.json").is_file():
                    raise
        else:
            why = _install_beside(x, d, bid, names)
            if why:
                return f"{what}: {why}"
        log(f"bundle {bundle_label(bid)}: selection {snap} fetched and checked")
    except BundleError as e:
        return f"{what}: {e}"
    except OSError as e:
        return f"{what}: could not be unpacked here ({type(e).__name__})"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    mark = d / MARK
    have = mark.read_text().strip() if mark.is_file() else None
    return None if have == bid else f"selection {snap} is here from bundle {have}, the task wants {bid}"
