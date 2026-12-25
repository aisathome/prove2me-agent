# SPDX-License-Identifier: Apache-2.0
"""The live recheck of a trial's candidates, before they are chosen: a candidate that fails it is replaced by the next
one in its order.

Per row, read-only GETs: the definitions closure (walked; missing modules fetched), for a new candidate the
namespace's siblings (the reuse check), then the live status, submissions and decompositions (one refresh each) and
the parent (orphan) check. Each row gives one record (`Item`), the research recheck's format, so a recorded recheck
replays unchanged (`Recorded`): its status, flags and notes, whether the live statement and preamble are the ones the
row holds, the orphan check, and for a new candidate its candidate record (`checks.candidate`), which the fill and the
writer read.

A row fails the recheck (`failed`) when it is not Open, has a flag, or its statement changed (or could not be read);
a new candidate also when its parent check is incomplete or a proof by reuse is likely.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, TypedDict, cast

from . import api, checks, lean
from .cache import Cache
from .facts import SubmissionsRule
from .lookups import Lookups, empty_snapshot
from .shapes import Candidate, Defs, Readings, Row

Json = dict[str, Any]
Half = Literal["new", "retry"]


class Item(TypedDict, total=False):
    leaf_id: str
    half: str  # "new <class>" or "failed <selection>" (the research recheck's words)
    theorem_id: str
    name: str
    closure_now: list[str]
    defs_failed: list[str]
    flags: list[str]
    notes: list[str]
    reuse_likely: bool
    parent_checked: bool
    orphan: bool
    orphan_parents: list[Json]
    status: str | None
    statement_same: bool | None
    preamble_same: bool | None
    candidate: Candidate


def is_new(x: Mapping[str, Any]) -> bool:
    return str(x.get("half") or "").startswith("new")


def failed(x: Mapping[str, Any]) -> list[str]:
    """Why a recheck record keeps its row out ([] when it passed)."""
    why: list[str] = []
    if x.get("status") != "Open":
        why.append(f"status {x.get('status')}")
    why += list(x.get("flags") or [])
    if x.get("statement_same") is not True:
        why.append("statement changed or not read")
    if is_new(x):
        if not x.get("parent_checked"):
            why.append("parent check incomplete")
        if x.get("reuse_likely"):
            why.append("likely proved by reuse (proved siblings)")
    return why


class Checker(Protocol):
    """What the selection asks of a recheck: one record per row, or None when it cannot check it (a recorded recheck
    without that row, a spent budget)."""

    @property
    def requests(self) -> int: ...

    def check(self, row: Row, leaf_id: str, half: str) -> Item | None: ...


class _Keep:
    """A client that keeps each theorem's detail answer (for the statement comparison)."""

    def __init__(self, c: api.Client) -> None:
        self.c = c
        self.details: dict[str, Json] = {}
        self.requests: int = c.requests
        self.cap: int | None = c.cap

    def get(self, path: str) -> tuple[int, Any]:
        try:
            code, d = self.c.get(path)
        finally:
            self.requests = self.c.requests
        if path.startswith("/theorems/") and path.count("/") == 2 and code == 200 and isinstance(d, dict):
            self.details[path.split("/")[2].split("?")[0]] = cast(Json, d)
        out: tuple[int, Any] = (code, cast(Any, d))
        return out


