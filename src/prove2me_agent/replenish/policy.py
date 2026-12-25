# SPDX-License-Identifier: Apache-2.0
"""The replenisher's standing policy (`p2m-replenish-policy/1`, data/replenish-policy.schema.json).

A policy is an approval (`approved`, the line, null until given; `by`; `expires`, the last day it covers), limits
(`lead_h`, `max_open_trials`, `max_posts_per_day`, `fallback_factor`) and the selection rules (`selection`, a
`p2m-auto-rules/1` object, checked as `p2m-select auto` checks a rules file). It fails closed: a null approval, one
without an expiry, or one past its expiry covers nothing.

The poster takes a policy in place of the trial file's approval line (`p2m-runtime post --policy`): `apply` checks the
plan against the policy (the scaffold, the pins, the kind, the plan settings, the size, each leaf's case cap; the
calibration plan against the calibration leaf's) and, when it passes and the approval holds, writes the trial file's
approval line as `standing approval <policy sha256[:12]>: <approved>`. The poster then checks the plan against the
trial file as it always does.
"""

from __future__ import annotations

import datetime as dt
import functools
import hashlib
import json
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any, cast

import jsonschema

from prove2me_agent.selection import autorules
from prove2me_agent.selection.autorules import Rules, RulesError

Json = dict[str, Any]
SCHEMA = "p2m-replenish-policy/1"
LEAD_H = 12.0
FALLBACK_FACTOR = 2.0
STANDING = "standing approval"
LANES = frozenset({"default", "hard", "continuation"})
EPS = 1e-9


class PolicyError(ValueError):
    """A policy that is not right, or a plan it does not cover."""


@functools.cache
def schema() -> Json:
    text = resources.files("prove2me_agent.replenish").joinpath("data/replenish-policy.schema.json").read_text()
    return cast(Json, json.loads(text))


@dataclass(frozen=True)
class Policy:
    raw: Json
    sha256: str
    rules: Rules
    rules_bytes: bytes

    @property
    def approved(self) -> str | None:
        v = self.raw["approval"]["approved"]
        return v if isinstance(v, str) and v.strip() else None

    @property
    def by(self) -> str | None:
        return cast(str | None, self.raw["approval"]["by"])

    @property
    def expires(self) -> dt.date | None:
        v = self.raw["approval"]["expires"]
        return dt.date.fromisoformat(v) if isinstance(v, str) else None

    @property
    def lead_h(self) -> float:
        return float(self.raw["limits"].get("lead_h", LEAD_H))

    @property
    def max_open_trials(self) -> int:
        return int(self.raw["limits"]["max_open_trials"])

    @property
    def max_posts_per_day(self) -> int:
        return int(self.raw["limits"]["max_posts_per_day"])

    @property
    def fallback_factor(self) -> float:
        return float(self.raw["limits"].get("fallback_factor", FALLBACK_FACTOR))

    def approval_problem(self, today: dt.date) -> str | None:
        """Why the policy's approval covers nothing on `today` (UTC), else None."""
        if self.approved is None:
            return "the policy is not approved (approval.approved is null)"
        if self.expires is None:
            return "the policy's approval has no expiry (approval.expires): it covers nothing"
        if today > self.expires:
            return f"the policy's approval expired on {self.expires.isoformat()}"
        return None

    def line(self) -> str:
        """The approval line a trial posted under this policy carries."""
        return f"{STANDING} {self.sha256[:12]}: {self.approved}"


def from_bytes(data: bytes, name: str = "policy") -> Policy:
    try:
        d: Any = json.loads(data)
    except ValueError as e:
        raise PolicyError(f"{name}: not JSON ({e})") from None
    found: list[Any] = list(
        jsonschema.Draft202012Validator(schema()).iter_errors(d)  # pyright: ignore[reportUnknownMemberType] - jsonschema's own overloads
    )
    if found:
        errs = sorted(f"{'/'.join(str(p) for p in e.path) or '(top)'}: {e.message}" for e in found)
        raise PolicyError(f"{name}: " + "; ".join(errs))
    raw = cast(Json, d)
    rules_bytes = (json.dumps(raw["selection"], ensure_ascii=False, indent=1) + "\n").encode()
    try:
        rules = autorules.from_bytes(rules_bytes, f"{name}: selection")
    except RulesError as e:
        raise PolicyError(str(e)) from None
    return Policy(raw=raw, sha256=hashlib.sha256(data).hexdigest(), rules=rules, rules_bytes=rules_bytes)


def load(path: Path) -> Policy:
    try:
        data = path.read_bytes()
    except OSError as e:
        raise PolicyError(f"{path}: {e.strerror or e}") from None
    return from_bytes(data, path.name)


def _cap(x: object) -> float | None:
    v = cast(Mapping[str, Any], x).get("gpu_h") if isinstance(x, Mapping) else None
    return float(v) if isinstance(v, int | float) else None


def blocks(plan: Json) -> list[Json]:
    raw = plan.get("blocks")
    return [cast(Json, b) for b in cast(list[Any], raw) if isinstance(b, dict)] if isinstance(raw, list) else []


def leaves(b: Json) -> list[str]:
    raw = b.get("leaves")
    return [str(x) for x in cast(list[Any], raw)] if isinstance(raw, list) else []


