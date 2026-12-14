# SPDX-License-Identifier: Apache-2.0
"""The lookup cache: what earlier selections fetched from prove2me, so a selection does not ask again.

Per theorem it keeps `subs` (submissions), `decomp` (decompositions) and `status` (the latest status any listing
showed); per namespace the siblings query (`ns`); per definition slug the definition record (or None when the name
did not resolve). Each part carries `at`, the UTC time it was fetched. Errors are never cached.

Freshness (RULES.md, "Lookup cache"): out facts are sticky (Proved stays Proved; an accepted or pending submission,
an accepted reduction), except a submissions list kept out only by pending submissions. Clean facts expire:
definitions after 30 days (an unresolved name after 2), the siblings query after 2 days (it decides reuse-likely and
the namespace caps), submissions, decompositions and status after 14 days. A leaf's status, submissions and
decompositions are always fetched live again just before a plan is written (the shortlist refresh), so a plan never
rests on a cached fact.

The file is one gzipped JSON. Saving takes a file lock, re-reads the file and merges part by part (a sticky out fact
wins, else the later fetch), so two selections running at once keep each other's lookups.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import gzip
import json
import os
from pathlib import Path
from typing import Any, TypeGuard, cast

from .facts import SubmissionsRule, out_value, sticky
from .shapes import CacheData, Entry, KeyKind, Row

VERSION = 1
FILE = "lookup-cache.json.gz"
MAX_AGE_H = {"defs": 30 * 24, "defs_unresolved": 48, "ns": 48, "subs": 14 * 24, "decomp": 14 * 24, "status": 14 * 24}


def empty() -> CacheData:
    return {"version": VERSION, "theorems": {}, "ns": {}, "defs": {}}


def hours_between(a: str, b: str) -> float:
    return (dt.datetime.fromisoformat(b[:19]) - dt.datetime.fromisoformat(a[:19])).total_seconds() / 3600


class Cache:
    def __init__(self, rule: SubmissionsRule, path: Path | None = None, data: CacheData | None = None):
        self.rule: SubmissionsRule = rule
        self.path = path
        self.data = data or empty()

    @classmethod
    def load(cls, folder: Path, rule: SubmissionsRule) -> Cache:
        path = Path(folder) / FILE
        return cls(rule, path, _read(path))

    def save(self) -> None:
        """Lock, re-read, merge this process's parts in, write atomically."""
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.with_suffix(".lock"), "w") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            data = self._merge(_read(self.path), self.data)
            tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
            with gzip.open(tmp, "wt") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, self.path)
            self.data = data

    def _newer(self, old: Entry | None, new: Entry, part: str) -> bool:
        if old is None:
            return True
        o, n = sticky(part, old.get("v"), self.rule), sticky(part, new.get("v"), self.rule)
        if o != n:
            return n
        return new["at"] >= old["at"]

    def _merge(self, base: CacheData, other: CacheData) -> CacheData:
        for tid, e in other.get("theorems", {}).items():
            b = base["theorems"].setdefault(tid, {})
            for part, rec in e.items():
                if self._newer(b.get(part), rec, part):
                    b[part] = rec
        keys: tuple[KeyKind, ...] = ("ns", "defs")
        for key in keys:
            for k, rec in other.get(key, {}).items():
                if self._newer(base[key].get(k), rec, key):
                    base[key][k] = rec
        return base

    # ------------------------------------------------------------------ parts

    def get(self, tid: str, part: str) -> Entry | None:
        return self.data["theorems"].get(tid, {}).get(part)

    def put(self, tid: str, part: str, v: Any, at: str, src: str | None = None) -> None:
        rec: Entry = {"v": v, "at": at}
        if src:
            rec["src"] = src
        e = self.data["theorems"].setdefault(tid, {})
        if self._newer(e.get(part), rec, part):
            e[part] = rec

    def get_key(self, kind: KeyKind, key: str) -> Entry | None:
        return self.data[kind].get(key)

    def put_key(self, kind: KeyKind, key: str, v: Any, at: str) -> None:
        rec: Entry = {"v": v, "at": at}
        if self._newer(self.data[kind].get(key), rec, kind):
            self.data[kind][key] = rec

    def statuses_from_rows(self, rows: list[Row], at: str, src: str) -> None:
        for r in rows or []:
            if r.get("theorem_id") and r.get("status"):
                self.put(r["theorem_id"], "status", r["status"], at, src)

    def fresh(self, rec: Entry | None, part: str, now: str) -> TypeGuard[Entry]:
        """May `rec` stand in for a live lookup at `now`? A sticky out fact always may."""
        if rec is None:
            return False
        if sticky(part, rec.get("v"), self.rule):
            return True
        key = "defs_unresolved" if part == "defs" and rec.get("v") is None else part
        return hours_between(rec["at"], now) <= MAX_AGE_H[key]

    def out_reason(self, tid: str, now: str | None = None) -> str | None:
        """Why the theorem is out by its cached facts, or None. A non-sticky out fact counts only while fresh (with
        `now`; without, always)."""
        for part in ("status", "subs", "decomp"):
            rec = self.get(tid, part)
            why = rec and out_value(part, rec["v"], self.rule)
            if why and (now is None or self.fresh(rec, part, now)):
                return why
        return None


def _read(path: Path) -> CacheData:
    if not path.exists():
        return empty()
    with gzip.open(path, "rt") as f:
        d = json.load(f)
    if d.get("version") != VERSION:
        raise SystemExit(f"lookup cache {path}: version {d.get('version')} (this code reads {VERSION})")
    return cast(CacheData, {**empty(), **d})  # the file's parts over the empty ones, as they were written
