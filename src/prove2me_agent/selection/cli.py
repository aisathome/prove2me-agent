# SPDX-License-Identifier: Apache-2.0
"""p2m-select: one trial's selection, step by step.

    p2m-select scan    --settings tN.json --run DIR     the window scan into the pool
    p2m-select run     --settings tN.json --out DIR     recheck, rank, look up, read, choose; a dry-run proposal
                                                        (headless and resumable: run it again to resume)
    p2m-select refresh --settings tN.json --run DIR     fetch the chosen leaves live again (the shortlist refresh)
    p2m-select write   --settings tN.json --run DIR     selection.json, proposal.md and the plans
    p2m-select write   --settings tN.json --run DIR --dry-run
    p2m-select close   --settings tN.json --run DIR     fold the run into the state
    p2m-select migrate-state [--from DIR] [--lookup-cache FILE] --settings tN.json --state DIR
                                                        a state folder from the research files
    p2m-select failed-pool --tasks FILE --trials t21-t45[,bench-...] --run DIR
                                                        DIR/leaf-runs.json from a saved task list, offline

The state folder is --state or P2M_STATE_DIR; the prove2me key is P2M_API_KEY; the readers are --reader-first and
--reader-check, or P2M_READER_FIRST and P2M_READER_CHECK (default: qwen first, claude-code check; see config.py).
`--out` and `--run` name the same run folder. See README.md.
"""

from __future__ import annotations

import argparse
import fcntl
import gzip
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from . import api, choose, failed_pool, headless, migrate, proposal, readers, scan
from .cache import Cache
from .config import READERS, RESEARCH_LOOKUP_CACHE, Config
from .lookups import empty_snapshot
from .settings import Settings
from .shapes import Row, Snapshot
from .state import AlreadyFolded, State, YieldRecord
from .store import read_json, utcnow, write_json, write_text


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


def cmd_scan(a: argparse.Namespace, s: Settings, cfg: Config, st: State) -> None:
    floor = st.extra.get("scan_floor") or a.floor
    if not floor:
        raise SystemExit("scan: no floor (the state has none): give --floor YYYY-MM-DDTHH:MM:SS")
    c = _client(cfg, None)
    res = scan.scan_window(c, s.rev, floor, utcnow())
    passed, dropped = scan.screen_window(res, s.rev, st.taken, s.own_accounts)
    write_json(a.run / "scan.json.gz", {**res, "passed": passed, "dropped": dropped}, indent=None)
    print(f"scan: {len(res['rows'])} rows, {len(passed)} passed, complete {res['complete']}, {c.requests} requests")


def cmd_run(a: argparse.Namespace, s: Settings, cfg: Config, st: State) -> None:
    sc = read_json(a.run / "scan.json.gz")
    if sc and sc["complete"]:
        st.add_rows(sc["passed"], window=s.trial)
    cache = Cache.load(cfg.cache_dir or a.state, s.rule)
    budget = max(0, s.budget(len(s.in_hand)) - headless.requests_spent(a.run))
    reader = _reader(a, cfg)
    c = _client(cfg, budget)
    try:
        headless.run(s, st, c, reader, cache, a.run, budget=budget, mh_parent=a.mh_parent)
    except readers.ReaderUnavailable as e:
        raise SystemExit(
            f"run: stopped, the reader is unavailable: {e}. Start the same command again to resume."
        ) from None
    except api.StopRun as e:
        raise SystemExit(f"run: stopped, prove2me is busy: {e}. Start the same command again to resume.") from None


def _chosen_rows(res: dict[str, Any]) -> list[Row]:
    return [x["row"] for x in res["assign"]["default"] + res["assign"]["reserves"] + res["moderate_hard"]]


def cmd_refresh(a: argparse.Namespace, s: Settings, cfg: Config, st: State) -> None:
    res = read_json(a.run / "result.json.gz")
    snap: Snapshot = read_json(a.run / "shortlist.json.gz") or empty_snapshot()
    cache = Cache.load(cfg.cache_dir or a.state, s.rule)
    rows = _chosen_rows(res)
    c = _client(cfg, 4 * len(rows) + 5)
    from .lookups import Lookups

    bad = Lookups(c, cache, dict(st.definitions), s.rev).refresh(rows, snap)
    cache.save()
    write_json(a.run / "shortlist.json.gz", snap, indent=None)
    for b in bad:
        print(f"refresh: {b['theorem_name']}: {'; '.join(b['why'])}")
    print(f"refresh: {len(rows)} leaves, {len(bad)} no longer clean")


def _existing_ids(st: State) -> dict[str, str]:
    return dict(st.extra.get("leaf_ids", {}))


def cmd_write(a: argparse.Namespace, s: Settings, cfg: Config, st: State) -> None:
    res = read_json(a.run / "result.json.gz")
    now = utcnow()
    over = choose.over_limit(res["assign"]["default"] + res["moderate_hard"] + res["assign"]["reserves"], s.per_source)
    if over:
        raise SystemExit(
            f"write: the run's choice has more leaves than selection/per_source {s.per_source} allows from: "
            f"{', '.join(over)}. The settings changed since the run: choose again with `run`, or restore them"
        )
    if not a.dry_run:
        snap: Snapshot = read_json(a.run / "shortlist.json.gz") or empty_snapshot()
        probs = proposal.shortlist_problems(
            [x["theorem_id"] for x in res["assign"]["default"] + res["moderate_hard"]], snap, now, s.rule
        )
        if probs:
            raise SystemExit("write: no plan:\n  " + "\n  ".join(probs))
    out = a.run / ("dry-run" if a.dry_run else "proposal")
    sel = proposal.selection_record(s, res | {"usable": res["usable"]}, _existing_ids(st), now, a.dry_run)
    write_json(out / "selection.json", sel)
    write_text(out / "proposal.md", proposal.markdown(sel))
    headless.write_plans(out / "plans", proposal.plans(s, sel))
    print(f"write: {out}")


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
    sel: dict[str, Any] = read_json(a.run / "proposal" / "selection.json") or {}
    if sel and sel.get("trial") != s.trial:
        raise SystemExit(
            f"close: the proposal in {a.run} is trial {sel.get('trial')}'s, the settings are trial {s.trial}'s: "
            "nothing was written"
        )
    earlier = st.fold_of(s.trial)
    if earlier is not None:
        raise AlreadyFolded(earlier, st.folder)
    snap = read_json(a.run / "snapshot.json.gz")
    sc = read_json(a.run / "scan.json.gz")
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
    st.close(
        looked,
        read_json(a.run / "readings.json", {}),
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


COMMANDS = {"scan": cmd_scan, "run": cmd_run, "refresh": cmd_refresh, "write": cmd_write, "close": cmd_close}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="p2m-select", description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("command", choices=(*COMMANDS, "migrate-state", "failed-pool"))
    ap.add_argument("--settings", type=Path)
    ap.add_argument("--run", "--out", dest="run", type=Path, help="the run folder")
    ap.add_argument("--state", type=Path, help="the state folder (default: P2M_STATE_DIR)")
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
