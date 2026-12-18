# SPDX-License-Identifier: Apache-2.0
"""The leaf registry (`leaves.jsonl`, the research layout's file): one line per sighting of a theorem, {"id",
"theorem_id", "theorem", "alias", "selection", "group", "origin", "first_seen", "added"}. A leaf's id is `p2m-` and
the first 6 hex of its theorem's id, 8 when those 6 are already another theorem's (`leaf_id`); a plan names a leaf by
id, a selection by its alias there.

The file is append-only: an id never changes and a line is never rewritten. Its writers (`sync`, the research
layout's `p2m_ids.py sync` ported, and `trial write`) take `leaves.jsonl.lock` (`lock`) for the read and the append.
"""

from __future__ import annotations

import contextlib
import fcntl
import glob
import json
import re
from collections.abc import Generator, Mapping
from pathlib import Path
from typing import Any, cast

Json = dict[str, Any]
UUID_RE = re.compile(r"^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$")
LEAF_ID_RE = re.compile(r"^p2m-[0-9a-f]{6}(?:[0-9a-f]{2})?$")
PREFIX = "p2m-"
FIELDS = ("id", "theorem_id", "theorem", "alias", "selection", "group", "origin", "first_seen", "added")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")
ORIGIN_MAX = 200  # a line's origin: the selection's mode, cut


class RegistryError(ValueError):
    """A registry that does not read, or a leaf it does not name once."""


def theorem_hex(theorem_id: object) -> str:
    t = str(theorem_id or "").strip().lower()
    if not UUID_RE.match(t):
        raise RegistryError(f"theorem_id {theorem_id!r} is not a UUID")
    return t.replace("-", "")


def leaf_id(theorem_id: object, taken: Mapping[str, str]) -> str:
    """A theorem's leaf id: its id in `taken` (leaf id -> theorem hex, the registry's) when it has one, else `p2m-`
    and 6 hex, or 8 when the 6 are another theorem's in `taken` (an earlier id never changes)."""
    h = theorem_hex(theorem_id)
    for i, t in taken.items():
        if t == h:
            return i
    for n in (6, 8):
        if not any(t[:n] == h[:n] for t in taken.values()):
            return PREFIX + h[:n]
    raise RegistryError(f"leaf id: {h[:8]} is shared with another theorem in the registry; extend the rule (10 hex)")


