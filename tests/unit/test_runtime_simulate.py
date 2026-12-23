# SPDX-License-Identifier: Apache-2.0
"""The outcome simulator's gate (`runtime/simulate.py`, `p2m-runtime simulate`): every registered scaffold with a
predecessor is simulated on moderate-hard leaves with the production caps and the fitted outcome model, through the
runtime's own decisions and budget code, and must not be clearly worse than its predecessor (data/simulate.json's
rule). A verdict that fails stands only with a reasoned override; a draft that takes funding away (`REGRESSION`) must
fail on its own numbers.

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
REGRESSION = "v27 without the extension and the second try's A/B"


def regression() -> dict[str, Any]:
    """v27 without the targeted extension and with v22's blank second try: a new scaffold that takes funding and
    rounds away from the steps that would prove."""
    d = copy.deepcopy(scaffold.declaration(scaffold.name("v27")))
    d["extension"] = None
    d["second_try"] = scaffold.declaration(scaffold.name("v22"))["second_try"]
    return d


@pytest.fixture(scope="session")
def settings() -> S.Settings:
    return S.load_settings()


@pytest.fixture(scope="session")
def runs(settings: S.Settings) -> dict[str, S.Run]:
    want = set(settings.against) | set(settings.against.values())
    decls: dict[str, dict[str, Any]] = {n: scaffold.declaration(n) for n in scaffold.SCAFFOLDS if n in want}
    decls[REGRESSION] = regression()
    return S.runs(decls, settings, workers=min(len(decls), os.cpu_count() or 1))


def test_the_settings_are_the_production_lane(settings: S.Settings) -> None:
    prod = BT.regime_from_settings(json.loads(SETTINGS.read_text(encoding="utf-8")), "moderate_hard")
    assert settings.regime.caps == prod.caps
    assert settings.regime.case_cap_gpu_h == prod.case_cap_gpu_h
    assert not prod.limits, "the production lane has hole limits now: give the simulator's regime them too"


def test_each_scaffold_is_gated_against_its_base(settings: S.Settings) -> None:
    """No scaffold is listed in simulate.json: each one's predecessor is its file's base, and one written against the
    root is a baseline with its reason."""
    assert settings.against == {n: b for n in scaffold.SCAFFOLDS if (b := scaffold.base_of(n)) is not None}
    doc = S.settings_doc()
    assert "scaffolds" not in doc and set(doc["baselines"]) == {"v22"}
    bad = copy.deepcopy(doc)
    del bad["baselines"]["v22"]
    with pytest.raises(S.SimError, match="written against the root, so it needs its reason"):
        S.load_settings(bad)
    bad = copy.deepcopy(doc)
    bad["baselines"]["v28"] = bad["baselines"]["v22"]
    with pytest.raises(S.SimError, match=r"baselines \['v28'\] are no scaffold written against the root"):
        S.load_settings(bad)
    for ov in ({"v28": {"why": "fine"}}, {"v99": doc["baselines"]["v22"]}):
        bad = copy.deepcopy(doc)
        bad["overrides"] = ov
        with pytest.raises(S.SimError, match="needs a running scaffold and its reason"):
            S.load_settings(bad)


def test_only_the_first_scaffolds_are_baselines(settings: S.Settings) -> None:
    """A scaffold without a predecessor is not gated: only v22 is (a new one is a reviewed change here)."""
    assert set(scaffold.SCAFFOLDS) - set(settings.against) == {"v22"}


@pytest.mark.parametrize("name", [n for n in scaffold.SCAFFOLDS if S.load_settings().against.get(n)])
def test_no_scaffold_is_clearly_worse_than_its_predecessor(
    name: str, runs: dict[str, S.Run], settings: S.Settings
) -> None:
    v = S.gate(runs[name], runs[settings.against[name]], settings)
    text = S.verdict_text(v, settings)
    assert v.passes, f"{name} fails its gate; an accepted loss needs an override in simulate.json: {text}"


def test_a_regression_fails(runs: dict[str, S.Run], settings: S.Settings) -> None:
    """A draft that drops the extension and the A/B second try fails against v27 without an override, on proofs per
    leaf and per GPU-h alike."""
    v = S.gate(runs[REGRESSION], runs["v27"], settings)
    assert v.failed and not dataclasses.replace(v, override=settings.overrides.get(REGRESSION)).passes, S.verdict_text(
        v, settings
    )
    assert v.p_drop["proofs_per_leaf"] > settings.prob


def test_simulated_v22_matches_its_trials(runs: dict[str, S.Run]) -> None:
    rec = O.load().recorded()["v22"]
    c = S.calibration(runs["v22"], rec)
    assert c.inside(), S.calibration_text(c)


def test_the_runs_are_seeded(settings: S.Settings) -> None:
    small = dataclasses.replace(settings, leaves=6, draws=2)
    a = S.run(scaffold.load("v27"), small)
    b = S.run(scaffold.load("v27"), small)
    assert a == b
    c = S.run(scaffold.load("v27"), dataclasses.replace(small, seed=small.seed + 1))
    assert c != a


def test_a_draft_runs_as_written(settings: S.Settings) -> None:
    """A declaration that is not on disk runs with its own numbers, and the registered one is back after."""
    small = dataclasses.replace(settings, leaves=4, draws=1)
    d = copy.deepcopy(scaffold.declaration(scaffold.name("v27")))
    d["first_outline_stop"] = None
    sc = scaffold.from_dict(d)
    with S.as_declared(sc):
        assert scaffold.load("v27").first_outline_stop is None
    assert scaffold.load("v27").first_outline_stop is not None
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
    known = dataclasses.replace(settings, against={**settings.against, "new": "v27"}, overrides={"new": "accepted"})
    bad = dataclasses.replace(run([3.0] * 10, [40.0] * 10), scaffold="new")
    assert S.gate(bad, dataclasses.replace(old, scaffold="v27"), known).passes  # its override, against v27
    assert not S.gate(bad, dataclasses.replace(old, scaffold="v28"), known).passes  # not against another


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
    rc = cli.main(["simulate", "--scaffold", "v28", "--leaves", "4", "--draws", "2", "--strict"])
    out = capsys.readouterr().out
    assert "v28 against v27" in out and "proofs/20" in out
    assert rc in (0, 1)
