# SPDX-License-Identifier: Apache-2.0
"""`p2m-replenish run`: post the next trial when the queue needs one (run.py has the steps).

Exit 0 for post (a short trial, its new half filled with retries, included), wait, hold and resume; 2 for unapproved
(0 in a dry or trigger-only run); 3 for short (the selection made no trial at all); 1 for error.
The one decision line goes to stdout (and $GITHUB_STEP_SUMMARY); replenish.json to --out.

Environment: P2M_GATEWAY, P2M_QUEUE_PROJECT, P2M_QUEUE_KEY (the gateway, gw.py: the key file, needed to write);
P2M_S3_BUCKET, P2M_S3_REGION (the store, for the bundle and `--catalog-from-store`); P2M_API_KEY (prove2me, the
selection's live recheck); GITHUB_RUN_ID (the run's id, else a random one) and GITHUB_STEP_SUMMARY. `--trigger-only`
reads only the gateway's public endpoints and needs none of the keys, no store and no catalog.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from prove2me_agent.replenish import gw
from prove2me_agent.replenish import run as R

if TYPE_CHECKING:  # the poster, the store and the selection need the harness: imported when a run posts or selects
    from prove2me_agent.runtime.post import command as PC
    from prove2me_agent.runtime.store import DirStore, S3Store


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="p2m-replenish", description=(__doc__ or "").split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run", help="one run: hold, policy, resume, trigger, select, post, report")
    p.add_argument("--policy", type=Path, required=True, help="the standing policy (p2m-replenish-policy/1)")
    src = p.add_mutually_exclusive_group()
    src.add_argument(
        "--catalog", type=Path, help="the theorem catalog (p2m-select auto --catalog; not for --trigger-only)"
    )
    src.add_argument(
        "--catalog-from-store",
        action="store_true",
        help="the catalog's current snapshot in the store (p2m-select catalog-publish), fetched when a run selects; "
        "the register, selections and taken seed it holds are used when not given",
    )
    p.add_argument("--out", type=Path, required=True, help="the run's folder: replenish.json, the task list, the root")
    p.add_argument("--cache", type=Path, help="p2m-select auto --cache (the lookup cache and definitions)")
    p.add_argument("--hold", default=os.environ.get("P2M_REPLENISH_HOLD"), help="hold: a reason [until=<ISO time>]")
    p.add_argument(
        "--release",
        metavar="ID",
        default=os.environ.get("P2M_REPLENISH_RELEASE") or None,
        help="p2m-runtime post --release: the release that runs every task posted (default: none)",
    )
    p.add_argument("--dry-run", action="store_true", help="everything but the gateway's and the store's writes")
    p.add_argument("--trigger-only", action="store_true", help="stop after the trigger (public reads only, no key)")
    p.add_argument("--registry", type=Path, help="p2m-select auto --registry (leaves.jsonl)")
    p.add_argument("--selections", type=Path, help="p2m-select auto --selections (the earlier selections' folder)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--state", type=Path, help="p2m-select auto --state (the old selection state, read only)")
    g.add_argument("--taken-seed", type=Path, help="p2m-select auto --taken-seed (its frozen taken set)")
    p.add_argument(
        "--recheck-from", type=Path, nargs="+", default=[], help="replay recorded rechecks (with --dry-run only)"
    )
    p.add_argument("--run-id", help="the run's id (default: GITHUB_RUN_ID, else a random one)")
    p.add_argument("--next-check-s", type=int, default=3600, help="the heartbeat's next check, in seconds")
    return ap


def _store() -> S3Store | DirStore:
    from prove2me_agent.runtime import store

    return store.open_store(os.environ)


def _post(o: PC.Options) -> int:
    from prove2me_agent.runtime import gateway, results
    from prove2me_agent.runtime.post import command as PC

    api = gw.Client.from_env()
    key = api.key_file or Path(os.devnull)
    services = PC.Services(
        queue=lambda: gateway.Queue(api.base, key, api.project),
        store=_store,
        campaigns=lambda: results.Results(api.base, key, api.project),
    )
    return PC.run(o, services)


def _select(argv: list[str]) -> int:
    from prove2me_agent.selection import cli as select_cli

    return select_cli.main(argv)


def main(argv: Sequence[str] | None = None) -> int:
    ap = _parser()
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    if a.catalog is None and not a.catalog_from_store and not a.trigger_only:
        ap.error("--catalog or --catalog-from-store is required unless --trigger-only")
    if a.recheck_from and not a.dry_run:
        ap.error("--recheck-from replays recorded rechecks: only with --dry-run (a run that posts rechecks live)")

    args = R.Args(
        policy=a.policy,
        catalog=a.catalog,
        out=a.out,
        cache=a.cache,
        hold=a.hold,
        release=a.release,
        dry_run=a.dry_run,
        trigger_only=a.trigger_only,
        registry=a.registry,
        selections=a.selections,
        state=a.state,
        taken_seed=a.taken_seed,
        recheck_from=tuple(a.recheck_from),
        run_id=a.run_id,
        next_check_s=a.next_check_s,
        catalog_from_store=a.catalog_from_store,
    )
    deps = R.Deps(api=gw.Client.from_env(), store=_store, select=_select, post=_post)
    return R.run(args, deps)
