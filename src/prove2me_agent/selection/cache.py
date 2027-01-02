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
wins, else the later fetch), so two selections running at once keep each other's lookups. When the file is still the
one this process loaded or last wrote (the same inode, size and times) there is nothing to merge, and it is not read
a second time.

`save(prune_at=<the run's time>)` also drops the entries no reader can use any more: a theorem's submissions,
decompositions or status, or a definition, that is neither fresh at that time nor sticky under any submissions rule
(the file may be shared by selections under different rules, so a fact one of them keeps is kept). A reader of those
parts
asks `fresh` before it uses one (the one that does not only copies it into the snapshot of a theorem another fact
already put out), so a dropped entry and an expired one give the same choice. The siblings queries (`ns`) are never
dropped: the ranking reads them past their age (a namespace with enough Proved siblings stays reuse-likely, and a
known namespace costs a lookup one request less), so dropping one could change a later selection's order.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import gzip
import json
import os
from pathlib import Path
from typing import Any, TypeGuard, cast

from .facts import SUBMISSIONS_RULES, SubmissionsRule, out_value, sticky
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
        self._seen: Seen | None = None  # the file `data` holds all of: the one loaded, or last written

    @classmethod
    def load(cls, folder: Path, rule: SubmissionsRule) -> Cache:
        path = Path(folder) / FILE
        data, seen = _read(path)
        c = cls(rule, path, data)
        c._seen = seen
        return c

    def save(self, prune_at: str | None = None) -> None:
        """Lock, re-read (unless the file is the one this process read or wrote last), merge this process's parts
        in, drop what expired by `prune_at` when it is given (the module text), write atomically."""
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.with_suffix(".lock"), "w") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            data = self.data
            if self._seen is None or _stat(self.path) != self._seen:  # another process wrote it: keep its lookups
                data = self._merge(_read(self.path)[0], self.data)
            if prune_at is not None:
                self._prune(data, prune_at)
            tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
            with gzip.open(tmp, "wt") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, self.path)
            self.data, self._seen = data, _stat(self.path)  # under the lock: the file just written

    def _prune(self, data: CacheData, now: str) -> None:
        """Drop the theorem parts and the definitions that are neither fresh at `now` nor sticky, under this rule or
        another (a selection under another rule may read the same file); `ns` is kept."""

        def keep(rec: Entry, part: str) -> bool:
            return self.fresh(rec, part, now) or any(sticky(part, rec.get("v"), r) for r in SUBMISSIONS_RULES)

        for tid in list(data["theorems"]):
            e = data["theorems"][tid]
            for part in [p for p, rec in e.items() if not keep(rec, p)]:
                del e[part]
            if not e:
                del data["theorems"][tid]
        for k in [k for k, rec in data["defs"].items() if not keep(rec, "defs")]:
            del data["defs"][k]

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


Seen = tuple[int, int, int, int]  # a file by its inode, size, and modification and change times (ns)


def _seen(st: os.stat_result) -> Seen:
    return (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _stat(path: Path) -> Seen | None:
    try:
        return _seen(path.stat())
    except OSError:
        return None


def _read(path: Path) -> tuple[CacheData, Seen | None]:
    """The file's data and which file it was (None: there is none, and the data is empty)."""
    try:
        raw = open(path, "rb")  # noqa: SIM115  (closed below, with the gzip reader over it)
    except FileNotFoundError:
        return empty(), None
    with raw, gzip.open(raw, "rt") as f:
        seen = _seen(os.fstat(raw.fileno()))
        d = json.load(f)
    if d.get("version") != VERSION:
        raise SystemExit(f"lookup cache {path}: version {d.get('version')} (this code reads {VERSION})")
    return cast(CacheData, {**empty(), **d}), seen  # the file's parts over the empty ones, as they were written
