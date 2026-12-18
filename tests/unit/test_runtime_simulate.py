# SPDX-License-Identifier: Apache-2.0
"""The outcome simulator's gate (`runtime/simulate.py`, `p2m-runtime simulate`): every registered scaffold with a
predecessor is simulated on moderate-hard leaves with the production caps and the fitted outcome model, through the
runtime's own decisions and budget code, and must not be clearly worse than its predecessor (data/simulate.json's
rule). A verdict that fails stands only with a reasoned override; v24, the scaffold the gate was built for, must fail
on its own numbers.

The runs take about half a minute on four cores: they are made once per session, one process per scaffold."""

from __future__ import annotations

import copy
import dataclasses
import json
import os
import random
from pathlib import Path
from typing import Any, cast

import pytest

from prove2me_agent.runtime import budget_table as BT
from prove2me_agent.runtime import cli, scaffold
from prove2me_agent.runtime import outcome as O
from prove2me_agent.runtime import simulate as S

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = ROOT / "examples" / "settings.json"
KNOWN_BAD = frozenset({"v24"})  # the scaffolds whose gate must fail (their override says why they stay)
V24_STYLE = "v25 + v24's step box and continuation"


def v24_style() -> dict[str, Any]:
    """v25 with v24's step box and continuation in place of its fix rounds (and v24's fix texts, which the
    continuation needs): a new scaffold that brings v24's budget back."""
    d = copy.deepcopy(scaffold.declaration("v25"))
    v24 = scaffold.declaration("v24")
    d["step_continuation"] = True
    for k in ("fix/continue-head", "fix/todo-continue"):
        d["texts"][k] = v24["texts"][k]
    d["messages"]["fix"] = v24["messages"]["fix"]
    return d


@pytest.fixture(scope="session")
def settings() -> S.Settings:
    return S.load_settings()


@pytest.fixture(scope="session")
def runs(settings: S.Settings) -> dict[str, S.Run]:
    want = set(settings.against) | set(settings.against.values())
    decls: dict[str, dict[str, Any]] = {n: scaffold.declaration(n) for n in scaffold.SCAFFOLDS if n in want}
    decls[V24_STYLE] = v24_style()
    return S.runs(decls, settings, workers=min(len(decls), os.cpu_count() or 1))


def test_the_settings_are_the_production_lane(settings: S.Settings) -> None:
    prod = BT.regime_from_settings(json.loads(SETTINGS.read_text(encoding="utf-8")), "moderate_hard")
    assert settings.regime.caps == prod.caps
    assert settings.regime.case_cap_gpu_h == prod.case_cap_gpu_h
    assert not prod.limits, "the production lane has hole limits now: give the simulator's regime them too"


def test_every_scaffold_is_registered_once() -> None:
    doc = S.settings_doc()
    assert set(doc["scaffolds"]) == set(scaffold.SCAFFOLDS)
    bad = copy.deepcopy(doc)
    del bad["scaffolds"]["v26"]
    with pytest.raises(S.SimError, match="every scaffold is registered"):
        S.load_settings(bad)
    bad = copy.deepcopy(doc)
    bad["scaffolds"]["v26"]["override"] = {"why": "fine"}
    with pytest.raises(S.SimError, match="reason"):
        S.load_settings(bad)
    for to in ("v26", "v26 later"):  # itself, or a later one: the gate would compare it with itself
        bad = copy.deepcopy(doc)
        bad["scaffolds"]["v26"]["against"] = to.split()[0] if to == "v26" else None
        if to != "v26":
            bad["scaffolds"]["v25"]["against"] = "v26"
        with pytest.raises(S.SimError, match=r"earlier scaffold|baseline"):
            S.load_settings(bad)


def test_only_the_first_scaffolds_are_baselines(settings: S.Settings) -> None:
    """A scaffold without a predecessor is not gated: only v22 and v23 are (a new one is a reviewed change here)."""
    assert set(scaffold.SCAFFOLDS) - set(settings.against) == {"v22", "v23"}


@pytest.mark.parametrize("name", [n for n in scaffold.SCAFFOLDS if S.load_settings().against.get(n)])
def test_no_scaffold_is_clearly_worse_than_its_predecessor(
    name: str, runs: dict[str, S.Run], settings: S.Settings
) -> None:
    v = S.gate(runs[name], runs[settings.against[name]], settings)
    text = S.verdict_text(v, settings)
    if name in KNOWN_BAD:
        assert v.failed, f"{name} is known bad but passes its gate: {text}"
    assert v.passes, f"{name} fails its gate; an accepted loss needs an override in simulate.json: {text}"


