# SPDX-License-Identifier: Apache-2.0
"""A task that may run on either of several model roles: the role is chosen once, at the task's first start, and kept.

The runner's setting P2M_MODEL_EITHER lists the interchangeable roles (e.g. `agent,agent-muse`); unset, it is off and
a task runs as before (its spec's `model`, else P2M_MODEL; `config.task_model`). With it set, a model task whose spec
names no model gets the role with the most free slots at the gateway (`/v1/stats` `model_slots`, free = slots - busy;
a tie or unreadable stats: the first role listed). The choice is written before any model call and before any child
task exists, in two places:

- `model-pick.json` in the task's evidence folder (raw/), which every checkpoint and evidence sync carries, and which
  also holds a line per round (the role its calls named) and per start (the model the gateway served, from the
  engine's answer);
- the store's write-once `ckpt/<trial>/<task>/model-pick.json` (`put_new`), so that a task given back before its
  first checkpoint and claimed by another runner reads the same role; of two writers the first stands.

A resumed task reads the role back (the local file, else the store's object) and never chooses again. The role goes
into the run's spec as its `model`, with `model_chosen: true`; each child task's spec is its parent's
(`holes.tasks.child_spec`), so every later task of the leaf names the same role, in its spec and in its public label
`model` (the slot gate counts it against that role's slots).

Which node served a call is not in the gateway's answer: its usage log has node and model per request, with the
task id each request named (`X-Aisathome-Task`), so a round's calls join by the task id and the round's times.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol, cast

from aisathome_harness import slotgate as SG

from prove2me_agent.runtime import config
from prove2me_agent.runtime.holes.tasks import LABEL_BAD

VAR = "P2M_MODEL_EITHER"
FILE = "model-pick.json"
ROLE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")  # a role name, as the gateway's `model_slots` keys

Json = dict[str, Any]
Log = Callable[[str], None]


class PickStore(Protocol):
    def get_or_none(self, key: str) -> bytes | None: ...

    def put_new(self, key: str, data: bytes) -> bool: ...


def roles(env: Mapping[str, str]) -> tuple[str, ...]:
    """The interchangeable roles P2M_MODEL_EITHER lists, in order; () when unset (off). ConfigError on a value that
    is not a role name, or a list of fewer than two."""
    raw = config.tuning(env, VAR)
    if not raw:
        return ()
    out = tuple(dict.fromkeys(r.strip() for r in raw.split(",") if r.strip()))
    bad = [r for r in out if not ROLE_RE.fullmatch(r) or LABEL_BAD.search(r)]  # the role becomes a public label
    if bad:
        raise config.ConfigError(f"{VAR}: not a role name: {', '.join(repr(b[:40]) for b in bad)}")
    if len(out) < 2:
        raise config.ConfigError(f"{VAR}: lists {len(out)} role(s); either-model needs two or more")
    return out


def free_slots(stats: object, listed: tuple[str, ...] = ()) -> dict[str, int] | None:
    """Free model slots per role from the gateway's /v1/stats (`model_slots`: role -> {"slots", "busy"}); None from a
    gateway without them. The harness's count (`slotgate.free_roles`, the slot gate's own) when the installed harness
    has it and `listed` names the roles; else read here, as a harness from before it has no such count."""
    ranks = getattr(SG, "free_roles", None)
    if listed and callable(ranks) and isinstance(stats, dict) and isinstance(stats.get("model_slots"), dict):  # pyright: ignore[reportUnknownMemberType] - JSON
        return {str(r): int(f) for r, f in cast(list[tuple[str, int]], ranks(stats, list(listed), only_free=False))}
    m = stats.get("model_slots") if isinstance(stats, dict) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType] - JSON
    if not isinstance(m, dict):
        return None
    out: dict[str, int] = {}
    for k, v in m.items():  # pyright: ignore[reportUnknownVariableType] - JSON
        if isinstance(k, str) and isinstance(v, dict):
            try:
                out[k] = int(v.get("slots") or 0) - int(v.get("busy") or 0)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType] - JSON
            except (TypeError, ValueError):
                continue
    return out


def choose(listed: tuple[str, ...], stats: Callable[[], object]) -> tuple[str, dict[str, int] | None]:
    """The role of `listed` with the most free slots, and the counts it was chosen on; a tie, or stats that cannot
    be read, the first role listed. Never raises."""
    try:
        free = free_slots(stats(), listed)
    except Exception:  # noqa: BLE001 - the stats are advice: an unreadable answer picks the first role
        free = None
    if not free:
        return listed[0], free
    best = max(listed, key=lambda r: (free.get(r, 0), -listed.index(r)))
    return best, free


def store_key(trial: str, task: str) -> str:
    return f"ckpt/{trial}/{task}/{FILE}"


def _record(data: bytes | str | None) -> Json | None:
    """A pick record (a JSON object with its `role`), or None."""
    if not data:
        return None
    d: object = json.loads(data)
    if not isinstance(d, dict):
        return None
    rec = cast(Json, d)
    return rec if isinstance(rec.get("role"), str) else None


def read_local(raw: Path) -> Json | None:
    try:
        return _record((raw / FILE).read_text())
    except (OSError, ValueError):
        return None


def _write(raw: Path, rec: Json) -> None:
    raw.mkdir(parents=True, exist_ok=True)
    tmp = raw / (FILE + ".tmp")
    tmp.write_text(json.dumps(rec, indent=1) + "\n")
    tmp.replace(raw / FILE)


def _now(clock: Callable[[], float]) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock()))


class PickError(RuntimeError):
    """The store could not say or keep the task's role: the task goes back rather than risk a second choice."""


