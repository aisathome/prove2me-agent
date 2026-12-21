# SPDX-License-Identifier: Apache-2.0
"""The operator's commands of `p2m-runtime`: the project's tasks and campaigns on the gateway, the prove2me key, and
the evidence in the store. They run on the operator's machine, not on a runner.

p2m-runtime tasks list [filters] [--public] [--json]   the tasks: state, order, tries, lane, scaffold, outcome
p2m-runtime tasks summary --trial T [--out DIR]        the trial's results table (tasks/summary.py)
p2m-runtime tasks cancel ID... [--reason R] [--yes]    cancel open tasks (without --yes: what it would do)
p2m-runtime tasks resubmit ID... [--yes]               a failed submit task's proof once more, as <id>-r<n>
p2m-runtime tasks resubmit --failed-since DAY [--yes]  ... every failed submit task since DAY (after a key expiry)
p2m-runtime tasks order ID N                           an open task's order (lower first)
p2m-runtime campaign finish tN [--at TIME]             the trial's campaign finished (the gateway's override)
p2m-runtime campaign priority tN [VALUE]               its claim priority: show, or N|trial|bench|probe|default|clear
p2m-runtime key check [--key-file F | --ssm [NAME]]    does prove2me take the key (ok, refused or error; never the key)
p2m-runtime evidence fetch [ID...] [--trial T] [--to DIR]   tasks' evidence from the store to DIR/<date>/<task>/
p2m-runtime status [--every S] [--print]               the project's runner status for the gateway's operations page

Filters (list, summary): --trial T (task ids T-...), --campaign C, --state, --kind, --role, --lane, --scaffold, --leaf
(each repeatable or comma-separated). Configuration: P2M_GATEWAY, P2M_QUEUE_PROJECT and the key file P2M_QUEUE_KEY
(`--public` needs no key); the store's P2M_S3_BUCKET and P2M_S3_REGION (or P2M_S3_DIR); for `key check` the key file
or P2M_SUBMIT_KEY_SSM and P2M_S3_REGION, and P2M_API_BASE (default: prove2me's public API).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from prove2me_agent.runtime import config

if TYPE_CHECKING:
    from prove2me_agent.runtime.ops import tasks as TK
    from prove2me_agent.runtime.post.campaign import Gateway
    from prove2me_agent.runtime.results import Results
    from prove2me_agent.runtime.store import Store

Json = dict[str, Any]
FILTERS = ("state", "kind", "role", "lane", "scaffold", "leaf")


def _out(msg: str) -> None:
    print(msg, flush=True)


def _err(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


@dataclass(frozen=True, kw_only=True)
class Services:
    """Where the commands go, each made only when a command needs it."""

    queue: Callable[[], TK.Writer]
    public: Callable[[], Results]
    campaigns: Callable[[], Gateway]
    store: Callable[[], Store]
    project: Callable[[], str]

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Services:
        from prove2me_agent.runtime import gateway, results
        from prove2me_agent.runtime import store as S
        from prove2me_agent.runtime.ops import tasks as TK

        def queue() -> TK.Writer:
            a = TK.address(env)
            assert a.key_file is not None
            return gateway.Queue(a.gateway, a.key_file, a.project)

        def public() -> Results:
            a = TK.address(env, keyed=False)
            return results.Results(a.gateway, a.key_file or Path(), a.project)  # the public list sends no key

        def campaigns() -> Gateway:
            a = TK.address(env)
            assert a.key_file is not None
            return results.Results(a.gateway, a.key_file, a.project)

        return cls(
            queue=queue,
            public=public,
            campaigns=campaigns,
            store=lambda: S.open_store(env),
            project=lambda: TK.address(env, keyed=False).project,
        )


# the services the commands use; a test replaces it
services: Callable[[Mapping[str, str]], Services] = Services.from_env


def _split(values: list[str] | None) -> tuple[str, ...]:
    return tuple(x.strip() for v in values or [] for x in v.split(",") if x.strip())


def _filter(a: argparse.Namespace) -> TK.Filter:
    from prove2me_agent.runtime.ops import tasks as TK

    return TK.Filter(
        trial=a.trial,
        campaign=a.campaign,
        states=_split(a.state),
        kinds=_split(a.kind),
        roles=_split(a.role),
        lanes=_split(a.lane),
        scaffolds=_split(a.scaffold),
        leaves=_split(a.leaf),
    )


def _records(a: argparse.Namespace, svc: Services, full: bool) -> list[Json]:
    from prove2me_agent.runtime.ops import tasks as TK

    flt = _filter(a)
    if a.public:
        return [t for t in TK.public_tasks(svc.public(), svc.project()) if flt.match(t)]
    return TK.keyed_tasks(svc.queue(), flt, full=full)


def cmd_tasks(a: argparse.Namespace) -> int:
    from prove2me_agent.runtime.ops import tasks as TK

    svc = services(os.environ)
    try:
        match a.action:
            case "list":
                ts = _records(a, svc, full=False)
                if a.json:
                    _out(json.dumps(ts, ensure_ascii=False, indent=1))
                    return 0
                for t in ts:
                    _out(TK.line(t))
                _out(f"{len(ts)} task(s): " + ", ".join(f"{k} {v}" for k, v in TK.state_counts(ts).items()))
                return 0
            case "summary":
                if not a.trial:
                    _err("tasks summary: --trial T")
                    return 2
                return _summary(a, svc)
            case "cancel":
                return TK.cancel(svc.queue(), a.ids, a.reason or "", a.yes, _out, _err)
            case "resubmit":
                q = svc.queue()
                ids = list(a.ids)
                if a.failed_since:
                    ids += [x for x in TK.failed_submits(q, a.failed_since) if x not in ids]
                    _out(f"failed submit tasks since {a.failed_since}: {len(ids)}")
                if not ids:
                    _err("resubmit: name the tasks, or --failed-since DAY")
                    return 2 if not a.failed_since else 0
                st = svc.store()  # the attempts' evidence: did one of them post?
                return TK.resubmit(q, q, ids, lambda tid: TK.posted_maybe(st, tid), a.yes, _out, _err)
            case "order":
                return _order(a, svc)
            case other:
                raise SystemExit(f"tasks: list, summary, cancel, resubmit or order; not {other!r}")
    except config.ConfigError as e:
        _err(f"tasks {a.action}: {e}")
        return 2
    except TK.OpsError as e:
        _err(f"tasks {a.action}: {e}")
        return 1


def _order(a: argparse.Namespace, svc: Services) -> int:
    from prove2me_agent.runtime.gateway import error_text
    from prove2me_agent.runtime.ops import campaigns as CM
    from prove2me_agent.runtime.ops import tasks as TK

    r = TK.set_order(svc.queue(), a.task, a.order, a.by, a.reason)
    if r.status != 200 and CM.no_priority_api(r.status, r.body):
        _out(f"warning: order {a.task}: the gateway has no task order yet (HTTP {r.status}); nothing changed")
        return 0
    if r.status != 200:
        _err(f"order {a.task}: HTTP {r.status} {error_text(r.body)}")
        return 1
    _out(json.dumps(r.body, ensure_ascii=False, indent=1))
    return 0


def cap_reference(trial_file: Path | None) -> tuple[float, str]:
    """The reference cap of the trial's settings file (`report`), else the summary's default."""
    from prove2me_agent.runtime.ops import summary as SM

    if trial_file is None:
        return SM.CAP_REFERENCE
    rep: Any = json.loads(trial_file.read_text(encoding="utf-8")).get("report") or {}
    if not isinstance(rep, dict) or "cap_reference_gpu_h" not in rep:
        return SM.CAP_REFERENCE
    r: Json = rep  # pyright: ignore[reportUnknownVariableType] - JSON
    return float(r["cap_reference_gpu_h"]), str(r.get("cap_reference_of") or "the trial's settings")


def _summary(a: argparse.Namespace, svc: Services) -> int:
    from prove2me_agent.runtime import results as R
    from prove2me_agent.runtime.ops import summary as SM

    tasks = _records(a, svc, full=True)
    project = svc.project()
    results = None if a.public else (lambda: R.fetch_results(svc.public()))
    now = dt.datetime.now(dt.UTC)
    made_at = now.isoformat(timespec="seconds")
    res, md = SM.summarize(a.trial, project, tasks, results, cap_reference(a.trial_file), made_at)
    if a.out is not None:
        a.out.mkdir(parents=True, exist_ok=True)
        (a.out / f"summary-queue-{a.trial}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n")
        (a.out / f"summary-queue-{a.trial}.md").write_text("\n".join(md) + "\n")
    if a.json:
        _out(json.dumps(res, ensure_ascii=False, indent=1))
        return 0
    _out("\n".join(md))
    where = f"; {a.out / f'summary-queue-{a.trial}.md'}" if a.out is not None else ""
    _out(
        f"\nproved {res['proved']} of {res['scored']} scored ({res['finished']} finished, {len(res['leaves'])} "
        f"tasks){where}"
    )
    return 0


def cmd_campaign(a: argparse.Namespace) -> int:
    from prove2me_agent.runtime.ops import campaigns as CM

    try:
        gw = services(os.environ).campaigns()
    except config.ConfigError as e:
        _err(f"campaign {a.action}: {e}")
        return 2
    match a.action:
        case "finish":
            return CM.finish(gw, a.campaign, a.at, _out, _err)
        case "priority":
            return CM.priority(gw, a.campaign, a.value, a.by, a.reason, _out, _err)
        case other:
            raise SystemExit(f"campaign: finish or priority; not {other!r}")


def cmd_key(a: argparse.Namespace) -> int:
    from prove2me_agent.runtime.ops import key as KY

    return KY.run(os.environ, a.key_file, a.ssm, _out, _err)


def cmd_evidence(a: argparse.Namespace) -> int:
    from prove2me_agent.runtime.ops import evidence as EV

    if not (a.ids or a.trial or a.ledger):
        _err("evidence fetch: name tasks, --trial T or --ledger PREFIX")
        return 2
    if a.ledger and a.ledger_to is None:
        _err("evidence fetch: --ledger needs --ledger-to DIR")
        return 2
    try:
        st = services(os.environ).store()
    except config.ConfigError as e:
        _err(f"evidence fetch: {e}")
        return 2
    if a.ledger:
        try:
            EV.fetch_ledger(st, a.ledger, a.ledger_to, _out)
        except ValueError as e:
            _err(str(e))
            return 2
    ids = list(a.ids) + ([x for x in EV.tasks_of_trial(st, a.trial) if x not in a.ids] if a.trial else [])
    if a.trial and not ids:
        _out(f"no evidence of {a.trial} in the store")
    return EV.fetch(st, ids, a.to, _out, _err) if ids else 0


def cmd_status(a: argparse.Namespace) -> int:
    import datetime as dt

    from prove2me_agent.runtime.ops import status as SS
    from prove2me_agent.runtime.ops import tasks as TK

    try:
        svc = services(os.environ)
        q = svc.queue()
        if a.print:
            return SS.show(q, dt.datetime.now(dt.UTC), _out)
        return SS.run(q, svc.campaigns(), a.every, _out, _err)
    except config.ConfigError as e:
        _err(f"status: {e}")
        return 2
    except TK.OpsError as e:
        _err(f"status: {e}")
        return 1


def _by() -> str:
    return os.environ.get("USER") or "p2m"


def _filters(p: argparse.ArgumentParser) -> None:
    p.add_argument("--trial", help="the trial's tasks (ids <trial>-...)")
    p.add_argument("--campaign", help="the tasks labelled with this campaign or trial")
    for f in FILTERS:
        p.add_argument(f"--{f}", action="append", help=f"only this {f} (repeatable, or comma-separated)")
    p.add_argument("--public", action="store_true", help="read the gateway's public task list (no key, no scores)")
    p.add_argument("--json", action="store_true", help="the records as JSON")


def register(sub: Any) -> None:
    """Add the operator's commands to p2m-runtime's subparsers."""
    p = sub.add_parser("tasks", help="the project's tasks on the gateway: list, summary, cancel, resubmit, order")
    acts = p.add_subparsers(dest="action", required=True)
    q = acts.add_parser("list", help="the tasks: state, order, tries, lane, scaffold, outcome")
    _filters(q)
    q = acts.add_parser("summary", help="a trial's results table from its tasks")
    _filters(q)
    q.add_argument("--trial-file", type=Path, help="the trial's settings file (its report's reference cap)")
    q.add_argument("--out", type=Path, help="also write summary-queue-<trial>.json and .md to this folder")
    q = acts.add_parser("cancel", help="cancel open tasks (without --yes: what it would do)")
    q.add_argument("ids", nargs="+")
    q.add_argument("--reason", help="the cancel's reason (kept with the task)")
    q.add_argument("--yes", action="store_true", help="cancel them")
    q = acts.add_parser("resubmit", help="a failed submit task's proof once more (without --yes: what it would do)")
    q.add_argument("ids", nargs="*")
    q.add_argument("--failed-since", metavar="DAY", help="also every failed submit task created on or after DAY")
    q.add_argument("--yes", action="store_true", help="create the tasks")
    q = acts.add_parser("order", help="an open task's order in the gateway (lower first, after the campaign priority)")
    q.add_argument("task")
    q.add_argument("order", type=int)
    q.add_argument("--by", default=_by(), help="who changes it (default: $USER)")
    q.add_argument("--reason")
    p.set_defaults(fn=cmd_tasks)

    p = sub.add_parser("campaign", help="a trial's campaign on the gateway: finish, priority")
    acts = p.add_subparsers(dest="action", required=True)
    q = acts.add_parser("finish", help="the campaign finished (the gateway finishes it by itself; this overrides)")
    q.add_argument("campaign")
    q.add_argument("--at", help="ended_at, RFC 3339 (default: now)")
    q = acts.add_parser("priority", help="its claim priority: show, or N | trial | bench | probe | default | clear")
    q.add_argument("campaign")
    q.add_argument("value", nargs="?")
    q.add_argument("--by", default=_by(), help="who changes it (default: $USER)")
    q.add_argument("--reason")
    p.set_defaults(fn=cmd_campaign)

    p = sub.add_parser("key", help="the prove2me API key")
    acts = p.add_subparsers(dest="action", required=True)
    q = acts.add_parser("check", help="does prove2me take the key: ok, refused or error (never the key)")
    g = q.add_mutually_exclusive_group()
    g.add_argument("--key-file", type=Path, help="the key file (default: P2M_API_KEY_FILE)")
    g.add_argument(
        "--ssm", nargs="?", const="", help="the SSM parameter the submit task reads (default: P2M_SUBMIT_KEY_SSM)"
    )
    p.set_defaults(fn=cmd_key)

    p = sub.add_parser("evidence", help="tasks' evidence from the store")
    acts = p.add_subparsers(dest="action", required=True)
    q = acts.add_parser("fetch", help="to DIR/<date>/<task>/, changed files only")
    q.add_argument("ids", nargs="*")
    q.add_argument("--trial", help="every task of the trial with evidence in the store")
    q.add_argument("--to", type=Path, default=Path("raw"), help="the folder (default: ./raw)")
    q.add_argument("--ledger", action="append", default=[], help="a hole-ledger prefix (holes/...) to copy")
    q.add_argument("--ledger-to", type=Path, help="with --ledger: the folder the objects go to (<dir>/<key>)")
    p.set_defaults(fn=cmd_evidence)

    p = sub.add_parser("status", help="post the project's runner status (every task's attempt) to the gateway")
    p.add_argument("--every", type=int, metavar="S", help="post every S seconds until stopped (default: once)")
    p.add_argument("--print", action="store_true", help="print the status it would post; post nothing")
    p.set_defaults(fn=cmd_status)