def test_a_v24_style_regression_fails(runs: dict[str, S.Run], settings: S.Settings) -> None:
    """v24's budget code on top of v25 (round 1 boxed at 50 minutes, a continuation for the fix rounds) fails
    against v25 without an override."""
    v = S.gate(runs[V24_STYLE], runs["v25"], settings)
    assert v.failed and not dataclasses.replace(v, override=settings.overrides.get(V24_STYLE)).passes, S.verdict_text(
        v, settings
    )


def test_v24_fails_on_proofs_not_on_spending(runs: dict[str, S.Run], settings: S.Settings) -> None:
    """v24 spends less (its step box ends tries early), so its loss shows in proofs per leaf, and per GPU-h too."""
    v = S.gate(runs["v24"], runs["v23"], settings)
    assert v.p_drop["proofs_per_leaf"] > settings.prob
    assert v.ratio["proofs_per_gpu_h"][0] < 1 - settings.margin


def test_simulated_v23_matches_its_trials(runs: dict[str, S.Run]) -> None:
    rec = O.load().recorded()["v23"]
    c = S.calibration(runs["v23"], rec)
    assert c.inside(), S.calibration_text(c)


def test_the_runs_are_seeded(settings: S.Settings) -> None:
    small = dataclasses.replace(settings, leaves=6, draws=2)
    a = S.run(scaffold.load("v26"), small)
    b = S.run(scaffold.load("v26"), small)
    assert a == b
    c = S.run(scaffold.load("v26"), dataclasses.replace(small, seed=small.seed + 1))
    assert c != a


def test_a_draft_runs_as_written(settings: S.Settings) -> None:
    """A declaration that is not on disk runs with its own numbers, and the registered one is back after."""
    small = dataclasses.replace(settings, leaves=4, draws=1)
    d = copy.deepcopy(scaffold.declaration("v26"))
    d["first_outline_stop"] = None
    sc = scaffold.from_dict(d)
    with S.as_declared(sc):
        assert scaffold.load("v26").first_outline_stop is None
    assert scaffold.load("v26").first_outline_stop is not None
    S.run(sc, small)


def test_the_gate_rule(settings: S.Settings) -> None:
    def run(proofs: list[float], gpu: list[float]) -> S.Run:
        return S.Run(scaffold="new", leaves=20, proofs=tuple(proofs), gpu_h=tuple(gpu), ends={}, tasks=0)

    old = run([6.0] * 10, [40.0] * 10)
    same = S.gate(run([6.0] * 10, [40.0] * 10), old, settings)
    assert not same.failed and same.p_drop["proofs_per_gpu_h"] == 0
    worse = S.gate(run([5.0] * 10, [40.0] * 10), old, settings)  # 17 % fewer proofs in every draw
    assert worse.failed
    some = S.gate(run([5.0] * 5 + [6.0] * 5, [40.0] * 10), old, settings)  # in half the draws: not clearly worse
    assert not some.failed
    edge = S.gate(run([5.4] * 10, [40.0] * 10), old, settings)  # exactly 10 % fewer: the rule's "or more"
    assert edge.failed
    cheap = S.gate(run([6.0] * 10, [30.0] * 10), old, settings)
    assert not cheap.failed and cheap.ratio["proofs_per_gpu_h"][0] > 1
    v24 = dataclasses.replace(run([3.0] * 10, [40.0] * 10), scaffold="v24")
    assert S.gate(v24, dataclasses.replace(old, scaffold="v23"), settings).passes  # its override, against v23
    assert not S.gate(v24, dataclasses.replace(old, scaffold="v25"), settings).passes  # not against another


def test_the_model_holds_counts_only() -> None:
    """The committed model holds numbers and the fit's own words: no leaf, task or person."""
    raw = (ROOT / "src" / "prove2me_agent" / "runtime" / "data" / "outcome-model.json").read_text("utf-8")
    doc = json.loads(raw)
    O.from_doc(doc)

    def strings(x: object) -> list[str]:
        if isinstance(x, str):
            return [x]
        if isinstance(x, dict):
            d = cast(dict[str, object], x)
            return list(d) + [s for v in d.values() for s in strings(v)]
        if isinstance(x, list):
            return [s for v in cast(list[object], x) for s in strings(v)]
        return []

    for s in strings({k: v for k, v in doc.items() if k != "fit"}):
        assert len(s) <= 24 and "-p2m-" not in s and "/" not in s.replace("tools/", ""), s


def test_a_draw_keeps_the_uncertainty() -> None:
    m = O.load()
    a = O.draw(m, random.Random(1))
    b = O.draw(m, random.Random(2))
    assert a.step_r1 != b.step_r1
    assert O.draw(m, random.Random(1), mean=True) == O.draw(m, random.Random(2), mean=True)


def test_the_cli(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["simulate", "--scaffold", "v26", "--leaves", "4", "--draws", "2", "--strict"])
    out = capsys.readouterr().out
    assert "v26 against v25" in out and "proofs/20" in out
    assert rc in (0, 1)
