# SPDX-License-Identifier: Apache-2.0
"""The two files this package and a runner's operator exchange, as schemas: RELEASE.json and the lane table.

`data/release.schema.json` is the runner package's RELEASE.json (`release.package` writes it and checks it here before
it does); `data/lane-table.schema.json` is the lane table the runner's set-up writes and a model worker reads
(`worker.read_lane_table`). An operator reads the schemas and checks a file with `p2m-runtime release schema|check`
and `p2m-runtime lane-table schema|check`, without importing anything.

`release_errors` adds the rules between a release's keys that a schema cannot say (its kinds are its eligibility's,
a scaffold's kinds are model kinds and hold its own). `eligibility_errors` checks a release's `eligibility` alone,
which is all `release.eligible` reads: an older release whose other keys differ still answers.

The worker does not validate a lane table against the schema: `read_lane_table` keeps its own checks, so what a runner
does with a given table is the same as before the schema was written. The tests hold the two together.
"""

from __future__ import annotations

import functools
import json
from importlib import resources
from pathlib import Path
from typing import Any, Literal, assert_never, cast, get_args

from jsonschema import Draft202012Validator

Contract = Literal["release", "lane-table"]
CONTRACTS: tuple[Contract, ...] = get_args(Contract)

Json = dict[str, Any]


def schema_file(name: Contract) -> str:
    match name:
        case "release":
            return "release.schema.json"
        case "lane-table":
            return "lane-table.schema.json"
        case _:
            assert_never(name)


@functools.cache
def schema(name: Contract) -> Json:
    path = resources.files("prove2me_agent.runtime").joinpath("data", schema_file(name))
    return cast(Json, json.loads(path.read_text(encoding="utf-8")))


def _errors(sch: Json, doc: object, root: str) -> list[str]:
    found: list[Any] = list(Draft202012Validator(sch).iter_errors(cast(Any, doc)))  # pyright: ignore[reportUnknownMemberType]
    found.sort(key=lambda e: [str(p) for p in e.absolute_path])
    return [f"{'/'.join(str(p) for p in e.absolute_path) or root}: {e.message}"[:400] for e in found]


def _outside(names: object, of: object) -> list[str]:
    return sorted({str(n) for n in cast(list[object], names) if n not in cast(list[object], of)})


def release_errors(doc: object) -> list[str]:
    """Every way `doc` is not a runner package's RELEASE.json, as `path: message` lines (empty when it is one): the
    schema, then the rules between its keys."""
    out = _errors(schema("release"), doc, "(release)")
    if out:
        return out
    r = cast(Json, doc)
    e: Json = r["eligibility"]
    model: list[str] = e["model_kinds"]
    if sorted(r["kinds"]) != sorted({*model, *e["submit_kinds"]}):
        out.append("kinds: not the eligibility's model_kinds and submit_kinds")
    if sorted(r["opt_in_kinds"]) != sorted(e["opt_in_kinds"]):
        out.append("opt_in_kinds: not the eligibility's opt_in_kinds")
    for where, vs in (("spec_versions", r["spec_versions"]), ("eligibility/spec_versions", e["spec_versions"])):
        if not all(type(v) is int for v in vs):  # a schema's integer also takes 2.0; the worker's reader does not
            out.append(f"{where}: not whole numbers written without a fraction")
    if gone := _outside(e["opt_in_kinds"], model):
        out.append(f"eligibility/opt_in_kinds: {', '.join(gone)} not in model_kinds")
    if sorted(e["scaffolds"]) != sorted(r["scaffolds"]):
        out.append("eligibility/scaffolds: not the names in scaffolds")
    for name, sc in cast(dict[str, Json], r["scaffolds"]).items():
        named: list[str] = [sc["kind"], *sc.get("kinds", [])]
        if gone := _outside(named, model):
            out.append(f"scaffolds/{name}: {', '.join(gone)} not in eligibility/model_kinds")
        if "kinds" in sc and sc["kind"] not in sc["kinds"]:
            out.append(f"scaffolds/{name}: its kind {sc['kind']} is not in its kinds")
    return out


def eligibility_errors(e: object) -> list[str]:
    """Every way `e` is not a release's `eligibility` (the part `release.eligible` reads)."""
    sch = schema("release")
    return _errors({"$defs": sch["$defs"], **sch["properties"]["eligibility"]}, e, "(eligibility)")


def lane_table_errors(doc: object) -> list[str]:
    """Every way `doc` is not a lane table, as `path: message` lines (empty when it is one)."""
    return _errors(schema("lane-table"), doc, "(lane table)")


def errors(name: Contract, doc: object) -> list[str]:
    match name:
        case "release":
            return release_errors(doc)
        case "lane-table":
            return lane_table_errors(doc)
        case _:
            assert_never(name)


def read(path: Path) -> object:
    """The JSON document at `path`; ValueError (why) when it cannot be read."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"{path}: unreadable ({type(e).__name__})") from None
