# SPDX-License-Identifier: Apache-2.0
"""A selection's trial bundle, built and published: the research runtime's format, byte for byte, so the same
selection gives the same id whichever poster builds it (the runner's side, `store.ensure_bundle`, fetches it).

A bundle is one uncompressed tar, the same bytes from the same files (sorted entries, mtime 0, uid/gid 0, no owner
names, modes 644/755): `selection.json` and `mirror/**` from raw/<selection>/, and `aliases.jsonl`, the leaf
registry's lines of that selection (a record; nothing on the runner reads it). Its id is `sha256-<hex>` of the tar. In
the store: env/trial/<id>/bundle.tar, then env/trial/<id>/manifest.json (written last: the commit point). A bundle is
never rewritten.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from prove2me_agent.runtime.store import (
    BUNDLE_FORMAT,
    MANIFEST,
    MAX_BUNDLE_BYTES,
    TAR,
    BundleError,
    bundle_key,
    selection_ok,
)

if TYPE_CHECKING:
    from aisathome_harness.checkpoint import Store

Json = dict[str, Any]


def _sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def files(snap: str, root: Path) -> list[tuple[str, bytes]]:
    """The bundle's files, sorted by path: (path in the bundle, bytes). BundleError when the selection is not in
    `root` (the folder that holds raw/ and leaves.jsonl), or when a path in it is a symlink."""
    if not selection_ok(snap):
        raise BundleError(f"bad selection name {snap!r}")
    d = root / "raw" / snap
    sel = d / "selection.json"
    for q in (root / "raw", d, sel):  # nothing outside the selection reaches the bucket
        if q.is_symlink():
            raise BundleError(f"{q.relative_to(root).as_posix()} is a symlink")
    if not sel.is_file():
        raise BundleError(f"no raw/{snap}/selection.json")
    out = [("selection.json", sel.read_bytes())]
    mirror = d / "mirror"
    if mirror.is_symlink():
        raise BundleError(f"raw/{snap}/mirror is a symlink")
    if mirror.is_dir():
        for p in sorted(mirror.rglob("*")):
            if p.is_symlink():
                raise BundleError(f"raw/{snap}/{p.relative_to(d).as_posix()} is a symlink")
            if p.is_file():
                out.append((p.relative_to(d).as_posix(), p.read_bytes()))
    reg = root / "leaves.jsonl"
    lines: list[str] = []
    if reg.is_file():
        for line in reg.read_text(encoding="utf-8").splitlines():
            try:
                row: object = json.loads(line) if line.strip() else None
            except ValueError:
                continue
            if isinstance(row, dict) and cast(Json, row).get("selection") == snap:
                lines.append(line)
    out.append(("aliases.jsonl", ("\n".join(lines) + "\n" if lines else "").encode()))
    return sorted(out)


def pack(entries: list[tuple[str, bytes]]) -> bytes:
    """A tar of `entries`, the same bytes for the same entries (directories implied by the paths, added in order)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tf:  # long mirror paths
        seen: set[str] = set()
        for path, data in sorted(entries):
            parts = path.split("/")
            for i in range(1, len(parts)):
                dname = "/".join(parts[:i])
                if dname not in seen:
                    seen.add(dname)
                    ti = tarfile.TarInfo(dname)
                    ti.type, ti.mode, ti.mtime = tarfile.DIRTYPE, 0o755, 0
                    tf.addfile(ti)
            ti = tarfile.TarInfo(path)
            ti.size, ti.mode, ti.mtime = len(data), 0o644, 0
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


@dataclass(frozen=True)
class Built:
    id: str
    tar: bytes
    manifest: Json


def build(snap: str, root: Path, *, trial: str | None, tooling_commit: str | None, now: str | None = None) -> Built:
    """The bundle of selection `snap` in `root`."""
    fs = files(snap, root)
    tar = pack(fs)
    if len(tar) > MAX_BUNDLE_BYTES:  # never publish what every runner would refuse
        raise BundleError(f"{snap}: {len(tar)} bytes, over the runners' {MAX_BUNDLE_BYTES} limit")
    bid = "sha256-" + _sha256(tar)
    manifest: Json = {
        "format": BUNDLE_FORMAT,
        "id": bid,
        "selection": snap,
        "trial": trial,
        "bytes": len(tar),
        "files": [{"path": p, "sha256": _sha256(b), "bytes": len(b)} for p, b in fs],
        "settings_sha256": None,
        "tooling_commit": tooling_commit,
        "created": now or dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    return Built(bid, tar, manifest)


def exists(st: Store, bid: str) -> bool:
    """The bundle is in the store (its manifest, written last, is there)."""
    return bundle_key(bid, MANIFEST) in st.list(bundle_key(bid, ""))


def upload(st: Store, b: Built) -> bool:
    """The bundle into the store unless it is there (True: uploaded). The tar first, the manifest last; a bundle
    already there is checked byte for byte, never rewritten."""
    if exists(st, b.id):
        if _sha256(st.get(bundle_key(b.id, TAR))) != b.id[len("sha256-") :]:
            raise BundleError(f"{b.id}: the store's tar does not match its id")
        return False
    st.put(bundle_key(b.id, TAR), b.tar)  # the same bytes whoever writes them (the id is their hash)
    if exists(st, b.id):  # another publisher's manifest came first: keep it
        return False
    st.put(bundle_key(b.id, MANIFEST), (json.dumps(b.manifest, ensure_ascii=False, indent=1) + "\n").encode())
    return True


def tooling_commit(root: Path) -> str | None:
    """The commit of the tree that holds the trial's inputs (12 hex), for the manifest's record; None outside git."""
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short=12", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return (out.stdout.strip() or None) if out.returncode == 0 else None
