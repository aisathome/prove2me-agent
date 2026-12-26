# SPDX-License-Identifier: Apache-2.0
"""p2m-select: one trial's selection, step by step.

    p2m-select catalog --settings tN.json --run DIR     refresh the catalog: every open theorem, paged (the only
                                                        command that brings new theorems in)
    p2m-select scan    --settings tN.json --run DIR     the window scan into the pool (from the catalog when given;
                                                        nothing with selection.source "catalog")
    p2m-select run     --settings tN.json --out DIR     recheck, rank, look up, read, choose; a dry-run proposal
                                                        (headless and resumable: run it again to resume)
    p2m-select refresh --settings tN.json --run DIR     fetch the chosen leaves live again (the shortlist refresh)
    p2m-select write   --settings tN.json --run DIR     selection.json, proposal.md and the plans (a short trial, or
                                                        leaves the budget left unchecked: exit 3, unless --allow-short)
    p2m-select write   --settings tN.json --run DIR --dry-run
    p2m-select close   --settings tN.json --run DIR     fold the run's proposal into the state (none: refused)
    p2m-select migrate-state [--from DIR] [--lookup-cache FILE] --settings tN.json --state DIR
                                                        a state folder from the research files
    p2m-select failed-pool --tasks FILE --trials t21-t45[,bench-...] --run DIR
                                                        DIR/leaf-runs.json from a saved task list, offline
    p2m-select auto --rules RULES.json --catalog DIR --tasks FILE --out ROOT [...]
                                                        a whole trial from the catalog, in one step (auto_cli.py)
    p2m-select fetch-tasks OUT                          the gateway's public task list, saved (no key)
    p2m-select export-taken --state DIR OUT             the state's taken, frozen for `auto --taken-seed`
    p2m-select catalog-summary | catalog-seed | catalog-mark ... | progress ...
                                                        offline tools: the catalog's standard summary, its reading
                                                        store's marks, a leaf's earlier runs (trialtools/)

The state folder is --state or P2M_STATE_DIR; the catalog folder is --catalog or P2M_CATALOG_DIR; the prove2me key
is P2M_API_KEY; the readers are --reader-first and --reader-check, or P2M_READER_FIRST and P2M_READER_CHECK (default:
qwen first, claude-code check; see config.py).
`--out` and `--run` name the same run folder. See README.md.

Exit status: 0 done; 1 refused or failed (the message says why); 2 a usage error; EXIT_SHORT (3) `write` found a
trial short or leaves in hand the request budget left unchecked, and wrote nothing; EXIT_NOT_CLEAN (4) `refresh`
found a chosen leaf no longer clean (the refresh itself is saved).
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import gzip
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, cast

from . import api, auto_cli, catalog, choose, failed_pool, headless, migrate, proposal, readers, scan, screens
from .cache import Cache
from .config import READERS, RESEARCH_LOOKUP_CACHE, Config
from .lookups import empty_snapshot
from .settings import Settings
from .shapes import FalseRiskCheck, Readings, Row, Snapshot
from .state import AlreadyFolded, State, YieldRecord
from .store import read_json, utcnow, write_json, write_text

EXIT_SHORT = 3
EXIT_NOT_CLEAN = 4


def _client(cfg: Config, cap: int | None) -> api.Prove2meClient:
    if not cfg.api_key:
        raise SystemExit("P2M_API_KEY is not set")
    return api.Prove2meClient(cfg.api_base, cfg.api_key, cap=cap)


slim = headless.slim


def _reader(a: argparse.Namespace, cfg: Config) -> readers.ReaderBackend:
    first = a.reader_first or a.reader or cfg.readers["first"]
    check = a.reader_check or a.reader or cfg.readers["check"]
    if "recorded" in (first, check) and not a.readings:
        raise SystemExit("the recorded reader needs --readings FILE")
    try:
        return readers.for_roles(
            first,
            check,
            read_json(a.readings) if a.readings else None,
            qwen=cfg.qwen,
            claude=cfg.claude_code,
            local=a.local,
            log=_say,
        )
    except readers.ReaderUnavailable as e:
        raise SystemExit(f"reader: {e}") from None


def _say(m: str) -> None:
    print(m, file=sys.stderr, flush=True)


CATALOG_FRESH_H = 3  # scan and run read a catalog refreshed at most this many hours ago (not from the catalog only)


def _catalog(a: argparse.Namespace, s: Settings, what: str, fresh: bool = True) -> catalog.Catalog | None:
    """The catalog a scan or run reads, or None when none is given. Refused when its last refresh is of another
    environment, did not finish, or (`fresh`) is older than CATALOG_FRESH_H hours. A selection from the catalog
    (`selection.source` "catalog") takes it at any age: its status is only a hint, and every leaf is fetched live."""
    fresh = fresh and s.source != "catalog"
    if a.catalog is None:
        return None
    cat = catalog.Catalog.load(a.catalog)
    m = cat.meta
    if m is None:
        raise SystemExit(f"{what}: the catalog in {a.catalog} was never refreshed: run p2m-select catalog")
    if m["rev"] != s.rev:
        raise SystemExit(f"{what}: the catalog lists environment {m['rev']}, the settings {s.rev}")
    if not m["complete"]:
        raise SystemExit(f"{what}: the catalog's last refresh stopped early ({m.get('stopped')}): run it again")
    age = dt.datetime.fromisoformat(utcnow()[:19]) - dt.datetime.fromisoformat(m["asof"][:19])
    if fresh and age > dt.timedelta(hours=CATALOG_FRESH_H):
        raise SystemExit(f"{what}: the catalog was refreshed {m['asof']}, over {CATALOG_FRESH_H} h ago: run it again")
    return cat


def cmd_catalog(a: argparse.Namespace, s: Settings, cfg: Config, st: State) -> None:
    if a.catalog is None:
        raise SystemExit("catalog: give --catalog DIR or set P2M_CATALOG_DIR")
    a.catalog.mkdir(parents=True, exist_ok=True)
    cat = catalog.Catalog.load(a.catalog)
    if cat.meta is not None and cat.meta["rev"] != s.rev:
        raise SystemExit(f"catalog: {a.catalog} lists environment {cat.meta['rev']}, the settings {s.rev}")
    known = (cat.meta or {}).get("total") or 60_000
    c = _client(cfg, 2 * (known // (catalog.PAGE - catalog.OVERLAP)) + 50)
    m = cat.refresh(c, s.rev, utcnow(), s.own_accounts)
    cat.save()
    write_json(a.run / "catalog.json", m)
    print(
        f"catalog: {m['rows']} open listed (total {m['total']}), {m['new']} new, {m['closed']} closed since, "
        f"{m['open']} open in the catalog; {m['pages']} pages, {m['requests']} requests, complete {m['complete']}"
        + (f", stopped: {m['stopped']}" if "stopped" in m else "")
    )
    if not m["complete"]:
        raise SystemExit("catalog: the refresh did not finish; scan and run refuse the catalog until one does")


def cmd_scan(a: argparse.Namespace, s: Settings, cfg: Config, st: State) -> None:
    if s.source == "catalog":
        print("scan: nothing to do: selection.source is catalog, so the run reads no window scan")
        return
    floor = st.extra.get("scan_floor") or a.floor
    if not floor:
        raise SystemExit("scan: no floor (the state has none): give --floor YYYY-MM-DDTHH:MM:SS")
    cat = _catalog(a, s, "scan")
    now = utcnow()
    if cat is not None:
        young = dt.datetime.fromisoformat(now[:19]) - dt.timedelta(days=screens.MIN_AGE_DAYS)
        res = cat.scan(floor, now, young.isoformat())
        requests = 0
    else:
        c = _client(cfg, None)
        res = scan.scan_window(c, s.rev, floor, now)
        requests = c.requests
    passed, dropped = scan.screen_window(res, s.rev, st.taken, s.own_accounts)
    write_json(a.run / "scan.json.gz", {**res, "passed": passed, "dropped": dropped}, indent=None)
    print(f"scan: {len(res['rows'])} rows, {len(passed)} passed, complete {res['complete']}, {requests} requests")


def _scan(a: argparse.Namespace, s: Settings) -> Any:
    """The run's window scan, or None: a selection from the catalog reads none."""
    return None if s.source == "catalog" else read_json(a.run / "scan.json.gz")


