# SPDX-License-Identifier: Apache-2.0
"""The cheap lookup of a candidate, through the lookup cache, into the run's snapshot.

Order (RULES.md, "Lookups"): what is known already first (an out fact in the cache or the snapshot stops it), then
the definitions closure (it stops as soon as the closure is out: more modules than `selection.max_closure`, a platform
theorem, a definition that does not exist; it resolves at most `lean.fetch_cap` of that limit), then the siblings
query, submissions and decompositions, stopping at the first out fact. A theorem that is out needs nothing more, so
most of the budget goes to candidates that can still be used.

Definitions are asked up to ten names a request (`/definitions?q=a&q=b...`), for the candidate and the next rows in
the lookup order; a name a batch does not resolve exactly is asked again on its own, by exact name, so a batch never
decides that a definition is missing. A failed request is never cached and never read as "absent".

The snapshot (a plain dict) holds what this run saw: `ns`, `subs`, `decomp`, `detail`, `missions`, `mission_main`,
`graphs`, `theorems` (name-encoded parents), and `fetched` (where and when each part came from).
"""

from __future__ import annotations

import itertools
from collections import Counter
from typing import Any, Literal, TypedDict, TypeGuard, assert_never

from . import api, lean
from .cache import Cache
from .facts import SUB_KEYS, detail_out, out_value
from .shapes import Defs, Entry, Row, Snapshot, is_obj, or_empty, or_list
from .store import utcnow

DEF_BATCH = 10  # names per batched definitions request
DEF_BATCH_LIMIT = 5  # rows per name the batched request asks for (the exact name is not always the top hit)
DEF_Q_MAX = 160  # longer names are asked one at a time
DEF_LOOKAHEAD = 25  # rows ahead in the lookup order whose definitions fill a batch
LOOKUP_REST = 4  # requests a lookup makes after its definitions: siblings, submissions, decompositions, a token
DEF_FIELDS = (
    "definition_id",
    "definition_name",
    "definition_title",
    "definition",
    "mathlib_rev",
    "created_at",
    "source",
    "visibility",
    "deprecated_at",
)
ROW_KEYS = (
    "theorem_id",
    "theorem_name",
    "theorem_title",
    "status",
    "created_at",
    "created_by_username",
    "tags",
    "preamble",
    "formal_statement",
    "deprecated_at",
    "mathlib_rev",
    "visibility",
)
NODE_KEYS = (
    "node_type",
    "node_id",
    "theorem_id",
    "theorem_name",
    "status",
    "parent_theorem_id",
    "username",
    "created_by_username",
    "deprecated_at",
    "submission_id",
)
_UNKNOWN = object()
TheoremPart = Literal["subs", "decomp"]


class NotClean(TypedDict):
    """A chosen row the shortlist refresh found no longer clean, and why."""

    theorem_id: str
    theorem_name: str
    why: list[str]


_RUNS = itertools.count(1)


def empty_snapshot() -> Snapshot:
    return {
        "ns": {},
        "subs": {},
        "decomp": {},
        "detail": {},
        "missions": {},
        "mission_main": {},
        "graphs": {},
        "theorems": {},
        "fetched": {},
    }


def trim(row: Row) -> Row:
    return {k: row.get(k) for k in ROW_KEYS}


def _missing(store: dict[str, Any], key: str) -> bool:
    v = store.get(key)
    return not is_obj(v) or "error" in v


