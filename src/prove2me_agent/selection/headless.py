# SPDX-License-Identifier: Apache-2.0
"""A whole selection run with no one at the keyboard: recheck, rank, look up, read, check, choose, and write the
proposal with a dry-run plan. Nothing is posted anywhere: the only requests are prove2me reads and the reader's.

Everything the run learns is saved in its folder as it goes (after every lookup chunk and every reading batch), so a
run that crashed or was stopped (a busy reader past its wait cap, a spent budget) is resumed by starting it again on
the same folder: it reuses the lookup cache, the snapshots, the definitions and every finished reading, and counts the
requests the earlier attempts spent against the same budget.

The folder:

    progress.json         attempts, requests spent, seconds and reader calls per stage, status
    ranking.json.gz       the lookup order (a resumed run keeps it)
    snapshot.json.gz      what the lookups saw (and recheck.json.gz: the leaves in hand)
    definitions.json.gz   the definitions resolved so far
    readings.json         this run's readings (first readings and checks)
    backlog.json          the read theorems taken from the catalog as leaves in hand, with their readings (kept on
                          a resume)
    unreadable.json       candidates whose reader output could not be read, and why (not asked again on a resume;
                          remove the file to have them asked again)
    result.json.gz        the candidates and the choice
    dry-run/              selection.json, proposal.md and plans/ (marked as a dry run)
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from . import api, proposal, readers
from .cache import Cache
from .pipeline import Result, Run
from .settings import Settings
from .shapes import Candidate, FalseRiskCheck, ReadingRecord, Row, Snapshot
from .state import State
from .store import read_json, utcnow, write_json, write_text

PROGRESS = "progress.json"
STAGES = ("recheck", "rank", "lookups", "first readings", "check readings", "parent checks", "choose and write")


def slim(x: Candidate) -> Candidate:
    """A candidate record for the run folder: the row's text left out unless the candidate was chosen."""
    r = x["row"]
    keep = ("theorem_id", "theorem_name", "theorem_title", "created_by_username", "created_at", "preamble")
    return {**x, "row": {k: r.get(k) for k in keep}}


def prior(out: Path) -> dict[str, Any]:
    """What earlier attempts on this folder recorded ({} for a new folder)."""
    return read_json(out / PROGRESS, {})


def requests_spent(out: Path) -> int:
    return int(prior(out).get("requests", 0))


def _add(a: Mapping[str, float], b: Mapping[str, float]) -> dict[str, float]:
    c: dict[str, float] = dict(a)
    for k, v in b.items():
        c[k] = c.get(k, 0) + v
    return {k: round(v, 1) if isinstance(v, float) else v for k, v in c.items()}


def result_record(res: Result) -> dict[str, Any]:
    chosen = {x["theorem_id"] for x in res["assign"]["default"] + res["assign"]["reserves"] + res["moderate_hard"]}
    whole: Mapping[str, object] = res
    out: dict[str, Any] = {k: whole[k] for k in ("stopped", "ranking", "ranked", "lookups", "requests")}
    out["items"] = [x if x["theorem_id"] in chosen else slim(x) for x in res["items"]]
    out["recheck"] = [x if x["theorem_id"] in chosen else slim(x) for x in res["recheck"]]
    out["assign"] = res["assign"]
    out["moderate_hard"] = res["moderate_hard"]
    out["usable"] = [x["theorem_id"] for x in res["usable"]]
    out["unreadable"] = res.get("unreadable", {})
    out["unchecked"] = res.get("unchecked", [])
    if res.get("disproof_lane"):
        out["disproof_lane"] = True  # which rule chose it: `write` refuses settings of the other
    return out


def write_plans(folder: Path, plans: Mapping[str, Any]) -> None:
    """A proposal's plan files, and no other: a plan an earlier write left there (the moderate-hard plan of a trial
    that now takes no such leaf) is removed, so it cannot be posted with leaves the proposal no longer holds."""
    for old in folder.glob("*.json") if folder.is_dir() else ():
        if old.name not in plans:
            old.unlink()
    for name, plan in plans.items():
        write_json(folder / name, plan)