@dataclass
class Live:
    """The live recheck, against prove2me (`client`, capped at the recheck's request budget)."""

    client: api.Client
    cache: Cache
    defs: Defs
    readings: Readings  # the catalog's, by theorem name
    rev: str
    rule: SubmissionsRule
    broken: frozenset[str]
    max_closure: int
    spent: bool = False
    _keep: _Keep = field(init=False)
    _lk: Lookups = field(init=False)

    def __post_init__(self) -> None:
        self._keep = _Keep(self.client)
        self._lk = Lookups(self._keep, self.cache, self.defs, self.rev, max_closure=self.max_closure)

    @property
    def requests(self) -> int:
        return self.client.requests

    def check(self, row: Row, leaf_id: str, half: str) -> Item | None:
        if self.spent:
            return None
        snap = empty_snapshot()
        tid = row["theorem_id"]
        try:
            missing = sorted(self._lk.walk_defs(row))
            if half.startswith("new"):
                self._lk.ns(lean.namespace(row["theorem_name"]), snap)
            self._lk.refresh([row], snap)
            self._lk.parent(row, snap)
        except api.BudgetSpent:
            self.spent = True
            return None
        x = checks.candidate(
            row, snap, self.defs, self.readings, self.rule, broken=self.broken, max_closure=self.max_closure
        )
        d: Json = self._keep.details.get(tid) or {}
        det: Json = snap["detail"].get(tid) or {}
        live_stmt, live_pre = d.get("formal_statement"), d.get("preamble")
        item: Item = {
            "leaf_id": leaf_id,
            "half": half,
            "theorem_id": tid,
            "name": row["theorem_name"],
            "closure_now": list(x["closure"]),
            "defs_failed": missing,
            "flags": list(x["flags"]),
            "notes": list(x["notes"]),
            "reuse_likely": x["reuse_likely"],
            "parent_checked": x["parent_checked"],
            "orphan": x["orphan"],
            "orphan_parents": [dict(p) for p in x["orphan_parents"]],
            "status": det.get("status"),
            "statement_same": None
            if live_stmt is None
            else str(live_stmt).strip() == str(row.get("formal_statement") or "").strip(),
            # recorded, not a failure: as the hand-run recheck did, only a changed statement fails a row (`failed`)
            "preamble_same": None
            if live_pre is None
            else str(live_pre).strip() == str(row.get("preamble") or "").strip(),
        }
        if half.startswith("new"):
            item["candidate"] = x
        return item


@dataclass
class Recorded:
    """A recorded recheck: the records of earlier recheck files, by leaf id (a later file's record wins). A row it has
    no record of is not checked (None): it is skipped, never taken."""

    items: dict[str, Item]
    requests: int = 0

    @classmethod
    def load(cls, paths: Iterable[Path]) -> Recorded:
        items: dict[str, Item] = {}
        for p in paths:
            doc: object = json.loads(p.read_text(encoding="utf-8"))
            raw: object = cast(Json, doc).get("items") if isinstance(doc, dict) else None
            if not isinstance(raw, list):
                raise ValueError(f"{p}: not a recheck record (no `items` list)")
            for x in cast(list[object], raw):
                if isinstance(x, dict) and isinstance(cast(Json, x).get("leaf_id"), str):
                    items[str(cast(Json, x)["leaf_id"])] = cast(Item, x)
        return cls(items)

    def check(self, row: Row, leaf_id: str, half: str) -> Item | None:
        x = self.items.get(leaf_id)
        if x is None or is_new(x) != half.startswith("new"):
            return None
        return x


@dataclass
class Unchecked:
    """No recheck at all (a dry run without a recorded recheck): every row passes as the catalog shows it. Nothing
    from it may be posted; the output says so."""

    defs: Defs
    readings: Readings
    rule: SubmissionsRule
    broken: frozenset[str]
    max_closure: int
    requests: int = 0

    def check(self, row: Row, leaf_id: str, half: str) -> Item | None:
        snap = empty_snapshot()
        tid = row["theorem_id"]
        snap["detail"][tid] = {"status": "Open"}
        snap["subs"][tid] = []
        snap["decomp"][tid] = {"decompositions": []}
        x = checks.candidate(
            row, snap, self.defs, self.readings, self.rule, broken=self.broken, max_closure=self.max_closure
        )
        item: Item = {
            "leaf_id": leaf_id,
            "half": half,
            "theorem_id": tid,
            "name": row["theorem_name"],
            "closure_now": list(x["closure"]),
            "defs_failed": [],
            "flags": [],
            "notes": ["not rechecked (a dry run)"],
            "reuse_likely": False,
            "parent_checked": True,
            "orphan": False,
            "orphan_parents": [],
            "status": "Open",
            "statement_same": True,
            "preamble_same": True,
        }
        if half.startswith("new"):
            item["candidate"] = {**x, "flags": [], "parent_checked": True, "orphan": False, "reuse_likely": False}
        return item
