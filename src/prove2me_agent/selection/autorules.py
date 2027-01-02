# SPDX-License-Identifier: Apache-2.0
"""The rules of an automatic selection (`p2m-select auto --rules RULES.json`): one JSON file, checked against
`data/auto-rules.schema.json` (`p2m-auto-rules/1`). Every key is required; nothing has a default, but
`plan/submit_disproofs` (off when absent or false: then neither the plans nor the settings file name it) and
`hard_fallback` (off when absent or false: the new half takes no hard leaf).

Checked beyond the schema, before anything is read or asked: `new + retries == size`; the scaffold's and the
calibration leaf's `pins` are exactly what this package's scaffold declarations pin (a stale pin would queue tasks no
runner of the scaffold claims); `kind` is the scaffold's claim kind (the written plans carry no kind, and the poster
queues them as that one); `plan/fix_steps` and `plan/fix_minutes` are at least 1; `plan/submit_disproofs` true only with
`plan/submit` "auto" (as the poster); every class's case cap is at most the moderate-hard cap (the plan's: a block may
only be tighter). The file's sha256 is recorded with the selection.
"""

from __future__ import annotations

import functools
import hashlib
import json
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict, cast

import jsonschema

from .facts import SubmissionsRule

SCHEMA = "p2m-auto-rules/1"
CLASSES = ("easy", "moderate", "moderate-hard", "hard")


class RulesError(ValueError):
    """A rules file that does not hold (nothing is read or asked)."""


class Pins(TypedDict):
    scaffold: str
    harness_min: str
    statement_index: str


class Reserves(TypedDict):
    new: int
    retries: int


class RetryRules(TypedDict):
    first_trial: int
    max_trials: int
    half_closed: float


class Calibration(TypedDict):
    leaf: str
    alias: str
    selection: str
    scaffold: str
    pins: Pins
    case_cap_gpu_h: float
    lane_cap_gpu_h: float


class RecheckRules(TypedDict):
    request_budget: int
    new_window: int
    new_max: int
    retry_window: int
    retry_max: int


class PlanSettings(TypedDict):
    submit: str
    submit_disproofs: NotRequired[Literal[True]]  # written only when on
    index: bool
    outline_min_holes: int
    max_tries: int
    steps: int
    minutes: int
    fix_rounds: int
    fix_steps: int
    fix_minutes: int


@functools.cache
def schema() -> dict[str, Any]:
    path = resources.files("prove2me_agent.selection").joinpath("data", "auto-rules.schema.json")
    return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))


@dataclass(frozen=True, kw_only=True)
class Rules:
    raw: dict[str, Any]
    sha256: str

    @property
    def size(self) -> int:
        return int(self.raw["size"])

    @property
    def min_leaves(self) -> int:
        """The fewest leaves a trial is written with: half its size, rounded up. Below that, a trial's fixed costs
        (its number, its calibration leaf, one of the day's posts and of the open trials) buy less than half a
        trial."""
        return (self.size + 1) // 2

    @property
    def new(self) -> int:
        return int(self.raw["new"])

    @property
    def retries(self) -> int:
        return int(self.raw["retries"])

    @property
    def reserves(self) -> Reserves:
        return cast(Reserves, self.raw["reserves"])

    @property
    def per_source(self) -> int:
        return int(self.raw["per_source"])

    @property
    def retry(self) -> RetryRules:
        return cast(RetryRules, self.raw["retry"])

    @property
    def scaffold(self) -> str:
        return str(self.raw["scaffold"])

    @property
    def kind(self) -> str:
        return str(self.raw["kind"])

    @property
    def pins(self) -> Pins:
        return cast(Pins, self.raw["pins"])

    def cap(self, cls: str) -> float:
        """A class's case cap in GPU-h (a class outside the four: the plan's, the moderate-hard cap)."""
        caps = cast(dict[str, float], self.raw["case_cap_gpu_h"])
        # an unread class (trivial, research-level) runs at the plan's cap
        return float(caps[cls] if cls in caps else caps["moderate-hard"])  # dispatch: ok

    @property
    def plan_cap(self) -> float:
        return self.cap("moderate-hard")

    @property
    def plan(self) -> PlanSettings:
        """The plans' settings as written into every plan and the settings file: `submit_disproofs` only when true."""
        raw = cast(dict[str, Any], self.raw["plan"])
        return cast(PlanSettings, {k: v for k, v in raw.items() if k != "submit_disproofs" or v is True})

    @property
    def calibration(self) -> Calibration:
        return cast(Calibration, self.raw["calibration"])

    @property
    def recheck(self) -> RecheckRules:
        return cast(RecheckRules, self.raw["recheck"])

    @property
    def hard_fallback(self) -> bool:
        """Whether hard is the new half's last class, after moderate-hard and under its rules (`auto.hard_pool`,
        `choose.fill`'s `hard`); off when absent."""
        return self.raw.get("hard_fallback") is True

    @property
    def max_closure(self) -> int:
        return int(self.raw["max_closure"])

    @property
    def rule(self) -> SubmissionsRule:
        return cast(SubmissionsRule, self.raw["submissions_out"])

    @property
    def own_accounts(self) -> frozenset[str]:
        return frozenset(cast(list[str], self.raw["own_accounts"]))

    @property
    def platform_broken(self) -> frozenset[str]:
        return frozenset(cast(dict[str, str], self.raw["platform_broken"]))