def cmd_run(a: argparse.Namespace, s: Settings, cfg: Config, st: State) -> None:
    sc = _scan(a, s)
    if sc and sc["complete"]:
        st.add_rows(sc["passed"], window=s.trial)
    cache = Cache.load(cfg.cache_dir or a.state, s.rule)
    closed, held, extra, extra_readings = _from_catalog(a, s, st)
    if s.source == "catalog":
        # no lookups: the requests are the recheck's, capped by the settings' cap alone; nothing is read
        budget = max(0, s.sel["lookup_budget"] - headless.requests_spent(a.run))
        reader: readers.ReaderBackend = readers.NoReader()
    else:
        budget = max(0, s.budget(len(s.in_hand)) - headless.requests_spent(a.run))
        reader = _reader(a, cfg)
    c = _client(cfg, budget)
    try:
        headless.run(
            s,
            st,
            c,
            reader,
            cache,
            a.run,
            budget=budget,
            mh_parent=a.mh_parent,
            closed=closed,
            backlog=held,
            extra_rows=extra,
            extra_readings=extra_readings,
            false_checks=_saved_checks(a.run),
        )
    except readers.ReaderUnavailable as e:
        raise SystemExit(
            f"run: stopped, the reader is unavailable: {e}. Start the same command again to resume."
        ) from None
    except api.StopRun as e:
        raise SystemExit(f"run: stopped, prove2me is busy: {e}. Start the same command again to resume.") from None