@contextlib.contextmanager
def lock(path: Path) -> Generator[None]:
    """The registry's writers one at a time: `<registry>.lock`, a POSIX flock (not re-entrant)."""
    with open(path.with_name(path.name + ".lock"), "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


class Registry:
    """leaves.jsonl, folded by theorem: an id names one theorem and a theorem has one id."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lines: list[Json] = []
        if path.exists():
            for n, x in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if not x.strip():
                    continue
                try:
                    row = json.loads(x)
                except ValueError as e:
                    raise RegistryError(f"{path.name}:{n}: {e}") from None
                if not isinstance(row, dict):
                    raise RegistryError(f"{path.name}:{n}: not an object")
                self.lines.append(cast(Json, row))
        self.by_theorem: dict[str, Json] = {}
        self.taken: dict[str, str] = {}  # leaf id -> theorem hex
        for r in self.lines:
            self._fold(r)

    def _fold(self, r: Json) -> None:
        h = theorem_hex(r.get("theorem_id"))
        lid = str(r.get("id") or "")
        if lid in self.taken and self.taken[lid] != h:
            raise RegistryError(f"{self.path.name}: {lid} names two theorems")
        x = self.by_theorem.get(h)
        if x is None:
            self.by_theorem[h] = {"id": lid, "theorem_id": r["theorem_id"], "theorem": r.get("theorem")}
            self.taken[lid] = h
        elif x["id"] != lid:
            raise RegistryError(f"{self.path.name}: theorem {r['theorem_id']} has two ids ({x['id']}, {lid})")

    def first_lines(self) -> dict[str, Json]:
        """Each leaf id's first line."""
        out: dict[str, Json] = {}
        for r in self.lines:
            out.setdefault(str(r.get("id")), r)
        return out

    def seen(self, theorem_id: object, alias: object, selection: str) -> bool:
        h = theorem_hex(theorem_id)
        return any(
            theorem_hex(r.get("theorem_id")) == h and r.get("alias") == alias and r.get("selection") == selection
            for r in self.lines
        )

    def add(self, lf: Json, selection: str, origin: str | None, first_seen: str | None, today: str) -> Json | None:
        """A selection's leaf as a new line (kept in memory; `append` writes it), None when that sighting (theorem,
        alias, selection) is already in."""
        x = self.by_theorem.get(theorem_hex(lf.get("theorem_id")))
        lid = str(x["id"]) if x else leaf_id(lf.get("theorem_id"), self.taken)
        if self.seen(lf.get("theorem_id"), lf.get("id"), selection):
            return None
        line: Json = {
            "id": lid,
            "theorem_id": lf["theorem_id"],
            "theorem": lf.get("theorem_name"),
            "alias": lf.get("id"),
            "selection": selection,
            "group": lf.get("group"),
            "origin": (origin or "")[:ORIGIN_MAX] or None,
            "first_seen": first_seen,
            "added": today,
        }
        self.lines.append(line)
        self._fold(line)
        return line

    def append(self, lines: list[Json]) -> None:
        """The lines at the end of the file (never a rewrite)."""
        if not lines:
            return
        with open(self.path, "a", encoding="utf-8") as fh:
            for line in lines:
                fh.write(json.dumps({k: line.get(k) for k in FIELDS}, ensure_ascii=False) + "\n")

    def id_of(self, theorem_id: object) -> str | None:
        x = self.by_theorem.get(theorem_hex(theorem_id))
        return str(x["id"]) if x else None

    def find(self, lid: str) -> Json | None:
        """The theorem a leaf id names: {"id", "theorem_id", "theorem"}."""
        return next((x for x in self.by_theorem.values() if x["id"] == lid), None)

    def alias_in(self, lid: str, selection: str) -> str:
        """The alias a leaf id has in a selection (a plan names leaves by id; a selection lists them by alias)."""
        hits = sorted(
            {str(r.get("alias")) for r in self.lines if r.get("id") == lid and r.get("selection") == selection}
        )
        if len(hits) != 1:
            raise RegistryError(
                f"{lid}: {'not in' if not hits else 'several aliases in'} selection {selection} ({self.path.name})"
            )
        return hits[0]

    def leaf_ref(self, lf: Json, selection: str) -> str:
        """A selection's leaf's id; RegistryError when it is not registered."""
        lid = self.id_of(lf.get("theorem_id"))
        if not lid:
            raise RegistryError(f"{lf.get('id')} ({selection}) is not in {self.path.name}: register it first")
        return lid


def selection_meta(sel: Json, name: str) -> tuple[str | None, str | None]:
    """(origin: how the selection drew its leaves, its `mode`; first seen: its date, from `asof` or the folder)."""
    asof = str(sel.get("asof") or "")[:10] or (name[:10] if DATE_RE.match(name) else None)
    return (str(sel.get("mode") or "") or None), asof


def sync(raw: Path, reg: Registry, today: str, only: str | None = None) -> list[Json]:
    """Every leaf of raw/*/selection.json (or of raw/<only>/ alone), in selection order, not yet in the registry, as
    new lines (in `reg`'s memory; the caller appends them under `lock`)."""
    new: list[Json] = []
    for f in sorted(glob.glob(str(raw / (only or "*") / "selection.json"))):  # the research tool's order
        name = Path(f).parent.name
        doc: object = json.loads(Path(f).read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            raise RegistryError(f"{name}/selection.json: not an object")
        sel = cast(Json, doc)
        origin, first = selection_meta(sel, name)
        leaves: list[Any] = sel.get("leaves") or []
        for lf in leaves:
            if not isinstance(lf, dict) or not cast(Json, lf).get("theorem_id"):
                continue
            line = reg.add(cast(Json, lf), name, origin, first, today)
            if line:
                new.append(line)
    return new