def from_bytes(data: bytes, name: str = "rules") -> Rules:
    try:
        d: Any = json.loads(data)
    except ValueError as e:
        raise RulesError(f"{name}: not JSON ({e})") from None
    found: list[Any] = list(
        jsonschema.Draft202012Validator(schema()).iter_errors(d)  # pyright: ignore[reportUnknownMemberType] - jsonschema's own overloads
    )
    if found:
        errs = sorted(f"{'/'.join(str(p) for p in e.path) or '(top)'}: {e.message}" for e in found)
        raise RulesError(f"{name}: " + "; ".join(errs))
    r = Rules(raw=cast(dict[str, Any], d), sha256=hashlib.sha256(data).hexdigest())
    bad = problems(r)
    if bad:
        raise RulesError(f"{name}: " + "; ".join(bad))
    return r


def load(path: Path) -> Rules:
    try:
        data = path.read_bytes()
    except OSError as e:
        raise RulesError(f"{path}: {e}") from None
    return from_bytes(data, path.name)


def problems(r: Rules) -> list[str]:
    """What the schema cannot check (see the module text)."""
    from prove2me_agent.runtime import release
    from prove2me_agent.runtime.post import approval

    out: list[str] = []
    if r.new < 1:
        out.append(f"new {r.new}: a trial needs at least one new leaf (its own selection)")
    if r.new + r.retries != r.size:
        out.append(f"new {r.new} + retries {r.retries} is not size {r.size}")
    cal = r.calibration
    for what, sc, pins in (("pins", r.scaffold, r.pins), ("calibration/pins", cal["scaffold"], cal["pins"])):
        want = approval.candidate_pins(sc)
        if want is None:
            out.append(f"{what}: scaffold {sc} is not one this package runs")
        elif dict(pins) != want:
            out.append(f"{what}: {dict(pins)} are stale: scaffold {sc} pins {want}")
    sc = release.scaffold_of(r.scaffold)
    kinds = release.scaffold_kinds(sc) if sc is not None else []
    if r.kind not in kinds:
        out.append(f"kind {r.kind}: scaffold {r.scaffold} is claimed as {' or '.join(kinds) or 'no kind'}")
    elif sc is not None and r.kind != (claim := release.scaffold_kind(sc)):
        # The written plans carry no kind: the poster queues them as the scaffold's claim kind unless it is given
        # `--kind`, so any other kind here would silently become that one.
        out.append(
            f"kind {r.kind}: the written plans carry no kind and post as scaffold {r.scaffold}'s claim kind {claim}; "
            f"give kind {claim}"
        )
    for k in ("fix_steps", "fix_minutes"):
        if int(cast(Any, r.plan)[k]) < 1:
            out.append(f"plan/{k} {cast(Any, r.plan)[k]}: the plans need at least 1 (even with fix_rounds 0)")
    plan = cast(dict[str, Any], r.raw["plan"])
    if plan.get("submit_disproofs") is True and plan["submit"] != "auto":
        out.append('plan/submit_disproofs: what our check disproves is submitted only with plan/submit "auto"')
    for c in CLASSES:
        if r.cap(c) > r.plan_cap:
            out.append(f"case_cap_gpu_h/{c} {r.cap(c)} is over the moderate-hard (the plan's) {r.plan_cap}")
    if cal["case_cap_gpu_h"] > cal["lane_cap_gpu_h"]:
        out.append("calibration/case_cap_gpu_h is over its lane_cap_gpu_h (a block may only be tighter)")
    return out
