# SPDX-License-Identifier: Apache-2.0
"""Leaves another open trial holds: the poster refuses a plan with one (`command`), before anything is written.

A trial is open while it has an open task (queued or leased) of a leaf; a submit task (`p2m-submit`) is no leaf's, as
in the replenisher's trigger. Every leaf of an open trial is held by it, its own tasks open or not (a running trial's
failures are not final), by the tasks' `trial` and `leaf` labels (a retried outline is the same leaf): the leaves the
selection passes over (`tasklist.running_leaves`). A trial with no open task holds nothing: its failed leaves are what
the retry half picks. The plan's own trial is never another; nor is the calibration leaf, which every trial carries (the
leaf of the plan's calibration block, whatever its id).

The tasks are the gateway's public task list (`tasklist.fetch`, no key: a dry run reads it too), the list the
selection and the replenisher read. It is a cached snapshot (about 15 s), and the read and the first create are two
steps: two posts within those seconds can both pass (a known gap; closing it needs the gateway to refuse the second).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping
from typing import Any, cast

from prove2me_agent.replenish.trigger import is_submit
from prove2me_agent.selection import tasklist

Json = dict[str, Any]
CALIBRATION = "calibration"  # the group (and lane) of a plan's calibration block (`plan.block_settings`)


def held(
    tasks: Iterable[Mapping[str, Any]], trial: str, leaves: Iterable[str], exempt: Iterable[str] = ()
) -> dict[str, list[str]]:
    """{leaf of `leaves`: the open trials other than `trial` that hold it}, the `exempt` leaves left out."""
    running = tasklist.running_leaves(t for t in tasks if not is_submit(t))
    skip = set(exempt)
    out: dict[str, list[str]] = {}
    for leaf in dict.fromkeys(leaves):
        others = sorted(running.get(leaf, set()) - {trial})
        if others and leaf not in skip:
            out[leaf] = others
    return out


def plan_leaves(tasks: Iterable[Mapping[str, Any]]) -> tuple[list[str], set[str]]:
    """The leaves of the poster's tasks, in order, and the calibration leaves among them (a calibration block's)."""
    leaves: list[str] = []
    cal: set[str] = set()
    for t in tasks:
        sp = cast(Mapping[str, Any], t.get("spec") or {})
        labels = cast(Mapping[str, Any], t.get("labels") or {})
        leaf = str(sp.get("leaf_id") or labels.get("leaf") or "")
        if not leaf:
            continue
        leaves.append(leaf)
        if sp.get("group") == CALIBRATION or sp.get("lane") == CALIBRATION:
            cal.add(leaf)
    return list(dict.fromkeys(leaves)), cal


def text(h: Mapping[str, list[str]]) -> str:
    """`leaf (tA, tB), ...`."""
    return ", ".join(f"{leaf} ({', '.join(ts)})" for leaf, ts in h.items())


def public_tasks(env: Mapping[str, str]) -> list[Json]:
    """The gateway's public task list (P2M_GATEWAY, P2M_QUEUE_PROJECT, else the public gateway's prove2me)."""
    gateway = env.get("P2M_GATEWAY", "").strip() or tasklist.GATEWAY
    project = env.get("P2M_QUEUE_PROJECT", "").strip() or tasklist.PROJECT
    now = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return tasklist.fetch(now, gateway, project)["tasks"]
