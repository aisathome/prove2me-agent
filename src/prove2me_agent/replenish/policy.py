# SPDX-License-Identifier: Apache-2.0
"""The replenisher's standing policy (`p2m-replenish-policy/1`, data/replenish-policy.schema.json).

A policy is an approval (`approved`, the line, null until given; `by`; `expires`, the last day it covers), limits
(`lead_h`, `max_open_trials`, `max_posts_per_day`, `fallback_factor`, and the optional `catalog_max_age_h`) and the
selection rules (`selection`, a `p2m-auto-rules/1` object, checked as `p2m-select auto` checks a rules file). It
fails closed: a null approval, one without an expiry, or one past its expiry covers nothing.

The poster takes a policy in place of the trial file's approval line (`p2m-runtime post --policy`): `apply` checks the
plan against the policy, as `p2m-select auto` writes plans under the policy's selection rules: the root's `auto.json`
and the settings file record the rules' sha256, and it must be the policy's; the plan's own keys, its scaffold, pins,
kind and plan settings; and every block (its group, lane, selection, one leaf with its class, the case cap the rules
give that class, and no key the rules never write, such as `probe`); the calibration plan against the calibration
leaf's. When it passes and the approval holds, it returns a copy of the trial file with the approval line
`standing approval <policy sha256[:12]>: <approved>`; the poster checks the plan against that copy and writes the
line into the trial file itself only once every check passed (`write_line`). The approval may come from another
policy than the plans' (`approval_file`: a resumed trial is checked against the policy it was posted under, and
posted under the current approval).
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
EM = ("easy", "moderate")
# what `selection.auto.plans` writes, and nothing else (a key it never writes, such as `probe`, changes what runs)
PLAN_KEYS = frozenset(
    {"trial", "scaffold", "case_cap", "per_source", "pins", "text", "_notes", "blocks", "campaign_part"}
)
BLOCK_KEYS = frozenset({"group", "lane", "selection", "leaves", "classes", "orphans", "order", "case_cap"})
CALIBRATION_BLOCK_KEYS = frozenset({"group", "lane", "selection", "leaves", "order", "case_cap"})
CALIBRATION_PART = "calibration leaf"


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

    @property
    def catalog_max_age_h(self) -> float | None:
        """The oldest catalog snapshot a run may select from, in hours since it was published (none when unset)."""
        v = self.raw["limits"].get("catalog_max_age_h")
        return None if v is None else float(v)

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
        return line_of(self.sha256, str(self.approved))


def line_of(sha256: str, approved: str) -> str:
    """The standing approval line: the policy's sha256 (its first 12 hex) and its approval text."""
    return f"{STANDING} {sha256[:12]}: {approved}"


def standing_line(data: bytes, name: str = "policy") -> str:
    """The line `Policy.line` gives for the policy in `data`, read from its approval alone (a copy an older release
    wrote still gives its line). PolicyError when it is not JSON or holds no approval text."""
    try:
        d: Any = json.loads(data)
    except ValueError as e:
        raise PolicyError(f"{name}: not JSON ({e})") from None
    appr: object = cast(Json, d).get("approval") if isinstance(d, dict) else None
    v: object = cast(Json, appr).get("approved") if isinstance(appr, dict) else None
    if not isinstance(v, str) or not v.strip():
        raise PolicyError(f"{name}: no approval text (approval.approved): the approval line cannot be computed")
    return line_of(hashlib.sha256(data).hexdigest(), v)


NO_APPROVAL: Json = {"approved": None, "by": None, "expires": None}


def _no_approval(d: Any) -> Any:
    """`d` with its approval block read as null (a JSON value that is not an object is left to the schema)."""
    if not isinstance(d, dict):
        return d
    top = cast(Json, d)
    return {**top, "approval": dict(NO_APPROVAL)} if "approval" in top else top


def from_bytes(data: bytes, name: str = "policy", *, approval: bool = True) -> Policy:
    """The policy in `data`. `approval` False: its approval block is read as null (not checked, never used), for a
    policy whose plans, limits and rules count but whose approval does not, such as the copy a bundle holds (a resume
    posts under the current policy's approval). Its sha256 is still that of `data`."""
    try:
        d: Any = json.loads(data)
    except ValueError as e:
        raise PolicyError(f"{name}: not JSON ({e})") from None
    if not approval:
        d = _no_approval(d)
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