def _from_catalog(
    a: argparse.Namespace, s: Settings, st: State
) -> tuple[frozenset[str], list[str], dict[str, Row], Readings]:
    """What a run takes from the catalog: the theorems it knows are closed or marks tried, the backlog (kept in the
    run folder, so a resumed run holds the same leaves), the rows of the backlog and of the leaves in hand that are
    not in the pool, and the readings the backlog was taken with (the catalog's before the state's). A run folder
    that holds a backlog keeps it even without the catalog, and a resumed run reads the catalog at any age (its
    backlog is already chosen; the closed theorems only grow), less what a trial took since or the catalog, when
    given, marks tried now. A selection from the catalog needs one."""
    saved: catalog.SavedBacklog | None = cast("catalog.SavedBacklog | None", read_json(a.run / "backlog.json"))
    if saved is not None and bool(saved.get("disproof_lane")) != s.disproof_lane:
        raise SystemExit(
            f"run: the backlog in {a.run} was taken {'for' if saved.get('disproof_lane') else 'without'} the disproof "
            f"lane, the settings say selection/disproof_lane {str(s.disproof_lane).lower()}: use a new run folder"
        )
    cat = _catalog(a, s, "run", fresh=saved is None)
    if saved is None:
        if cat is None:
            if s.source == "catalog":
                raise SystemExit("run: selection.source is catalog: give --catalog DIR or set P2M_CATALOG_DIR")
            return frozenset(), [], {}, {}
        pool = {r["theorem_id"]: r for r in st.pool}
        rows = {**cat.rows, **pool}
        out = set(st.taken) | set(s.in_hand) | set(s.mh_in_hand) | set(s.platform_broken)
        if s.disproof_lane:
            entries = catalog.disproof_backlog(
                cat, rows, out, s.backlog, max_closure=s.max_closure, defs=st.definitions, own_accounts=s.own_accounts
            )
        elif s.backlog:
            entries = catalog.backlog(
                cat,
                st.readings,
                rows,
                out,
                s.backlog,
                max_closure=s.max_closure,
                defs=st.definitions,
                own_accounts=s.own_accounts,
            )
        else:
            entries = []
        took: Readings = {}
        for e in entries:
            rd = catalog.reading_of(cat, st.readings, rows[e["theorem_id"]])
            if rd is not None:
                took[e["theorem_name"]] = rd
        saved = {
            "catalog_asof": cat.meta["asof"] if cat.meta else None,
            "entries": entries,
            # the backlog's rows, and those of the settings' leaves in hand (an earlier backlog leaf, retried), when
            # the pool does not have them
            "rows": {
                t: rows[t]
                for t in [*(e["theorem_id"] for e in entries), *s.in_hand, *s.mh_in_hand]
                if t not in pool and t in rows
            },
            "readings": took,
        }
        if s.disproof_lane:
            saved["disproof_lane"] = True
        write_json(a.run / "backlog.json", saved)
    # never ranked: what the catalog knows is closed, and what it marks tried (a trial took it)
    closed = cat.closed() | cat.tried if cat is not None else frozenset[str]()
    # a resumed run's saved backlog loses what a trial took since, or the catalog (when given) marks tried now
    gone = set(st.taken) | set(s.platform_broken) | (cat.tried if cat is not None else set[str]())
    held = [e["theorem_id"] for e in saved["entries"] if e["theorem_id"] not in gone]
    return closed, held, dict(saved["rows"]), dict(saved.get("readings", {}))