def _store(st: object | None) -> PickStore | None:
    return st if st is not None and hasattr(st, "put_new") and hasattr(st, "get_or_none") else None  # pyright: ignore[reportReturnType]


def recall(raw: Path, trial: str, task: str, st: object | None) -> str | None:
    """The role the task chose at its first start (raw/model-pick.json, else the store's object, copied here), or
    None when it never chose. Read whether or not this runner lists roles, so a task that chose one keeps it on a
    runner without the setting. PickError when the store cannot answer."""
    have = read_local(raw)
    if have is not None:
        return str(have["role"])
    ps = _store(st)
    if ps is None:
        return None
    try:
        got = _record(ps.get_or_none(store_key(trial, task)))
    except Exception as e:  # noqa: BLE001 - any store failure: not known, so not chosen again here
        raise PickError(f"model pick: the store's record not read ({type(e).__name__})") from None
    if got is None:
        return None
    _write(raw, {**got, "runs": [], "rounds": []})
    return str(got["role"])


def pick(
    listed: tuple[str, ...],
    raw: Path,
    trial: str,
    task: str,
    stats: Callable[[], object],
    st: object | None,
    log: Log,
    clock: Callable[[], float] = time.time,
) -> str:
    """The task's role: the one it chose at its first start (`recall`), else a new choice (`choose`), written to the
    store (write-once) and then here before it is returned. PickError when the store cannot read or keep it (a second
    runner could otherwise choose another role); without a store, the local file only."""
    have = recall(raw, trial, task, st)
    if have is not None:
        return have
    role, free = choose(listed, stats)
    rec: Json = {"role": role, "roles": list(listed), "free_slots": free, "chosen_at": _now(clock), "task": task}
    ps = _store(st)
    if ps is not None:
        key = store_key(trial, task)
        try:
            if not ps.put_new(key, (json.dumps(rec, indent=1) + "\n").encode()):
                got = _record(ps.get_or_none(key))  # another runner wrote it first: its choice stands
                if got is None:
                    raise PickError("model pick: another runner's record is there but not readable")
                rec = got
        except PickError:
            raise
        except Exception as e:  # noqa: BLE001 - any store failure: the choice is not kept, so not used
            raise PickError(f"model pick: the store's record not written ({type(e).__name__})") from None
    _write(raw, {**rec, "runs": [], "rounds": []})
    log(f"[{task}] model pick: {rec['role']} of {', '.join(listed)} (free slots {free})")
    return str(rec["role"])


def note(raw: Path, what: str, entry: Json, clock: Callable[[], float] = time.time) -> None:
    """A line in raw/model-pick.json's `runs` (a start: the model served) or `rounds`; never raises."""
    rec = read_local(raw)
    if rec is None:
        return
    try:
        lines: list[Json] = list(rec.get(what) or [])
        lines.append({**entry, "at": _now(clock)})
        rec[what] = lines
        _write(raw, rec)
    except (OSError, TypeError, ValueError):
        pass


def with_role(spec: Mapping[str, Any], role: str) -> Json:
    """The run's spec naming the chosen role (`model`, `model_chosen`), which its children's specs copy."""
    return {**spec, "model": role, "model_chosen": True}