def run(
    s: Settings,
    st: State,
    client: api.Client,
    reader: readers.ReaderBackend,
    cache: Cache,
    out: Path,
    *,
    budget: int,
    mh_parent: int = 0,
    now: str | None = None,
    log: Callable[[str], None] = print,
    closed: frozenset[str] = frozenset(),
    backlog: list[str] | None = None,
    extra_rows: Mapping[str, Row] | None = None,
    extra_readings: Mapping[str, ReadingRecord] | None = None,
    false_checks: Mapping[str, FalseRiskCheck] | None = None,
) -> dict[str, Any]:
    """One attempt at the run in `out` (a new one, or the resumption of an earlier one). Returns the dry-run
    selection record. `budget` is what this attempt may spend (the earlier attempts' requests already taken off)."""
    out.mkdir(parents=True, exist_ok=True)
    before = prior(out)
    spent0 = int(before.get("requests", 0))
    t0 = time.monotonic()
    started = utcnow()
    unread: dict[str, dict[str, str]] = read_json(out / "unreadable.json", {}) or {}
    r = Run(
        s,
        st,
        client,
        reader,
        cache,
        now=now,
        budget=budget,
        log=log,
        readings=read_json(out / "readings.json", {}) or {},
        snap=read_json(out / "snapshot.json.gz") or _empty(),
        recheck_snap=read_json(out / "recheck.json.gz") or _empty(),
        unreadable={k: dict(unread.get(k, {})) for k in ("first", "check")},
        closed=closed,
        backlog=list(backlog or []),
        extra_rows=dict(extra_rows or {}),
        extra_readings=dict(extra_readings or {}),
        false_checks=dict(false_checks or {}),
    )
    r.defs.update(read_json(out / "definitions.json.gz", {}) or {})
    resumed = {"readings": len(r.readings), "snapshot": len(r.snap.get("subs", {}))}

    def progress(status: str, error: str | None = None) -> dict[str, Any]:
        attempt: dict[str, Any] = {
            "started": started,
            "seconds": round(time.monotonic() - t0, 1),
            "requests": client.requests,
            "status": status,
            "resumed_with": resumed,
            **({"error": error} if error else {}),
        }
        reader_stats: Callable[[], dict[str, Any]] | None = getattr(reader, "stats", None)
        return {
            "trial": s.trial,
            "status": status,
            "requests": spent0 + client.requests,
            "wall_s": round(float(before.get("wall_s", 0.0)) + attempt["seconds"], 1),
            "seconds": _add(before.get("seconds", {}), {k: round(v, 1) for k, v in r.stats["seconds"].items()}),
            "reader": {
                "backend": reader.name,
                "calls": _add(before.get("reader", {}).get("calls", {}), dict(r.stats["reader_calls"])),
                "batches": _add(before.get("reader", {}).get("batches", {}), dict(r.stats["reader_batches"])),
                **({"last_attempt": reader_stats()} if callable(reader_stats) else {}),
            },
            "attempts": [*before.get("attempts", []), attempt],
        }

    def save(status: str = "running", error: str | None = None) -> None:
        cache.save()
        write_json(out / "snapshot.json.gz", r.snap, indent=None)
        write_json(out / "recheck.json.gz", r.recheck_snap, indent=None)
        write_json(out / "readings.json", r.readings)
        write_json(out / "unreadable.json", r.unreadable)
        write_json(out / "definitions.json.gz", {k: v for k, v in r.defs.items() if v}, indent=None)
        write_json(out / PROGRESS, progress(status, error))

    r.checkpoint = save
    try:
        r.recheck()
        saved = read_json(out / "ranking.json.gz")
        if saved:  # a resumed run keeps its lookup order (what it learned since would reorder it)
            r.ranked = [r.rows[t] for t in saved["ranked"] if t in r.rows and t not in r.closed]
            r.rank_info = saved["info"]
        else:
            r.rank()
            write_json(out / "ranking.json.gz", {"ranked": [x["theorem_id"] for x in r.ranked], "info": r.rank_info})
        why = r.lookups()
        r.mh_fill()
        if mh_parent:
            r.mh_parent(mh_parent)
        with r.timed("choose and write"):
            res = r.result(why)
            write_json(out / "result.json.gz", result_record(res), indent=None)
    except BaseException as e:
        save("stopped", f"{type(e).__name__}: {e}")
        raise
    save("chosen")
    rec = progress("done")
    sel = proposal.selection_record(s, res, dict(st.extra.get("leaf_ids", {})), utcnow(), dry_run=True)
    sel["run"] = {
        "wall_s": rec["wall_s"],
        "seconds": {k: rec["seconds"].get(k, 0.0) for k in STAGES if k in rec["seconds"]},
        "reader": rec["reader"],
        "requests": rec["requests"],
        "attempts": len(rec["attempts"]),
        "unreadable": {k: len(v) for k, v in r.unreadable.items()},
    }
    d = out / "dry-run"
    write_json(d / "selection.json", sel)
    write_text(d / "proposal.md", proposal.markdown(sel))
    write_plans(d / "plans", proposal.plans(s, sel))
    write_json(out / PROGRESS, rec)
    log(
        f"run: stopped on {res['stopped']}; {len(res['items'])} looked up, {len(res['usable'])} usable; leaves "
        f"{sel['filled']} of {s.size}, short {sel['shortfall']}; {rec['requests']} requests; "
        f"reader calls {rec['reader']['calls']}; {rec['wall_s']} s; proposal in {d}"
    )
    return sel


def _empty() -> Snapshot:
    from .lookups import empty_snapshot

    return empty_snapshot()