def _saved_checks(run: Path) -> dict[str, FalseRiskCheck]:
    """The checks of the run's disproof backlog (`backlog.json`), by theorem id: a check never travels by name, which
    two theorems may share."""
    saved = cast("catalog.SavedBacklog | None", read_json(run / "backlog.json"))
    entries = saved["entries"] if saved else []
    return {e["theorem_id"]: c for e in entries if (c := e.get("false_risk_check")) is not None}


def _chosen_rows(res: dict[str, Any]) -> list[Row]:
    return [x["row"] for x in res["assign"]["default"] + res["assign"]["reserves"] + res["moderate_hard"]]


def cmd_refresh(a: argparse.Namespace, s: Settings, cfg: Config, st: State) -> None:
    res = read_json(a.run / "result.json.gz")
    snap: Snapshot = read_json(a.run / "shortlist.json.gz") or empty_snapshot()
    cache = Cache.load(cfg.cache_dir or a.state, s.rule)
    rows = _chosen_rows(res)
    c = _client(cfg, 4 * len(rows) + 5)
    from .lookups import Lookups

    bad = Lookups(c, cache, dict(st.definitions), s.rev, max_closure=s.max_closure).refresh(rows, snap)
    cache.save()
    write_json(a.run / "shortlist.json.gz", snap, indent=None)
    for b in bad:
        print(f"refresh: {b['theorem_name']}: {'; '.join(b['why'])}")
    print(f"refresh: {len(rows)} leaves, {len(bad)} no longer clean")
    if bad:
        _say("refresh: a chosen leaf is no longer clean: no plan may be written from this choice")
        raise SystemExit(EXIT_NOT_CLEAN)


def _existing_ids(st: State) -> dict[str, str]:
    return dict(st.extra.get("leaf_ids", {}))


def cmd_write(a: argparse.Namespace, s: Settings, cfg: Config, st: State) -> None:
    res = read_json(a.run / "result.json.gz")
    if bool(res.get("disproof_lane")) != s.disproof_lane:
        raise SystemExit(
            f"write: the run chose {'with' if res.get('disproof_lane') else 'without'} the disproof lane, the settings "
            f"say selection/disproof_lane {str(s.disproof_lane).lower()}: write it with the settings it was run with"
        )
    late = _taken_since(a, s, st, [x["theorem_id"] for x in res["assign"]["default"] + res["moderate_hard"]])
    if late:
        raise SystemExit(
            f"write: {len(late)} chosen leaves were taken by a trial or marked tried in the catalog since the run "
            f"({', '.join(late[:5])}{', ...' if len(late) > 5 else ''}): choose again with `run` in a new run folder"
        )
    now = utcnow()
    over = choose.over_limit(
        res["assign"]["default"] + res["moderate_hard"] + res["assign"]["reserves"],
        s.per_source,
        disproof=s.disproof_lane,
    )
    if over:
        raise SystemExit(
            f"write: the run's choice has more leaves than selection/per_source {s.per_source} allows from: "
            f"{', '.join(over)}. The settings changed since the run: choose again with `run`, or restore them"
        )
    sel = proposal.selection_record(s, res | {"usable": res["usable"]}, _existing_ids(st), now, a.dry_run)
    short = _short(res, sel)
    if short and not a.dry_run and not a.allow_short:
        _say("write: no proposal: " + "; ".join(short) + ". Give --allow-short to write it anyway.")
        raise SystemExit(EXIT_SHORT)
    for why in short:
        _say(f"write: {why}" + (" (allowed)" if a.allow_short else " (a dry run: written)"))
    if not a.dry_run:
        snap: Snapshot = read_json(a.run / "shortlist.json.gz") or empty_snapshot()
        probs = proposal.shortlist_problems(
            [x["theorem_id"] for x in res["assign"]["default"] + res["moderate_hard"]], snap, now, s.rule
        )
        if probs:
            raise SystemExit("write: no plan:\n  " + "\n  ".join(probs))
    out = a.run / ("dry-run" if a.dry_run else "proposal")
    sel["result_sha256"] = _digest(a.run / "result.json.gz")  # which result this proposal was written from (`close`)
    write_json(out / "selection.json", sel)
    write_text(out / "proposal.md", proposal.markdown(sel))
    headless.write_plans(out / "plans", proposal.plans(s, sel))
    print(f"write: {out}")


