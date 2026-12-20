# SPDX-License-Identifier: Apache-2.0
"""The leaf-runs behind a trial's previously-failed half: every (trial, leaf) the queue ran, how far it got, and
whether it proved the leaf, from the gateway's task list (`p2m-runtime tasks list --public --json`, offline here).

A leaf's tasks are named from `<trial>-<leaf id>` (see `runtime/holes/state.py`):

    outline   <trial>-<leaf>[-s<g>]             the outline (gen g, 1 when there is no `-s<g>`), or a one-session run
    hole      <outline>-h<k>[-a<n>]             step k as a lemma of its own
    rest      <outline>-rest[-a<n>]             the steps left in place (an assembly repair too)
    asm       <outline>-asm[-a<n>]              the assembly
    submit    ...submit...                      the proof sent to prove2me (not a run of ours; left out)

A run proved its leaf when any leaf-level task ended `proved`: the outline, an in-place `rest` task or the assembly. A
`rest` task's `proved` is a proof of the whole leaf (the runtime records it as the leaf's result, with no assembly
after it); its `rest_done` is not. A hole task's `proved` is one step only.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, assert_never, cast

Json = dict[str, Any]
Role = Literal["outline", "hole", "rest", "asm", "other"]

TASK_ID = re.compile(
    r"^(?P<trial>.+?)-(?P<leaf>p2m-[0-9a-f]{6}(?:[0-9a-f]{2})?)(?![0-9a-f])(?:-s(?P<gen>\d+))?(?P<rest>.*)$"
)
HOLE = re.compile(r"^-h(?P<k>\d+)(?:-a\d+)?$")
ENDED = ("done", "failed", "cancelled")
TRIAL_RANGE = re.compile(r"^t(?P<lo>\d+)-t(?P<hi>\d+)$")


def trials_of(spec: str) -> frozenset[str]:
    """`t21-t45,bench-t29-v21` -> t21..t45 and bench-t29-v21. Only `t<a>-t<b>` is a range."""
    out: set[str] = set()
    for part in (p.strip() for p in spec.split(",")):
        if not part:
            continue
        m = TRIAL_RANGE.match(part)
        if m:
            lo, hi = int(m["lo"]), int(m["hi"])
            if lo > hi:
                raise ValueError(f"trial range {part}: the first trial is after the last")
            out |= {f"t{n}" for n in range(lo, hi + 1)}
        else:
            out.add(part)
    if not out:
        raise ValueError("no trials given")
    return frozenset(out)


def role_of(rest: str) -> Role:
    if rest == "":
        return "outline"
    if HOLE.match(rest):
        return "hole"
    if rest.startswith("-rest"):
        return "rest"
    if rest.startswith("-asm"):
        return "asm"
    return "other"


def outcome_of(t: Mapping[str, Any]) -> str | None:
    r: Mapping[str, Any] = t.get("result") or {}
    score: Mapping[str, Any] = r.get("score") or {}
    o = t.get("outcome") or r.get("outcome") or score.get("outcome")
    return None if o is None else str(o)


def minutes_of(t: Mapping[str, Any]) -> float:
    r: Mapping[str, Any] = t.get("result") or {}
    return float(t.get("model_min") or r.get("model_min") or 0)


@dataclass
class _Gen:
    outline: str | None = None
    holes: int = 0
    tried: set[int] = field(default_factory=set[int])
    proved: set[int] = field(default_factory=set[int])
    disproved: set[int] = field(default_factory=set[int])
    rest: list[str | None] = field(default_factory=list[str | None])
    asm: str | None = None

    def add(self, role: Role, rest: str, o: str | None, labels: Mapping[str, Any]) -> None:
        hs = labels.get("hole_states")
        if hs:
            self.holes = max(self.holes, len(str(hs).split()))
        match role:
            case "outline":
                self.outline = o
            case "hole":
                m = HOLE.match(rest)
                assert m is not None  # role_of matched it
                k = int(m["k"])
                self.tried.add(k)
                if o == "proved":
                    self.proved.add(k)
                elif o == "disproved":
                    self.disproved.add(k)
            case "rest":
                self.rest.append(o)
            case "asm":
                self.asm = "proved" if self.asm == "proved" else o
            case "other":
                pass
            case _:
                assert_never(role)

    def record(self) -> Json:
        return {
            "outline": self.outline,
            "holes": self.holes,
            "tried": sorted(self.tried),
            "proved": sorted(self.proved),
            "disproved": sorted(self.disproved),
            "rest": self.rest,
            "asm": self.asm,
        }


def proves_leaf(role: Role, outcome: str | None) -> bool:
    """Whether a task of this role ending with this outcome proved the whole leaf."""
    match role:
        case "outline" | "rest" | "asm":
            return outcome == "proved"
        case "hole" | "other":
            return False
        case _:
            assert_never(role)


def _best(gl: Mapping[int, Json]) -> str | None:
    if not gl:
        return None
    b = max(gl.values(), key=lambda g: (len(g["proved"]), -g["holes"]))
    return (
        f"{len(b['proved'])}/{b['holes']} holes proved"
        + (f", {len(b['disproved'])} disproved" if b["disproved"] else "")
        + (f", rest {'/'.join(map(str, b['rest']))}" if b["rest"] else "")
    )


def leaf_runs(tasks: Iterable[Mapping[str, Any]], trials: frozenset[str]) -> list[Json]:
    """One record per (trial, leaf) of `trials`, sorted by trial then leaf. `proved_by` names the first task (by id)
    that proved the leaf and `proved_role` its role (outline, rest or asm); both None when none did."""
    tasks = list(tasks)
    elsewhere_ids = {str(t.get("id")) for t in tasks if outcome_of(t) == "closed_elsewhere"}
    runs: dict[tuple[str, str], list[tuple[Mapping[str, Any], int, str]]] = defaultdict(list)
    for t in tasks:
        m = TASK_ID.match(str(t.get("id") or ""))
        if not m or m["trial"] not in trials or "submit" in m["rest"]:
            continue
        runs[(m["trial"], m["leaf"])].append((t, int(m["gen"] or 1), m["rest"]))
    out: list[Json] = []
    for (trial, leaf), items in sorted(runs.items()):
        lb: Json = {}
        gens: dict[int, _Gen] = defaultdict(_Gen)
        open_, gpu, elsewhere = 0, 0.0, False
        by: list[tuple[str, Role]] = []
        for t, g, rest in items:
            labels: Mapping[str, Any] = t.get("labels") or {}
            lb.update({k: v for k, v in labels.items() if v})
            o, role = outcome_of(t), role_of(rest)
            if t.get("state") not in ENDED:
                open_ += 1
            # a task cancelled because another task (in any trial) found the leaf closed points to that task
            elsewhere |= o == "closed_elsewhere" or str(t.get("closed_by") or "") in elsewhere_ids
            gpu += minutes_of(t)
            gens[g].add(role, rest, o, labels)
            if proves_leaf(role, o):
                by.append((str(t["id"]), role))
        gl = {g: G.record() for g, G in sorted(gens.items())}
        out.append(
            {
                "trial": trial,
                "leaf": leaf,
                "alias": lb.get("alias"),
                "selection": lb.get("selection"),
                "scaffold": lb.get("scaffold"),
                "lane": lb.get("lane"),
                "group": lb.get("group"),
                "rubric_class": lb.get("rubric_class"),
                "proved": bool(by),
                "proved_by": min(by)[0] if by else None,
                "proved_role": min(by)[1] if by else None,
                "open_tasks": open_,
                "closed_elsewhere": elsewhere,
                "gpu_h": round(gpu / 60, 2),
                "gens": gl,
                "best": _best(gl),
            }
        )
    return out


def tasks_of(body: object) -> list[Json]:
    """The tasks of a task-list file: a list (`tasks list --json`) or an object with `tasks`. A saved gateway page
    with a `next` cursor is refused: the tasks past it are missing, and a proof among them would read as a failure."""
    if isinstance(body, dict) and cast(Mapping[str, object], body).get("next"):
        raise ValueError("the task list is one page of several (it has a next cursor); save every page")
    raw = cast(Mapping[str, object], body).get("tasks") if isinstance(body, dict) else body
    if not isinstance(raw, list):
        raise ValueError("the task list holds no list of tasks")
    return [cast(Json, x) for x in cast(list[object], raw) if isinstance(x, dict)]
