# SPDX-License-Identifier: Apache-2.0
"""The task spec: the contract between whoever posts prove2me tasks and the runtime that runs them.

`data/task-spec.schema.json` is the contract (version 2, the scaffolds of `scaffold.SCAFFOLDS`). A spec that does
not validate is refused before any work, with every error named; one that names a retired scaffold is told so. The
poster can run the same check before it posts (`p2m-runtime spec check FILE`).
`Spec` is the typed part the runtime routes on; the rest of the spec is read by the stage that owns it, through the
types in `spec_types` (the schema's shape, key for key).
"""

from __future__ import annotations

import functools
import json
from dataclasses import dataclass
from importlib import resources
from typing import Any, Literal, assert_never, cast

from jsonschema import Draft202012Validator

from prove2me_agent.runtime import scaffold
from prove2me_agent.runtime import spec_types as T
from prove2me_agent.runtime.scaffold import ScaffoldName

SPEC_VERSION = 2

# the runtime's names for a task's role; the spec's `v5.role` (`skeleton`, `hole`, `rest`, `asm`) or `role: submit`
TaskRole = Literal["outline", "hole", "rest", "assembly", "submit"]
TASK_ROLES: tuple[TaskRole, ...] = ("outline", "hole", "rest", "assembly", "submit")


class SpecError(ValueError):
    """A task spec that breaks the contract."""


@dataclass(frozen=True, kw_only=True)
class Caps:
    steps: int
    minutes: int
    fix_rounds: int
    fix_steps: int
    fix_minutes: int


@dataclass(frozen=True, kw_only=True)
class Spec:
    role: TaskRole
    trial: str
    leaf_id: str
    theorem: str
    scaffold: str  # a model task's runs (`errors` refuses a retired one); a submit task's may be retired
    caps: Caps | None  # None for a submit task, which runs no model
    raw: T.PostedSpec  # the whole validated spec, for the stage that reads the rest


@functools.cache
def _schema() -> str:
    path = resources.files("prove2me_agent.runtime").joinpath("data", "task-spec.schema.json")
    doc = cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
    defs = cast(dict[str, dict[str, Any]], doc["$defs"])
    defs["running"]["enum"] = list(scaffold.SCAFFOLDS)  # the registry: the files of data/scaffolds/
    defs["known"]["enum"] = [*scaffold.SCAFFOLDS, *sorted(scaffold.RETIRED)]
    return json.dumps(doc)


def schema() -> dict[str, Any]:
    """The contract, its scaffold names filled from the registry (`$defs`: `running`, `known`)."""
    return cast(dict[str, Any], json.loads(_schema()))


@functools.cache
def _validator() -> Draft202012Validator:
    return Draft202012Validator(schema())


def errors(doc: object) -> list[str]:
    """Every way `doc` breaks the contract, as `path: message` lines (empty when it validates)."""
    out: list[str] = []
    d = cast(dict[str, object], doc) if isinstance(doc, dict) else {}
    name = d.get("scaffold")
    # said first: a model task's enum names only what runs. A submit task's scaffold is the proof's provenance, and a
    # proof a retired scaffold made is still submitted.
    if isinstance(name, str) and name in scaffold.RETIRED and d.get("role") != "submit":  # dispatch: ok (as _role)
        out.append(f"scaffold: {scaffold.unknown(name)}")
    found: list[Any] = list(_validator().iter_errors(cast(Any, doc)))  # pyright: ignore[reportUnknownMemberType]
    for e in sorted(found, key=lambda e: [str(p) for p in e.absolute_path]):
        where = "/".join(str(p) for p in e.absolute_path) or "(spec)"
        out.append(f"{where}: {e.message}")
        # a oneOf failure says only that no branch matched; the branch that fits the spec's role says why
        out.extend(f"  {'/'.join(str(p) for p in c.absolute_path) or '(spec)'}: {c.message}" for c in _best(e))
    return out


def _best(e: Any) -> list[Any]:
    if e.validator != "oneOf" or not e.context:
        return []
    by_branch: dict[int, list[Any]] = {}
    for c in e.context:
        by_branch.setdefault(c.schema_path[0], []).append(c)
    fewest = min(by_branch.values(), key=len)
    return fewest[:8]


def _role(doc: T.PostedSpec) -> TaskRole:
    if doc.get("role") == "submit":  # dispatch: ok (only a submit spec has a top-level role; the schema checked it)
        return "submit"
    role = str(cast(T.ModelSpec, doc)["v5"]["role"])  # as a str: the last case names a role outside the contract
    match role:
        case "skeleton":
            return "outline"
        case "hole":
            return "hole"
        case "rest":
            return "rest"
        case "asm":
            return "assembly"
        case other:
            raise SpecError(f"v5/role: {other!r} is not a task role")


def _provenance(x: object) -> str:
    """A submit spec's scaffold: the proof's provenance, running or retired."""
    if scaffold.known(x):
        return str(x)
    raise SpecError(f"scaffold: {scaffold.unknown(x)}")


def _scaffold(x: object) -> ScaffoldName:
    try:
        return scaffold.name(x)
    except scaffold.ScaffoldError as e:
        raise SpecError(f"scaffold: {e}") from None


def check(doc: object) -> Spec:
    """The typed spec, or SpecError naming every error."""
    errs = errors(doc)
    if errs:
        raise SpecError("the task spec breaks the contract:\n" + "\n".join(errs))
    d = cast(T.PostedSpec, doc)
    role = _role(d)
    caps: Caps | None
    match role:
        case "submit":
            caps = None
        case "outline" | "hole" | "rest" | "assembly":
            c = cast(T.ModelSpec, d)["caps"]
            caps = Caps(
                steps=c["steps"],
                minutes=c["minutes"],
                fix_rounds=c["fix_rounds"],
                fix_steps=c["fix_steps"],
                fix_minutes=c["fix_minutes"],
            )
        case _:
            assert_never(role)
    pinned = cast(dict[str, object], d.get("pins") or {}).get(
        "scaffold", d["scaffold"]
    )  # dispatch: ok (a submit spec has no pins)
    if pinned != d["scaffold"]:  # the schema allows each value; a worker gives back a spec whose two disagree
        raise SpecError(f"pins.scaffold: {pinned!r} is not the spec's scaffold {d['scaffold']!r}")
    return Spec(
        role=role,
        trial=d["trial"],
        leaf_id=d["leaf_id"],
        theorem=d["theorem"],
        scaffold=_provenance(d["scaffold"]) if role == "submit" else _scaffold(d["scaffold"]),
        caps=caps,
        raw=d,
    )