def _taken_since(a: argparse.Namespace, s: Settings, st: State, chosen: list[str]) -> list[str]:
    """The chosen leaves, other than the settings' leaves in hand (a retry is taken by an earlier trial on purpose),
    that the state now records as taken or the catalog's readings (when a catalog is given) mark `tried`: a trial took
    them after the run chose them."""
    tried = catalog.load_readings(a.catalog)[1] if a.catalog is not None else frozenset[str]()
    held = set(s.in_hand) | set(s.mh_in_hand)
    return [t for t in chosen if t not in held and (t in st.taken or t in tried)]


def _short(res: dict[str, Any], sel: dict[str, Any]) -> list[str]:
    """Why a run's proposal is not the trial it was asked for: leaves short, or leaves in hand the request budget left
    without a complete recheck (they were dropped, not found wanting). Empty when neither."""
    out: list[str] = []
    if sel["shortfall"]:
        out.append(f"the trial is {sel['shortfall']} leaves short of {sel['rules']['leaves']}")
    unchecked: list[str] = res.get("unchecked", [])
    if unchecked:
        out.append(
            f"the request budget left {len(unchecked)} leaves in hand unchecked ({', '.join(unchecked[:5])}"
            + (", ..." if len(unchecked) > 5 else "")
            + ")"
        )
    return out


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _proposal(run: Path, trial: int, digest: str) -> dict[str, Any]:
    """The run's proposal (`write` without --dry-run) for `close`: refused when there is none, it is a dry run's, it
    is another trial's, or it was written from another result than the one being folded (a later `run` whose `write`
    refused left the earlier proposal in place; a proposal from before the digest was recorded has none). A fold
    without the right one would record the trial as folded with the wrong leaves taken, or none."""
    sel: dict[str, Any] | None = read_json(run / "proposal" / "selection.json")
    if not sel:
        raise SystemExit(
            f"close: no proposal in {run / 'proposal'} (run `write` without --dry-run first): nothing was written"
        )
    if sel.get("mode") != "proposal":
        raise SystemExit(f"close: the proposal in {run} is a dry run's ({sel.get('mode')!r}): nothing was written")
    if sel.get("trial") != trial:
        raise SystemExit(
            f"close: the proposal in {run} is trial {sel.get('trial')}'s, the settings are trial {trial}'s: "
            "nothing was written"
        )
    made_from = sel.get("result_sha256")
    if made_from is not None and made_from != digest:
        raise SystemExit(
            f"close: the proposal in {run} was written from another result than {run / 'result.json.gz'} (run "
            "`write` again for this result): nothing was written"
        )
    return sel


def _refuse_fold(e: AlreadyFolded, run: Path, digest: str | None) -> SystemExit:
    if digest is None:
        which = f"{run} has no result to compare"
    elif digest == e.record["result_sha256"]:
        which = f"{run} is the run that was folded"
    else:
        which = f"{run} is another run than the one that was folded"
    return SystemExit(f"close: {e}; {which}. A trial is folded once: nothing was written.")


