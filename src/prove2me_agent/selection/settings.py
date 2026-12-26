# SPDX-License-Identifier: Apache-2.0
"""A trial's selection settings: one JSON file, checked against `data/settings.schema.json`.

Every key the code reads is required by the schema and read as `settings[key]`: a key left out is an error that
names it, never a default.

A trial has one size, `selection.leaves`, filled easy first, then moderate, then moderate-hard (`choose`). Settings
written for two separately sized lanes (`selection.lane` and `lanes.moderate_hard.leaves`) are still a valid file,
so the runtime can post a trial that was approved under them, but a selection does not run from them: `Settings`
refuses them and says what to write instead.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict, cast

import jsonschema

from .facts import SubmissionsRule
from .lean import MAX_CLOSURE

BUDGET_MARGIN = 1.5  # the lookup budget covers the leaves wanted at 1.5 times the recent cost of one


# The settings file as `data/settings.schema.json` requires it: every key the schema lists as `required` is a required
# key here, and the two it leaves optional (`previous`, `approved`) are `NotRequired`. A test compares the two.


class EnvironmentSettings(TypedDict):
    mathlib_rev: str
    toolchain: str


class SelectionSettings(TypedDict):
    leaves: int
    per_source: int
    reserves: int
    lookup_budget: int
    req_per_usable: float
    per_ns: int
    per_ns_proven: int
    submissions_out: SubmissionsRule
    in_hand: dict[str, str]
    mh_in_hand: dict[str, str]
    backlog: NotRequired[int]
    source: NotRequired[Literal["pool", "catalog"]]
    max_closure: NotRequired[int]
    disproof_lane: NotRequired[bool]
    own_accounts: list[str]
    platform_broken: dict[str, str]


class LaneAb(TypedDict):
    scaffold: str  # the other scaffold of an A/B within the lane's plan


class LaneSettings(TypedDict):
    scaffold: str
    case_cap_gpu_h: float
    pins: NotRequired[dict[str, str]]
    ab: NotRequired[LaneAb]


class CalibrationLaneSettings(TypedDict):
    case_cap_gpu_h: float


class ModerateHardLaneSettings(LaneSettings):
    campaign_part: str


class LanesSettings(TypedDict):
    default: LaneSettings
    calibration: CalibrationLaneSettings
    moderate_hard: ModerateHardLaneSettings


class CalibrationSettings(TypedDict):
    leaf_id: str
    alias: str
    selection: str
    theorem_id: str


class PlanSettings(TypedDict):
    submit: Literal["auto", "manual", "never"]
    submit_disproofs: NotRequired[bool]  # with submit auto only; the plans name it only when true
    index: bool
    outline_min_holes: int
    max_tries: int
    steps: int
    minutes: int
    fix_rounds: int
    fix_steps: int
    fix_minutes: int


class SettingsDoc(TypedDict):
    schema: Literal["p2m-selection/1"]
    trial: int
    previous: NotRequired[int | None]
    date: str
    approved: NotRequired[str | None]
    environment: EnvironmentSettings
    selection: SelectionSettings
    lanes: LanesSettings
    calibration: CalibrationSettings
    plan: PlanSettings


def schema() -> dict[str, Any]:
    return json.loads(
        resources.files("prove2me_agent.selection").joinpath("data").joinpath("settings.schema.json").read_text()
    )


class SettingsError(ValueError):
    pass


def two_lane_keys(d: object) -> list[str]:
    """The keys of the earlier two-lane settings that `d` holds: `selection/lane`, `lanes/moderate_hard/leaves`."""

    def at(o: object, key: str) -> object:
        return cast(dict[str, object], o).get(key) if isinstance(o, dict) else None

    found: list[str] = []
    if at(at(d, "selection"), "lane") is not None:
        found.append("selection/lane")
    if at(at(at(d, "lanes"), "moderate_hard"), "leaves") is not None:
        found.append("lanes/moderate_hard/leaves")
    return found


@dataclass(frozen=True)
class Settings:
    raw: SettingsDoc

    @classmethod
    def load(cls, path: str | Path) -> Settings:
        return cls.from_dict(json.loads(Path(path).read_text()))

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Settings:
        old = two_lane_keys(d)
        if old:
            raise SettingsError(
                f"{' and '.join(old)}: settings for two separately sized lanes. A trial has one size now: remove "
                f"{'them' if len(old) > 1 else 'it'} and give selection/leaves, the leaves the trial takes, filled "
                "easy first, then moderate, then moderate-hard"
            )
        found: list[Any] = list(
            jsonschema.Draft202012Validator(schema()).iter_errors(d)  # pyright: ignore[reportUnknownMemberType] - jsonschema's own overloads
        )
        errors = sorted(found, key=lambda e: list(e.path))
        if errors:
            raise SettingsError("; ".join(f"{'/'.join(map(str, e.path)) or '(top)'}: {e.message}" for e in errors))
        if set(d["selection"]["in_hand"]) & set(d["selection"]["mh_in_hand"]):
            raise SettingsError("selection: a theorem is both in_hand and mh_in_hand")
        if d["selection"].get("source") == "catalog" and not d["selection"].get("backlog"):
            raise SettingsError(
                "selection/source: a selection from the catalog takes its new leaves from the catalog's backlog: "
                "give selection/backlog, the most of them the run rechecks (at least 1)"
            )
        if d["plan"].get("submit_disproofs") is True and d["plan"]["submit"] != "auto":
            raise SettingsError(
                'plan/submit_disproofs: what our check disproves is submitted only with plan/submit "auto", '
                "as the poster requires"
            )
        if d["selection"].get("disproof_lane"):
            sel = d["selection"]
            if sel.get("source") != "catalog":
                raise SettingsError(
                    "selection/disproof_lane: the disproof lane takes its leaves from the catalog's shortlist only: "
                    'give selection/source "catalog"'
                )
            if sel["in_hand"] or sel["mh_in_hand"]:
                raise SettingsError(
                    "selection/disproof_lane: the disproof lane takes its leaves from the catalog's shortlist only: "
                    "selection/in_hand and selection/mh_in_hand must be {}"
                )
        return cls(cast(SettingsDoc, d))  # the schema check above is what makes it one

    # the parts the code reads
    @property
    def trial(self) -> int:
        return self.raw["trial"]

    @property
    def date(self) -> str:
        return self.raw["date"]

    @property
    def rev(self) -> str:
        return self.raw["environment"]["mathlib_rev"]

    @property
    def sel(self) -> SelectionSettings:
        return self.raw["selection"]

    @property
    def size(self) -> int:
        """The leaves the trial takes, whatever their class."""
        return self.sel["leaves"]

    @property
    def per_source(self) -> int:
        """The most easy and moderate leaves one source gives; a moderate-hard leaf is its source's only one."""
        return self.sel["per_source"]

    @property
    def reserves(self) -> int:
        return self.sel["reserves"]

    @property
    def target(self) -> int:
        return self.size + self.reserves

    @property
    def rule(self) -> SubmissionsRule:
        return self.sel["submissions_out"]

    @property
    def per_ns(self) -> int:
        return self.sel["per_ns"]

    @property
    def per_ns_proven(self) -> int:
        return self.sel["per_ns_proven"]

    @property
    def in_hand(self) -> dict[str, str]:
        return dict(self.sel["in_hand"])

    @property
    def mh_in_hand(self) -> dict[str, str]:
        return dict(self.sel["mh_in_hand"])

    @property
    def backlog(self) -> int:
        """The most read theorems the run takes from the catalog as leaves in hand (0: none)."""
        return self.sel.get("backlog", 0)

    @property
    def source(self) -> Literal["pool", "catalog"]:
        """Where the run's new leaves come from: "pool" (the default: the scan window and the pool, looked up and read,
        with the catalog's backlog when one is given) or "catalog" (only the catalog's backlog: no scan, no lookups,
        no readings, the catalog at any age)."""
        return self.sel.get("source", "pool")

    @property
    def disproof_lane(self) -> bool:
        """A disproof selection: its leaves are only the catalog's shortlist of statements a check judged false with a
        counterexample (`catalog.disproof_backlog`, `choose.disproof_fill`). False (the default): every reading with
        false-statement risk stays out, as in every other selection."""
        return bool(self.sel.get("disproof_lane", False))

    @property
    def max_closure(self) -> int:
        """The most definition modules a candidate's whole import closure may have (default 4)."""
        return int(self.sel.get("max_closure", MAX_CLOSURE))  # the schema's integer allows 25.0

    @property
    def own_accounts(self) -> frozenset[str]:
        return frozenset(self.sel["own_accounts"])

    @property
    def platform_broken(self) -> frozenset[str]:
        return frozenset(self.sel["platform_broken"])

    def budget(self, in_hand_sources: int = 0) -> int:
        """Requests for the lookups: what the leaves still wanted cost lately, with a margin, at most the cap."""
        need = max(0, self.target - in_hand_sources)
        formula = int(math.ceil(need * self.sel["req_per_usable"] * BUDGET_MARGIN / 50.0) * 50)
        return min(self.sel["lookup_budget"], formula)