class Lookups:
    """Lookups for one run. `client` makes the live requests (counted and capped by the client), `cache` stands in
    for them while fresh, `defs` is the run's definitions dict (slug -> record, or None for a name asked and absent),
    `rev` the Mathlib revision definitions must match, `max_closure` the settings' closure limit (a closure is resolved
    up to `lean.fetch_cap` of it). `now` fixes the clock (replays)."""

    def __init__(
        self,
        client: api.Client,
        cache: Cache,
        defs: Defs,
        rev: str,
        now: str | None = None,
        def_batch: int = DEF_BATCH,
        *,
        max_closure: int,
    ):
        self.c, self.cache, self.defs, self.rev = client, cache, defs, rev
        self.max_closure = max_closure
        self.fetch_cap = lean.fetch_cap(max_closure)
        self._now = now
        self.def_batch = max(1, min(def_batch, DEF_BATCH))
        self.counts: Counter[str] = Counter()
        self.failed_defs: dict[str, int] = {}  # failed this run: not cached, not asked again this run
        self._ahead: list[Row] = []
        self._ahead_at: dict[str, int] = {}
        self._prefetched: set[str] = set()
        self._batch_asked: set[str] = set()

    def now(self) -> str:
        return self._now or utcnow()

    def _get(self, part: str, path: str) -> tuple[int, Any]:
        code, d = self.c.get(path)
        self.counts[f"live:{part}"] += 1
        return code, d

    def _fresh(self, rec: Entry | None, part: str) -> TypeGuard[Entry]:
        return self.cache.fresh(rec, part, self.now())

    @staticmethod
    def _mark(snap: Snapshot, part: str, key: str, at: str, src: str, run: str | None = None) -> None:
        snap["fetched"].setdefault(part, {})[key] = {"at": at, "from": src, **({"run": run} if run else {})}

    # ------------------------------------------------------------------ the parts

    def ns(self, ns: str, snap: Snapshot) -> None:
        if not ns or ns in snap["ns"]:
            return
        rec = self.cache.get_key("ns", ns)
        if self._fresh(rec, "ns"):
            self.counts["hit:ns"] += 1
            snap["ns"][ns] = rec["v"]
            self._mark(snap, "ns", ns, rec["at"], "cache")
            return
        code, d = self._get("ns", api.siblings_path(lean.ns_query(ns)))
        at = self.now()
        snap["ns"][ns] = (
            {"total": d.get("total"), "rows": [trim(r) for r in or_list(d.get("theorems"))]}
            if code == 200
            else {"error": code}
        )
        self._mark(snap, "ns", ns, at, "live")
        if code == 200:
            self.cache.put_key("ns", ns, snap["ns"][ns], at)
            self.cache.statuses_from_rows(snap["ns"][ns]["rows"], at, "siblings query")

    def _theorem_part(
        self, tid: str, snap: Snapshot, part: TheoremPart, force: bool = False, run: str | None = None
    ) -> None:
        store = snap[part]
        if tid in store and not force:
            return
        rec = None if force else self.cache.get(tid, part)
        if self._fresh(rec, part):
            self.counts[f"hit:{part}"] += 1
            store[tid] = rec["v"]
            self._mark(snap, part, tid, rec["at"], "cache")
            return
        match part:
            case "subs":
                path = api.submissions_path(tid)
            case "decomp":
                path = api.decompositions_path(tid)
            case _:
                assert_never(part)
        code, d = self._get(part, path)
        at = self.now()
        if code != 200:
            store[tid] = {"error": code}
        else:
            match part:
                case "subs":
                    store[tid] = [{k: s.get(k) for k in SUB_KEYS} for s in or_list(d.get("submissions"))]
                case "decomp":
                    store[tid] = d
                case _:
                    assert_never(part)
        self._mark(snap, part, tid, at, "shortlist" if force else "live", run if force else None)
        if code == 200:
            self.cache.put(tid, part, store[tid], at)

    def subs(self, tid: str, snap: Snapshot, force: bool = False, run: str | None = None) -> None:
        self._theorem_part(tid, snap, "subs", force, run)

    def decomp(self, tid: str, snap: Snapshot, force: bool = False, run: str | None = None) -> None:
        self._theorem_part(tid, snap, "decomp", force, run)

    # ------------------------------------------------------------------ definitions

    def _one_def(self, sl: str) -> int | None:
        """Ask one definition by exact name (the slug, then its dotted form). Returns a failed HTTP status, or None."""
        bad: int | None = None
        for name in dict.fromkeys([sl, sl.replace("_", ".")]):
            code, d = self._get("defs", api.definition_path(name))
            if code != 200:
                bad = bad or code
                continue
            hits = [
                x
                for x in or_list(d.get("definitions"))
                if lean.slug(x["definition_name"]) == sl
                and x.get("mathlib_rev") == self.rev
                and not x.get("deprecated_at")
            ]
            if hits:
                self.defs[sl] = {k: hits[0].get(k) for k in DEF_FIELDS}
                return None
        if bad is not None:
            return bad
        self.defs[sl] = None
        return None

    def walk_defs(self, r: Row) -> set[str]:
        """Resolve the closure of `r` into `self.defs`, stopping once it is out. Returns the slugs whose lookup
        failed."""
        self._prefetch_for(r)
        todo = list(lean.imports(r.get("preamble") or ""))
        seen: set[str] = set()
        failed: set[str] = set()
        while todo and len(seen) <= self.fetch_cap:
            if lean.closure_out(r, self.defs, max_closure=self.max_closure):
                return failed
            m = todo.pop()
            if not m.startswith(lean.DEF_PREFIX):
                continue
            sl = m[len(lean.DEF_PREFIX) :]
            if sl in seen:  # a module reached twice (a diamond or a cycle) is expanded once
                continue
            seen.add(sl)
            if sl in self.failed_defs and sl not in self.defs:
                failed.add(sl)
                continue
            if sl not in self.defs:
                rec = self.cache.get_key("defs", sl)
                if self._fresh(rec, "defs"):
                    self.counts["hit:defs"] += 1
                    self.defs[sl] = rec["v"]
                else:
                    bad = self._one_def(sl)
                    if bad is not None:
                        self.failed_defs[sl] = bad
                        self.counts["error:defs"] += 1
                        failed.add(sl)
                        continue
                    self.cache.put_key("defs", sl, self.defs[sl], self.now())
            known = self.defs.get(sl)
            if known:
                todo += lean.imports(known.get("definition") or "")
        return failed

    def lookahead(self, rows: list[Row]) -> None:
        """The lookup order, so a candidate's definitions request also carries the next rows' unknown names."""
        self._ahead = list(rows)
        self._ahead_at = {r["theorem_id"]: k for k, r in enumerate(self._ahead)}

    def _prefetch_for(self, r: Row) -> None:
        if self.def_batch <= 1 or r["theorem_id"] in self._prefetched:
            return
        k = self._ahead_at.get(r["theorem_id"])
        window = (
            [r]
            if k is None
            else [x for x in self._ahead[k : k + DEF_LOOKAHEAD] if x["theorem_id"] not in self._prefetched]
        )
        self.prefetch_defs(window)

    def _known(self, sl: str, view: dict[str, Any]) -> Any:
        if sl in self.defs:
            return self.defs[sl]
        if sl not in view:
            rec = self.cache.get_key("defs", sl)
            view[sl] = rec["v"] if self._fresh(rec, "defs") else _UNKNOWN
        return view[sl]

    def prefetch_defs(self, rows: list[Row]) -> None:
        """Resolve the unknown definitions of `rows`' closures level by level, `def_batch` names a request. The first
        row is the candidate being looked up: every request carries at least one of its names (later rows only fill
        it), and a request is made only while the client's cap also leaves room for the candidate's own walk."""
        view: dict[str, Any] = {}
        own = rows[0]["theorem_id"] if rows else None
        now = self.now()
        rows = [x for x in rows if not self.cache.out_reason(x["theorem_id"], now)]
        self._prefetched |= {x["theorem_id"] for x in rows}
        unasked: set[str] = set()
        for _level in range(self.fetch_cap + 1):
            want: dict[str, None] = {}
            mine: set[str] = set()
            by_row: dict[str, list[str]] = {}
            for x in rows:
                todo = list(lean.imports(x.get("preamble") or ""))
                seen: set[str] = set()
                unknown: list[str] = []
                while todo and len(seen) <= self.fetch_cap:
                    m = todo.pop()
                    if not m.startswith(lean.DEF_PREFIX):
                        continue
                    sl = m[len(lean.DEF_PREFIX) :]
                    if sl in seen:
                        continue
                    seen.add(sl)
                    v = self._known(sl, view)
                    if v is _UNKNOWN:
                        unknown.append(sl)
                    elif v:
                        todo += lean.imports(v.get("definition") or "")
                near = seen | {m[len(lean.DEF_PREFIX) :] for m in todo if m.startswith(lean.DEF_PREFIX)}
                known = {sl: v for sl in near if (v := self._known(sl, view)) is not _UNKNOWN}
                if lean.closure_out(x, known, max_closure=self.max_closure):
                    continue
                ask = [
                    sl
                    for sl in unknown
                    if sl not in self.failed_defs and sl not in self._batch_asked and len(sl) <= DEF_Q_MAX
                ]
                by_row[x["theorem_id"]] = ask
                for sl in ask:
                    want[sl] = None
                    if x["theorem_id"] == own:
                        mine.add(sl)
            if not want:
                break
            slugs = [s for s in want if s in mine] + [s for s in want if s not in mine]
            for i in range(0, len(slugs), self.def_batch):
                chunk = slugs[i : i + self.def_batch]
                if not mine.intersection(chunk) or not self._room(mine - set(self.defs)):
                    left = set(slugs[i:])
                    unasked |= {t for t, ask in by_row.items() if left.intersection(ask)}
                    break
                self._defs_batch(chunk, view)
        self._prefetched -= unasked

    def _room(self, own: set[str]) -> bool:
        cap = getattr(self.c, "cap", None)
        return cap is None or cap - self.c.requests >= 1 + 2 * len(own) + LOOKUP_REST

    def _defs_batch(self, chunk: list[str], view: dict[str, Any]) -> None:
        self._batch_asked.update(chunk)
        code, d = self._get("defs", api.definitions_batch_path(chunk, limit=DEF_BATCH_LIMIT))
        if code != 200 or not is_obj(d):
            self.counts["error:defs-batch"] += 1
            return
        rows = or_list(d.get("definitions"))
        at = self.now()
        for sl in chunk:
            hits = [
                x
                for x in rows
                if x.get("definition_name") == sl and x.get("mathlib_rev") == self.rev and not x.get("deprecated_at")
            ]
            if not hits:
                continue
            self.defs[sl] = {k: hits[0].get(k) for k in DEF_FIELDS}
            view.pop(sl, None)
            self.cache.put_key("defs", sl, self.defs[sl], at)
            self._batch_asked.discard(sl)
            self.counts["batched:defs"] += 1

    # ------------------------------------------------------------------ one lookup

    def _out(self, tid: str, snap: Snapshot) -> bool:
        """Is the theorem known out (cache or snapshot)? Then copy what is known into the snapshot and count it."""
        rule = self.cache.rule
        why = self.cache.out_reason(tid, self.now())
        if not why:
            for part in ("subs", "decomp"):
                why = out_value(part, snap[part].get(tid), rule)
                if why:
                    break
        if not why:
            return False
        st = self.cache.get(tid, "status")
        if st and out_value("status", st["v"], rule):
            cur = snap["detail"].get(tid)
            keep = cur if is_obj(cur) and "error" not in cur else {}
            if not keep or not detail_out(keep):
                snap["detail"][tid] = {
                    **keep,
                    "status": st["v"],
                    "source": f"lookup cache ({st.get('src')}, {st['at']})",
                }
        for part in ("subs", "decomp"):
            rec = self.cache.get(tid, part)
            if tid not in snap[part] and rec and out_value(part, rec["v"], rule):
                snap[part][tid] = rec["v"]
                self._mark(snap, part, tid, rec["at"], "cache")
        self.counts["skip:" + why.split(" ")[0]] += 1
        return True

    def lookup(self, r: Row, snap: Snapshot) -> None:
        tid, ns = r["theorem_id"], lean.namespace(r["theorem_name"])
        if self._out(tid, snap):
            return
        failed = self.walk_defs(r)
        if lean.closure_out(r, self.defs, max_closure=self.max_closure):
            self.counts["skip:closure"] += 1
            return
        if failed:
            # the closure is unknown: nothing more is asked or recorded, and a later run asks again
            self.counts["skip:def-error"] += 1
            return
        for step in (lambda: self.ns(ns, snap), lambda: self.subs(tid, snap), lambda: self.decomp(tid, snap)):
            step()
            if self._out(tid, snap):
                return

    # ------------------------------------------------------------------ the parent check (live, never cached)

    def parent(self, row: Row, snap: Snapshot) -> None:
        """Detail (audits), missions, each mission's main theorem and graph, and a name-encoded parent."""
        tid = row["theorem_id"]
        if _missing(snap["detail"], tid):
            code, d = self._get("detail", api.theorem_path(tid))
            snap["detail"][tid] = (
                {k: d.get(k) for k in ("status", "deprecated_at", "visibility", "audits", "readback")}
                if code == 200
                else {"error": code}
            )
        if _missing(snap["missions"], tid):
            code, d = self._get("missions", api.missions_path(tid))
            snap["missions"][tid] = d if code == 200 else {"error": code}
        for m in or_list(snap["missions"][tid].get("missions")):
            mm: Any = snap["mission_main"].get(m["id"])  # an object when it is not missing
            if _missing(snap["mission_main"], m["id"]) or not mm.get("theorem_id"):
                code, d = self._get("missions", api.mission_search_path(m["name"]))
                if code != 200:
                    snap["mission_main"][m["id"]] = {"error": code}
                    continue
                hit: dict[str, Any] = (
                    next((x for x in or_list(d.get("missions")) if x.get("id") == m["id"]), None) or {}
                )
                # a mission row names its main theorem as `main_theorem`, or as the first of its `goals`
                main: dict[str, Any] = hit.get("main_theorem") or next(iter(or_list(hit.get("goals"))), None) or {}
                snap["mission_main"][m["id"]] = {
                    k: main.get(k) for k in ("theorem_id", "theorem_name", "status", "deprecated_at")
                }
            main_id = snap["mission_main"][m["id"]].get("theorem_id")
            if main_id and _missing(snap["graphs"], main_id):
                code, g = self._get("graph", api.graph_path(main_id))
                snap["graphs"][main_id] = (
                    {
                        "depth": g.get("depth"),
                        "warning": g.get("warning"),
                        "nodes": [{k: n.get(k) for k in NODE_KEYS} for n in or_list(g.get("nodes"))],
                        "edges": or_list(g.get("edges")),
                    }
                    if code == 200
                    else {"error": code}
                )
        pid = lean.split_parent_id(row["theorem_name"])
        if pid and _missing(snap["theorems"], pid):
            code, d = self._get("detail", api.theorem_path(pid))
            snap["theorems"][pid] = trim(d) if code == 200 else {"error": code}

    # ------------------------------------------------------------------ the shortlist refresh

    def refresh(self, rows: list[Row], snap: Snapshot) -> list[NotClean]:
        """Status, submissions and decompositions of every chosen row fetched live now, whatever the cache holds,
        under one refresh id per row. Returns the rows that are no longer clean."""
        bad: list[NotClean] = []
        rule = self.cache.rule
        for r in rows:
            tid = r["theorem_id"]
            run = f"{self.now()}.{next(_RUNS)}"
            code, d = self._get("detail", api.theorem_path(tid))
            at = self.now()
            snap["detail"][tid] = (
                {k: d.get(k) for k in ("status", "deprecated_at", "visibility", "audits", "readback")}
                if code == 200
                else {"error": code}
            )
            self._mark(snap, "detail", tid, at, "shortlist", run)
            if code == 200 and d.get("status"):
                self.cache.put(tid, "status", d["status"], at, "detail")
            self.subs(tid, snap, force=True, run=run)
            self.decomp(tid, snap, force=True, run=run)
            why = [
                w
                for w in (
                    detail_out(snap["detail"][tid]),
                    out_value("subs", snap["subs"][tid], rule),
                    out_value("decomp", snap["decomp"][tid], rule),
                )
                if w
            ]
            why += [f"{p} lookup failed" for p in ("detail", "subs", "decomp") if "error" in or_empty(snap[p].get(tid))]
            if why:
                bad.append({"theorem_id": tid, "theorem_name": r["theorem_name"], "why": why})
        return bad