def cmd_close(a: argparse.Namespace, s: Settings, cfg: Config, st: State) -> None:
    result = a.run / "result.json.gz"
    data = result.read_bytes() if result.exists() else None
    digest = hashlib.sha256(data).hexdigest() if data is not None else None
    earlier = st.fold_of(s.trial)
    if earlier is not None:
        raise _refuse_fold(AlreadyFolded(earlier, st.folder), a.run, digest)
    if data is None or digest is None:
        raise SystemExit(f"close: no result in {a.run}: nothing to fold")
    _proposal(a.run, s.trial, digest)
    # one close at a time on a state: the state is read again under the lock, so a close that ran meanwhile is seen
    a.state.mkdir(parents=True, exist_ok=True)
    with open(a.state / "close.lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        st = State.load(a.state)
        try:
            _fold(a, s, st, json.loads(gzip.decompress(data)), digest)
        except AlreadyFolded as e:
            raise _refuse_fold(e, a.run, digest) from None


def _fold(a: argparse.Namespace, s: Settings, st: State, res: dict[str, Any], digest: str) -> None:
    sel = _proposal(a.run, s.trial, digest)
    earlier = st.fold_of(s.trial)
    if earlier is not None:
        raise AlreadyFolded(earlier, st.folder)
    snap = read_json(a.run / "snapshot.json.gz")
    sc = _scan(a, s)
    if sc and sc["complete"]:
        st.add_rows(sc["passed"], window=s.trial)
        st.extra["scan_floor"] = sc["young"]
    looked: dict[str, str | None] = {x["theorem_id"]: x["theorem_name"] for x in res["items"]}
    looked.update({t: None for t in snap["subs"] if t not in looked})
    recs: list[YieldRecord] = [
        {"creator": x["created_by"], "usable": choose.yield_usable(x, s.platform_broken)} for x in res["items"]
    ]
    # the trial's leaves only: a reserve was not run, so it is not taken and a later trial may have it in hand
    chosen: list[dict[str, str]] = sel.get("leaves", []) + sel.get("moderate_hard", [])
    taken = [x["theorem_id"] for x in chosen]
    # a leaf from the catalog's backlog keeps its row and the reading it was taken with, so a later trial can retry it
    kept = cast("catalog.SavedBacklog | None", read_json(a.run / "backlog.json"))
    held: Readings = kept.get("readings", {}) if kept else {}
    names = {x.get("theorem_name") for x in chosen}
    if kept:
        st.add_rows([kept["rows"][t] for t in taken if t in kept["rows"]])
    st.close(
        looked,
        {**{n: rd for n, rd in held.items() if n in names}, **read_json(a.run / "readings.json", {})},
        recs,
        read_json(a.run / "definitions.json.gz", {}),
        taken,
        trial=s.trial,
        closed_at=utcnow(),
        result_sha256=digest,
    )
    st.extra.setdefault("leaf_ids", {}).update({x["leaf_id"]: x["theorem_id"] for x in chosen})
    st.save()
    print(f"close: trial {s.trial}: {len(looked)} lookups, {len(taken)} leaves taken into {st.folder}")


def cmd_migrate(a: argparse.Namespace, cfg: Config) -> None:
    root = a.source or cfg.research_dir
    if root is None:
        raise SystemExit("migrate-state: give the research folder with --source or P2M_RESEARCH_DIR")
    root = Path(root)
    cache_file = a.lookup_cache or (root / RESEARCH_LOOKUP_CACHE)
    if not cache_file.exists():
        if a.lookup_cache:
            raise SystemExit(f"migrate-state: no lookup cache at {cache_file}")
        print(f"migrate-state: no lookup cache at {cache_file}; the state starts without one", file=sys.stderr)
        cache_file = None
    rev = a.rev
    own = frozenset(a.own_account or ())
    if a.settings:
        s = Settings.load(a.settings)
        rev = rev or s.rev
        own = own or s.own_accounts
    if not rev:
        raise SystemExit("migrate-state: give --settings (its environment) or --rev")
    try:
        migrate.migrate(root, a.state, rev=rev, own_accounts=own, lookup_cache=cache_file, force=a.force)
    except migrate.MigrationError as e:
        raise SystemExit(f"migrate-state: {e}") from None
    print(f"migrate-state: the state is in {a.state}")


def cmd_failed_pool(a: argparse.Namespace) -> None:
    if a.tasks is None or a.trials is None or a.run is None:
        raise SystemExit("failed-pool: give --tasks, --trials and --run")
    if not a.tasks.exists():
        raise SystemExit(f"failed-pool: no task list at {a.tasks}")
    try:
        trials = failed_pool.trials_of(a.trials)
        tasks = failed_pool.tasks_of(read_json(a.tasks))
    except ValueError as e:
        raise SystemExit(f"failed-pool: {e}") from None
    runs = failed_pool.leaf_runs(tasks, trials)
    write_json(a.run / "leaf-runs.json", runs)
    proved = [x for x in runs if x["proved"]]
    by_rest = sum(1 for x in proved if x["proved_role"] == "rest")
    still_open = sum(1 for x in runs if not x["proved"] and x["open_tasks"])
    print(
        f"failed-pool: {len(runs)} leaf-runs, {len(proved)} proved ({by_rest} by an in-place rest task), "
        f"{still_open} unproved with open tasks; {a.run / 'leaf-runs.json'}"
    )


COMMANDS = {
    "catalog": cmd_catalog,
    "scan": cmd_scan,
    "run": cmd_run,
    "refresh": cmd_refresh,
    "write": cmd_write,
    "close": cmd_close,
}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] in auto_cli.COMMANDS:
        return auto_cli.main(args)  # their own options (auto_cli.py)
    from . import trialtools  # the offline tools, with their own options (trialtools/)

    if args and args[0] in trialtools.COMMANDS:
        return trialtools.main(args)
    ap = argparse.ArgumentParser(prog="p2m-select", description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("command", choices=(*COMMANDS, "migrate-state", "failed-pool"))
    ap.add_argument("--settings", type=Path)
    ap.add_argument("--run", "--out", dest="run", type=Path, help="the run folder")
    ap.add_argument("--state", type=Path, help="the state folder (default: P2M_STATE_DIR)")
    ap.add_argument("--catalog", type=Path, help="the catalog folder (default: P2M_CATALOG_DIR)")
    ap.add_argument("--reader", choices=READERS, help="one reader backend for both roles")
    ap.add_argument("--reader-first", choices=READERS, help="the first reader (default: P2M_READER_FIRST, else qwen)")
    ap.add_argument(
        "--reader-check", choices=READERS, help="the check reader (default: P2M_READER_CHECK, else claude-code)"
    )
    ap.add_argument(
        "--local",
        action="store_true",
        help="let the Claude Code reader run without a terminal or with a CI variable set",
    )
    ap.add_argument("--readings", type=Path, help="saved readings for --reader recorded")
    ap.add_argument(
        "--mh-parent",
        type=int,
        default=0,
        help="parent-check this many more moderate-hard candidates than a short trial needs",
    )
    ap.add_argument("--floor", help="the first scan's lower bound (later scans continue from the state)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument(
        "--allow-short",
        action="store_true",
        help="write: write the proposal of a short trial, or one whose budget left leaves in hand unchecked",
    )
    ap.add_argument("--from", dest="source", type=Path, help="migrate-state: the research folder")
    ap.add_argument("--lookup-cache", type=Path, help="migrate-state: the lookup cache file to take over")
    ap.add_argument("--rev", help="migrate-state: the Mathlib revision the pool must match")
    ap.add_argument("--own-account", action="append", help="migrate-state: our prove2me username (repeatable)")
    ap.add_argument("--force", action="store_true", help="migrate-state: replace an existing state")
    ap.add_argument("--tasks", type=Path, help="failed-pool: the saved task list (JSON, or .gz)")
    ap.add_argument("--trials", help="failed-pool: the trials to read, e.g. t21-t45,bench-t29-v21")
    a = ap.parse_args(argv)
    if a.command == "failed-pool":
        cmd_failed_pool(a)
        return 0
    cfg = Config.from_env()
    a.state = a.state or cfg.state_dir
    a.catalog = a.catalog or cfg.catalog_dir
    if a.state is None:
        raise SystemExit("no state folder: give --state or set P2M_STATE_DIR")
    if a.command == "migrate-state":
        cmd_migrate(a, cfg)
        return 0
    if a.settings is None or a.run is None:
        raise SystemExit(f"{a.command}: give --settings and --run (or --out)")
    s = Settings.load(a.settings)
    st = State.load(a.state)
    a.run.mkdir(parents=True, exist_ok=True)
    COMMANDS[a.command](a, s, cfg, st)
    return 0


if __name__ == "__main__":
    sys.exit(main())