def load(path: Path, *, approval: bool = True) -> Policy:
    try:
        data = path.read_bytes()
    except OSError as e:
        raise PolicyError(f"{path}: {e.strerror or e}") from None
    return from_bytes(data, path.name, approval=approval)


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


def _same(a: float | None, b: float) -> bool:
    return a is not None and abs(a - b) <= EPS


def _folders(trial: str) -> tuple[str | None, str | None]:
    """The trial's own selection folders (`<date>-tN`, `<date>-tNmh`) as patterns: None when not a trial."""
    return (rf"^\d{{4}}-\d{{2}}-\d{{2}}-{trial}$", rf"^\d{{4}}-\d{{2}}-\d{{2}}-{trial}mh$") if trial else (None, None)


def plan_problems(plan: Json, pol: Policy, kind: str | None) -> list[str]:
    """Where `plan` is not what the policy's selection rules make (empty: it is covered)."""
    import re

    r = pol.rules
    bad: list[str] = []
    if kind is not None and kind != r.kind:
        bad.append(f"kind {kind}, the policy's is {r.kind}")
    for k in sorted(set(plan) - PLAN_KEYS - set(r.plan)):
        bad.append(f"plan key {k!r}: the policy's rules never write it")
    for k, v in r.plan.items():
        if plan.get(k) != v:
            bad.append(f"{k} {plan.get(k)!r}, the policy's is {v!r}")
    plan_cap = _cap(plan.get("case_cap"))
    trial = str(plan.get("trial") or "")
    if is_calibration(plan):
        cal = r.calibration
        if plan.get("scaffold") != cal["scaffold"]:
            bad.append(f"calibration scaffold {plan.get('scaffold')}, the policy's is {cal['scaffold']}")
        if plan.get("pins") != dict(cal["pins"]):
            bad.append("the calibration plan's pins are not the policy's")
        if plan.get("campaign_part") != CALIBRATION_PART:
            bad.append(f"calibration campaign_part {plan.get('campaign_part')!r}, the rules' is {CALIBRATION_PART!r}")
        if plan.get("per_source") != r.per_source:
            bad.append(f"per_source {plan.get('per_source')!r}, the policy's is {r.per_source}")
        got = [x for b in blocks(plan) for x in leaves(b)]
        if got != [cal["leaf"]]:
            bad.append(f"calibration leaves {got}, the policy's is [{cal['leaf']}]")
        if not _same(plan_cap, cal["lane_cap_gpu_h"]):
            bad.append(f"calibration plan case cap {plan_cap}, the policy's is {cal['lane_cap_gpu_h']}")
        for b in blocks(plan):
            for k in sorted(set(b) - CALIBRATION_BLOCK_KEYS):
                bad.append(f"calibration block key {k!r}: the policy's rules never write it")
            if b.get("lane") != "calibration" or b.get("selection") != cal["selection"] or b.get("order") != 0:
                bad.append(
                    f"calibration block lane {b.get('lane')!r}, selection {b.get('selection')!r}, order "
                    f"{b.get('order')!r}: the rules' are 'calibration', {cal['selection']!r}, 0"
                )
            c = _cap(b.get("case_cap"))
            if not _same(c, cal["case_cap_gpu_h"]):
                bad.append(f"calibration case cap {c}, the policy's is {cal['case_cap_gpu_h']}")
        return bad
    if plan.get("campaign_part") is not None:
        bad.append(f"campaign_part {plan.get('campaign_part')!r}: the main plan is the trial's own part")
    if plan.get("scaffold") != r.scaffold:
        bad.append(f"scaffold {plan.get('scaffold')}, the policy's is {r.scaffold}")
    if plan.get("pins") != dict(r.pins):
        bad.append("the plan's pins are not the policy's")
    if not _same(plan_cap, r.plan_cap):
        bad.append(f"plan case cap {plan_cap}, the policy's is {r.plan_cap}")
    if "per_source" in plan and plan["per_source"] != r.per_source:
        bad.append(f"per_source {plan['per_source']!r}, the policy's is {r.per_source}")
    lane_f, mh_f = _folders(trial)
    new = retries = 0
    for b in blocks(plan):
        if b.get("group") == "calibration":
            bad.append("a calibration block in the main plan (the calibration leaf has its own plan)")
            continue
        for k in sorted(set(b) - BLOCK_KEYS):
            bad.append(f"block key {k!r}: the policy's rules never write it")
        lane, group, sel = b.get("lane"), b.get("group"), str(b.get("selection") or "")
        if lane not in LANES:
            bad.append(f"lane {lane!r} (the policy's plans use {', '.join(sorted(LANES))})")
        if b.get("order") != 0:
            bad.append(f"block order {b.get('order')!r}: the rules write 0")
        lv = leaves(b)
        if len(lv) != 1:
            bad.append(f"a block of {len(lv)} leaves: the rules write one leaf a block")
        raw_classes = b.get("classes")
        classes = cast(Mapping[str, Any], raw_classes if isinstance(raw_classes, Mapping) else {})
        cap = _cap(b.get("case_cap"))
        cap = plan_cap if cap is None else cap
        for leaf in lv:
            cls = str(classes.get(leaf) or "")
            where = f"{leaf} ({lane}, {cls or 'no class'})"
            if cls not in autorules.CLASSES:
                bad.append(f"{where}: class {cls!r}")
                continue
            if lane == "default":  # dispatch: ok (any other lane was flagged above, against LANES)
                new += 1
                if cls not in EM or group != "open" or not (lane_f and re.match(lane_f, sel)):
                    bad.append(f"{where}: group {group!r}, selection {sel!r} are not the rules' default lane")
            elif lane == "hard":
                new += 1
                if cls in EM or group != "open-hard" or not (mh_f and re.match(mh_f, sel)):
                    bad.append(f"{where}: group {group!r}, selection {sel!r} are not the rules' hard lane")
                if cls == "hard" and not r.hard_fallback:
                    bad.append(f"{where}: a new hard leaf, and the policy's rules have no hard_fallback")
            elif lane == "continuation":
                retries += 1
                if group != "open-hard" or (lane_f and re.match(lane_f, sel)) or (mh_f and re.match(mh_f, sel)):
                    bad.append(f"{where}: group {group!r}, selection {sel!r} are not the rules' retry lane")
            if not _same(cap, r.cap(cls)):
                bad.append(f"{where}: case cap {cap} GPU-h, the policy's for {cls} is {r.cap(cls)}")
    n = new + retries
    if n == 0:
        bad.append("the plan has no leaves")
    elif new < 1 or n < r.min_leaves:  # what the selection never writes, short or not
        bad.append(
            f"{new} new of {n} leaves: the rules write a trial with a new leaf and at least {r.min_leaves} leaves"
        )
    if n > r.size:
        bad.append(f"{n} leaves, the policy's size is {r.size}")
    # A short new half is filled with retries (selection/auto.py): more retries than the retry half only in the
    # places the new half left open, so never more than the size in all (above) and never more new leaves.
    if new > r.new or retries > r.retries + (r.new - new):
        bad.append(
            f"{new} new and {retries} retries, the policy's are {r.new} and {r.retries} "
            "(retries may fill only the places a short new half leaves)"
        )
    return bad


