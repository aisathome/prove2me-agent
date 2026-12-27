# SPDX-License-Identifier: Apache-2.0
"""The gateway's public task list: fetched (no key) and read for what a selection needs from it.

`fetch` pages `GET <gateway>/v1/tasks?project=prove2me&limit=500` by its `next` cursor (`&after=<cursor>`) until the
gateway gives none, and returns `{"fetched": <UTC time>, "tasks": [...]}`, each task once (by id). A list that would
need more than MAX_PAGES pages is refused: a cut list would show a running leaf as finished.

What the selection reads from a task (`failed_pool` has the task-id grammar):

- the leaf and the trial, from the `leaf` and `trial` labels, else from the id (`<trial>-<leaf>...`);
- whether it is open (queued, leased, or any state but done, failed and cancelled);
- the trial numbers in use (`t<N>`), so the next trial's number is above them.
"""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from typing import Any, TypedDict

from .failed_pool import ENDED, TASK_ID

Json = dict[str, Any]
GATEWAY = "https://api.aisathome.org"  # the public gateway (`--gateway` or P2M_GATEWAY for another)
PROJECT = "prove2me"
LIMIT = 500
MAX_PAGES = 200
USER_AGENT = "prove2me-selection/0.1 (task list, read-only)"
TRIAL = re.compile(r"^t(\d+)$")
NUMBERED = re.compile(r"^(?:t(\d+)|bench-t(\d+)-[a-z0-9]+)$")  # a trial, or a paired run's bench (filed as trial N)


class TaskList(TypedDict):
    fetched: str
    tasks: list[Json]


def _get_json(url: str) -> Json:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        body: object = json.loads(r.read())
    if not isinstance(body, dict):
        raise ValueError(f"{url}: not a JSON object")
    return body  # pyright: ignore[reportUnknownVariableType] - a JSON object, walked below


def fetch(now: str, gateway: str = GATEWAY, project: str = PROJECT, get: Callable[[str], Json] = _get_json) -> TaskList:
    """Every task of `project` on the gateway's public list (see the module text)."""
    base = f"{gateway.rstrip('/')}/v1/tasks?project={project}&limit={LIMIT}"
    tasks: dict[str, Json] = {}
    cursor: str | None = None
    for _ in range(MAX_PAGES):
        page = get(base + (f"&after={urllib.parse.quote(cursor, safe='')}" if cursor else ""))
        raw: object = page.get("tasks")
        if not isinstance(raw, list):
            raise ValueError("the task list page holds no list of tasks")
        for t in raw:  # pyright: ignore[reportUnknownVariableType] - JSON
            if isinstance(t, dict) and isinstance(t.get("id"), str):  # pyright: ignore[reportUnknownMemberType]
                tasks[str(t["id"])] = t  # pyright: ignore[reportUnknownArgumentType]
        nxt = page.get("next")
        if not nxt or not raw:
            return {"fetched": now, "tasks": list(tasks.values())}
        cursor = str(nxt)
    raise ValueError(f"the task list needs more than {MAX_PAGES} pages of {LIMIT}: refused (a cut list misleads)")


def trial_and_leaf(t: Mapping[str, Any]) -> tuple[str, str] | None:
    """A task's (trial, leaf id): the labels', else the id's; None for a task of no leaf."""
    labels: Mapping[str, Any] = t.get("labels") or {}
    trial, leaf = labels.get("trial"), labels.get("leaf")
    if isinstance(trial, str) and isinstance(leaf, str) and trial and leaf:
        return trial, leaf
    m = TASK_ID.match(str(t.get("id") or ""))
    return (m["trial"], m["leaf"]) if m else None


def is_open(t: Mapping[str, Any]) -> bool:
    return t.get("state") not in ENDED


def leaves(tasks: Iterable[Mapping[str, Any]]) -> dict[str, set[str]]:
    """{leaf id: the trials that have a task of it}."""
    out: dict[str, set[str]] = {}
    for t in tasks:
        tl = trial_and_leaf(t)
        if tl is not None:
            out.setdefault(tl[1], set()).add(tl[0])
    return out


def open_leaves(tasks: Iterable[Mapping[str, Any]]) -> dict[str, set[str]]:
    """{leaf id: the trials with an open task of it}: a leaf of a running trial (its failures are not final)."""
    out: dict[str, set[str]] = {}
    for t in tasks:
        tl = trial_and_leaf(t)
        if tl is not None and is_open(t):
            out.setdefault(tl[1], set()).add(tl[0])
    return out


def running_leaves(tasks: Iterable[Mapping[str, Any]]) -> dict[str, set[str]]:
    """{leaf id: its running trials}: every leaf of a trial with an open task (a submission task not counted: it waits
    on prove2me's verdict), its own tasks open or not (a running trial's failures are not final)."""
    ts = list(tasks)
    work = [t for t in ts if "-submit" not in str(t.get("id") or "")]  # a submission waits on prove2me, not a runner
    running = {t for ls in open_leaves(work).values() for t in ls}
    out: dict[str, set[str]] = {}
    for leaf, trials in leaves(ts).items():
        if trials & running:
            out[leaf] = trials & running
    return out


def trial_numbers(tasks: Iterable[Mapping[str, Any]]) -> set[int]:
    out: set[int] = set()
    for t in tasks:
        tl = trial_and_leaf(t)
        m = NUMBERED.match(tl[0]) if tl else None
        if m:
            out.add(int(m[1] or m[2]))
    return out


def selections(tasks: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """{leaf id: the selection its earliest-created task names}: where a leaf's files are (its bundle's selection)."""
    out: dict[str, tuple[str, str]] = {}
    for t in tasks:
        tl = trial_and_leaf(t)
        labels: Mapping[str, Any] = t.get("labels") or {}
        sel: object = labels.get("selection")
        if tl is None or not isinstance(sel, str) or not sel:
            continue
        at = str(t.get("created_at") or "")
        if tl[1] not in out or at < out[tl[1]][0]:
            out[tl[1]] = (at, sel)
    return {k: v[1] for k, v in out.items()}
