# SPDX-License-Identifier: Apache-2.0
"""A trial's selection settings: one JSON file, checked against `data/settings.schema.json`.

Every key the code reads is required by the schema and read as `settings[key]`: a key left out is an error that
names it, never a default.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

import jsonschema

BUDGET_MARGIN = 1.5  # the lookup budget covers the leaves wanted at 1.5 times the recent cost of one


def schema() -> dict:
    return json.loads(
        resources.files("prove2me_agent.selection").joinpath("data").joinpath("settings.schema.json").read_text()
    )


class SettingsError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    raw: dict

    @classmethod
    def load(cls, path: str | Path) -> Settings:
        return cls.from_dict(json.loads(Path(path).read_text()))

    @classmethod
    def from_dict(cls, d: dict) -> Settings:
        errors = sorted(jsonschema.Draft202012Validator(schema()).iter_errors(d), key=lambda e: list(e.path))
        if errors:
            raise SettingsError("; ".join(f"{'/'.join(map(str, e.path)) or '(top)'}: {e.message}" for e in errors))
        if set(d["selection"]["in_hand"]) & set(d["selection"]["mh_in_hand"]):
            raise SettingsError("selection: a theorem is both in_hand and mh_in_hand")
        return cls(d)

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
    def sel(self) -> dict:
        return self.raw["selection"]

    @property
    def lane(self) -> int:
        return self.sel["lane"]

    @property
    def reserves(self) -> int:
        return self.sel["reserves"]

    @property
    def target(self) -> int:
        return self.lane + self.reserves

    @property
    def rule(self) -> str:
        return self.sel["submissions_out"]

    @property
    def per_ns(self) -> int:
        return self.sel["per_ns"]

    @property
    def per_ns_proven(self) -> int:
        return self.sel["per_ns_proven"]

    @property
    def in_hand(self) -> dict:
        return dict(self.sel["in_hand"])

    @property
    def mh_in_hand(self) -> dict:
        return dict(self.sel["mh_in_hand"])

    @property
    def own_accounts(self) -> frozenset[str]:
        return frozenset(self.sel["own_accounts"])

    @property
    def platform_broken(self) -> frozenset[str]:
        return frozenset(self.sel["platform_broken"])

    @property
    def mh_leaves(self) -> int:
        return self.raw["lanes"]["moderate_hard"]["leaves"]

    def budget(self, in_hand_sources: int = 0) -> int:
        """Requests for the lookups: what the leaves still wanted cost lately, with a margin, at most the cap."""
        need = max(0, self.target - in_hand_sources)
        formula = int(math.ceil(need * self.sel["req_per_usable"] * BUDGET_MARGIN / 50.0) * 50)
        return min(self.sel["lookup_budget"], formula)
