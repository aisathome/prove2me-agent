# SPDX-License-Identifier: Apache-2.0
"""The leaf registry (`leaves.jsonl`, the research runtime's file, read only): one line per sighting of a theorem,
{"id", "theorem_id", "theorem", "alias", "selection", "group", ...}. A leaf's id is `p2m-` and the first 6 (or 8) hex
of its theorem's id; a plan names a leaf by id, a selection by its alias there."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, cast

Json = dict[str, Any]
UUID_RE = re.compile(r"^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$")
LEAF_ID_RE = re.compile(r"^p2m-[0-9a-f]{6}(?:[0-9a-f]{2})?$")


class RegistryError(ValueError):
    """A registry that does not read, or a leaf it does not name once."""


def theorem_hex(theorem_id: object) -> str:
    t = str(theorem_id or "").strip().lower()
    if not UUID_RE.match(t):
        raise RegistryError(f"theorem_id {theorem_id!r} is not a UUID")
    return t.replace("-", "")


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
        taken: dict[str, str] = {}
        for r in self.lines:
            h = theorem_hex(r.get("theorem_id"))
            lid = str(r.get("id") or "")
            if lid in taken and taken[lid] != h:
                raise RegistryError(f"{path.name}: {lid} names two theorems")
            x = self.by_theorem.get(h)
            if x is None:
                self.by_theorem[h] = {"id": lid, "theorem_id": r["theorem_id"], "theorem": r.get("theorem")}
                taken[lid] = h
            elif x["id"] != lid:
                raise RegistryError(f"{path.name}: theorem {r['theorem_id']} has two ids ({x['id']}, {lid})")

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