def is_calibration(plan: Json) -> bool:
    bs = blocks(plan)
    return bool(bs) and all(b.get("group") == "calibration" for b in bs)


def plan_problems(plan: Json, pol: Policy, kind: str | None) -> list[str]:
    """Where `plan` is not what the policy's selection rules make (empty: it is covered)."""
    r = pol.rules
    bad: list[str] = []
    if kind is not None and kind != r.kind:
        bad.append(f"kind {kind}, the policy's is {r.kind}")
    for k, v in r.plan.items():
        if plan.get(k) != v:
            bad.append(f"{k} {plan.get(k)!r}, the policy's is {v!r}")
    plan_cap = _cap(plan.get("case_cap"))
    if is_calibration(plan):
        cal = r.calibration
        if plan.get("scaffold") != cal["scaffold"]:
            bad.append(f"calibration scaffold {plan.get('scaffold')}, the policy's is {cal['scaffold']}")
        if plan.get("pins") != dict(cal["pins"]):
            bad.append("the calibration plan's pins are not the policy's")
        got = [x for b in blocks(plan) for x in leaves(b)]
        if got != [cal["leaf"]]:
            bad.append(f"calibration leaves {got}, the policy's is [{cal['leaf']}]")
        if plan_cap is None or plan_cap > cal["lane_cap_gpu_h"] + EPS:
            bad.append(f"calibration plan case cap {plan_cap}, the policy's is {cal['lane_cap_gpu_h']}")
        for b in blocks(plan):
            c = _cap(b.get("case_cap"))
            if c is None or c > cal["case_cap_gpu_h"] + EPS:
                bad.append(f"calibration case cap {c}, the policy's is {cal['case_cap_gpu_h']}")
        return bad
    if plan.get("scaffold") != r.scaffold:
        bad.append(f"scaffold {plan.get('scaffold')}, the policy's is {r.scaffold}")
    if plan.get("pins") != dict(r.pins):
        bad.append("the plan's pins are not the policy's")
    if plan_cap is None or abs(plan_cap - r.plan_cap) > EPS:
        bad.append(f"plan case cap {plan_cap}, the policy's is {r.plan_cap}")
    n = 0
    for b in blocks(plan):
        if b.get("group") == "calibration":
            bad.append("a calibration block in the main plan (the calibration leaf has its own plan)")
            continue
        if b.get("lane") not in LANES:
            bad.append(f"lane {b.get('lane')!r} (the policy's plans use {', '.join(sorted(LANES))})")
        cap = _cap(b.get("case_cap"))
        cap = plan_cap if cap is None else cap
        raw_classes = b.get("classes")
        classes = cast(Mapping[str, Any], raw_classes if isinstance(raw_classes, Mapping) else {})
        for leaf in leaves(b):
            n += 1
            cls = str(classes.get(leaf, "moderate-hard"))
            if cls not in autorules.CLASSES:
                bad.append(f"{leaf}: class {cls!r}")
            elif cap is None or cap > r.cap(cls) + EPS:
                bad.append(f"{leaf}: case cap {cap} GPU-h, the policy's for {cls} is {r.cap(cls)}")
    if n == 0:
        bad.append("the plan has no leaves")
    if n > r.size:
        bad.append(f"{n} leaves, the policy's size is {r.size}")
    return bad


def apply(
    policy_file: Path,
    plan: Json,
    settings_file: Path,
    *,
    kind: str | None,
    dry_run: bool,
    today: dt.date | None = None,
    out: Callable[[str], None] = print,
) -> Path:
    """The poster's `--policy`: the settings file to check the plan against, with the standing approval line written
    (a dry run writes a copy, the trial's own is not changed). Raises PolicyError when the policy does not cover the
    plan; a dry run notes an approval that does not hold and returns the file unchanged."""
    pol = load(policy_file)
    bad = plan_problems(plan, pol, kind)
    if bad:
        raise PolicyError(f"the plan is not covered by {policy_file.name}: " + "; ".join(bad))
    why = pol.approval_problem(today or dt.datetime.now(dt.UTC).date())
    if why:
        if not dry_run:
            raise PolicyError(why)
        out(f"note: {why}; a real post refuses")
        return settings_file
    try:
        d = cast(Json, json.loads(settings_file.read_text(encoding="utf-8")))
    except (OSError, ValueError) as e:
        raise PolicyError(f"{settings_file.name}: {e}") from None
    line = pol.line()
    old = d.get("approved")
    if old not in (None, line):
        raise PolicyError(
            f"{settings_file.name} already has an approval line ({old!r}): post it without --policy, or write it again"
        )
    d["approved"] = line
    dec = d.get("decisions")
    if isinstance(dec, list) and not any(
        isinstance(x, dict) and cast(Json, x).get("text") == line for x in cast(list[Any], dec)
    ):
        cast(list[Any], dec).append(
            {"on": (today or dt.datetime.now(dt.UTC).date()).isoformat(), "by": STANDING, "text": line}
        )
    text = json.dumps(d, ensure_ascii=False, indent=2) + "\n"
    dest = Path(tempfile.mkdtemp(prefix="p2m-policy-")) / settings_file.name if dry_run else settings_file
    dest.write_text(text, encoding="utf-8")
    out(f"approval: {line} ({'a copy, dry run' if dry_run else settings_file.name})")
    return dest