def provenance_problems(pol: Policy, settings: Json, root: Path | None) -> list[str]:
    """Where the root was not written by `p2m-select auto` under the policy's own selection rules: the rules' sha256
    in the settings file and in the root's `auto.json` must both be the policy's."""
    want = pol.rules.sha256
    bad: list[str] = []
    sel = settings.get("selection")
    got = cast(Json, sel).get("rules_sha256") if isinstance(sel, dict) else None
    if settings.get("script") != "p2m-select auto" or got != want:
        bad.append(f"the settings file was not written by p2m-select auto under the policy's rules ({got!r})")
    rep: Any = None
    if root is not None:
        try:
            rep = json.loads((root / "auto.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            rep = None
    got = cast(Json, rep).get("rules_sha256") if isinstance(rep, dict) else None
    if got != want:
        bad.append(f"the root's auto.json does not record the policy's rules ({got!r})")
    return bad


def selection_problems(plan: Json, pol: Policy, root: Path | None) -> list[str]:
    """Where a new leaf's class in the plan is not the one its trial selection's saved reading gives: the rubric's
    class of the reading's signals; a hard one also only under rules with `hard_fallback` and of the grade "hard"
    (what the selection takes). The plan's label alone is not trusted: a hard leaf labelled moderate-hard would get
    past the rules' hard check. The retries' classes come from earlier selections and are not checked here."""
    from prove2me_agent.selection import rubric
    from prove2me_agent.selection.trialtools.catalog_read import grade

    if root is None or is_calibration(plan):
        return []
    bad: list[str] = []
    saved: dict[str, dict[str, Json] | None] = {}
    for b in blocks(plan):
        if b.get("lane") not in ("default", "hard"):
            continue
        sel = str(b.get("selection") or "")
        if sel not in saved:
            try:
                d: Any = json.loads((root / "raw" / sel / "selection.json").read_text(encoding="utf-8"))
                xs = cast(list[Any], cast(Json, d).get("leaves") or [])
                saved[sel] = {
                    str(cast(Json, x)["leaf_id"]): cast(Json, x) for x in xs if isinstance(x, dict) and "leaf_id" in x
                }
            except (OSError, ValueError, TypeError, AttributeError):
                saved[sel] = None
        by_leaf = saved[sel]
        raw_classes = b.get("classes")
        classes = cast(Mapping[str, Any], raw_classes if isinstance(raw_classes, Mapping) else {})
        for leaf in leaves(b):
            x = by_leaf.get(leaf) if by_leaf is not None else None
            rd: Any = x.get("reading") if x is not None else None
            signals: Any = cast(Json, rd).get("signals") if isinstance(rd, dict) else None
            if not isinstance(signals, list):
                bad.append(f"{leaf}: no saved reading in selection {sel!r}")
                continue
            try:
                want = rubric.classify(cast(list[str], signals))
            except ValueError:
                bad.append(f"{leaf}: its saved reading in {sel!r} has no class")
                continue
            if classes.get(leaf) != want:
                bad.append(f"{leaf}: class {classes.get(leaf)!r} in the plan, its saved reading's is {want!r}")
            elif want == "hard" and not (pol.rules.hard_fallback and grade(cast(list[str], signals)) == "hard"):
                bad.append(f"{leaf}: a new hard leaf the policy's rules do not take")
    return bad


def apply(
    policy_file: Path,
    plan: Json,
    settings_file: Path,
    *,
    kind: str | None,
    dry_run: bool,
    root: Path | None = None,
    approval_file: Path | None = None,
    today: dt.date | None = None,
    out: Callable[[str], None] = print,
) -> Path:
    """The poster's `--policy`: a copy of the settings file with the standing approval line (the trial's own is not
    changed: `write_line` writes it once the post passed every check). Raises PolicyError when the policy does not
    cover the plan, or the root was not written under its rules; a dry run notes an approval that does not hold and
    returns the file unchanged. `approval_file`: the policy whose approval posts (default `policy_file`)."""
    # With another policy's approval, `policy_file`'s own approval block is not read (a bundle's copy may predate
    # what the schema now asks of an approval); the approving policy is checked in full.
    pol = load(policy_file, approval=approval_file is None)
    ok = load(approval_file) if approval_file is not None else pol
    try:
        d = cast(Json, json.loads(settings_file.read_text(encoding="utf-8")))
    except (OSError, ValueError) as e:
        raise PolicyError(f"{settings_file.name}: {e}") from None
    where = root or settings_file.parent.parent
    bad = plan_problems(plan, pol, kind) + provenance_problems(pol, d, where) + selection_problems(plan, pol, where)
    if bad:
        raise PolicyError(f"the plan is not covered by {policy_file.name}: " + "; ".join(bad))
    why = ok.approval_problem(today or dt.datetime.now(dt.UTC).date())
    if why:
        if not dry_run:
            raise PolicyError(why)
        out(f"note: {why}; a real post refuses")
        return settings_file
    line = ok.line()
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
    dest = Path(tempfile.mkdtemp(prefix="p2m-policy-")) / settings_file.name
    dest.write_text(text, encoding="utf-8")
    out(f"approval: {line} (checked on a copy{', dry run' if dry_run else ''})")
    return dest


def write_line(copy: Path, settings_file: Path, out: Callable[[str], None] = print) -> None:
    """The approval line into the trial's own settings file: the checked copy `apply` returned, once the post passed
    every check (a refused post leaves the file as it was)."""
    if copy == settings_file:
        return
    settings_file.write_text(copy.read_text(encoding="utf-8"), encoding="utf-8")
    out(f"approval written: {settings_file.name}")
