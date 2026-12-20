# SPDX-License-Identifier: Apache-2.0
"""Characterisation tests: replay trials 31 and 32's selections from their saved inputs (the state before the run,
the lookup cache as it stood, prove2me's recorded answers and the readers' recorded readings) and check that this
package reaches the decisions the recorded runs reached.

Trial 32 is replayed under the rule in force now (only an accepted or pending submission drops a leaf). Its recorded
lookups ran under the earlier rule (any submission drops a leaf) and skipped 12 candidates whose only submission was
one failed attempt; those 12 were read afterwards under the new rule. So here they are looked up to the end and read,
no candidate is skipped as submitted, and the usable leaves, lane and moderate-hard leaves are those of the final
recorded state.

What the replays must reach is summed up in tests/expected/<trial>.json. The long lists (eligible pool, lookup order,
candidates) are compared by their sha256; on a mismatch the test lists what entered, left, moved or changed, against
the full lists in the corpus's selection/expected-detail/. See tests/regression/README.md.
"""

# The tests compare a replay's decisions with recorded JSON of no fixed shape, so the checks on values of unknown
# type are off here. Every other strict rule holds.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownMemberType=false

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import recordings
from fakes import FakeClient
from recordings import trial as recording

from prove2me_agent.selection import screens
from prove2me_agent.selection.pipeline import Result, Run, skip_counts
from prove2me_agent.selection.readers import RecordedReader
from prove2me_agent.selection.settings import Settings, SettingsError
from prove2me_agent.selection.store import read_json

Replay = tuple[str, Result, Run, FakeClient, RecordedReader, dict[str, Any]]


@pytest.fixture(scope="module", params=recordings.TRIALS)
def replay(request: pytest.FixtureRequest) -> Replay:
    exp = recordings.expected(request.param)
    res, run, client, reader = recordings.replay(request.param, recording(request.param), exp["start"])
    return request.param, res, run, client, reader, exp


@pytest.fixture(scope="module")
def decisions(replay: Replay) -> dict[str, Any]:
    _, res, run, _, _, _ = replay
    return recordings.decisions(res, run)


@pytest.mark.parametrize("name", recordings.TRIALS)
def test_recorded_settings_lack_only_the_keys_added_since(name: str) -> None:
    # the conversion adds exactly the keys made required after the recording and gives the two lane sizes as the
    # trial's one size; it changes nothing else the recording holds
    recorded = read_json(recording(name) / "settings.json")
    missing = sorted(set(recordings.ADDED_SINCE_RECORDED) - set(recorded["selection"]))
    with pytest.raises(
        SettingsError, match=r"^selection/lane and lanes/moderate_hard/leaves: .* give selection/leaves"
    ):
        Settings.from_dict(recorded)  # two lane sizes: the selection does not run from them
    conv = recordings.converted(recorded)
    if missing:
        with pytest.raises(SettingsError, match=f"'{missing[0]}' is a required property"):
            Settings.from_dict({**conv, "selection": {k: v for k, v in conv["selection"].items() if k != missing[0]}})
    size = recordings.RECORDED_SIZE[recorded["trial"]]
    assert size <= recorded["selection"]["lane"] + recorded["lanes"]["moderate_hard"]["leaves"]
    added = {k: v for k, v in conv["selection"].items() if k not in recorded["selection"]}
    assert added == {"leaves": size} | {k: recordings.ADDED_SINCE_RECORDED[k] for k in missing}
    kept = {k: v for k, v in recorded["selection"].items() if k != "lane"}
    assert {k: conv["selection"][k] for k in kept} == kept and "lane" not in conv["selection"]
    mh = {k: v for k, v in recorded["lanes"]["moderate_hard"].items() if k != "leaves"}
    assert conv["lanes"] == {**recorded["lanes"], "moderate_hard": mh}
    assert {**conv, "selection": None, "lanes": None} == {**recorded, "selection": None, "lanes": None}


def same_digest(trial: str, key: str, dec: dict[str, Any], exp: dict[str, Any]) -> None:
    """The replay's `key` has the digest the summary names; else fail with what differs (from the corpus's detail)."""
    msg = recordings.mismatch(trial, key, dec, exp)
    if msg:
        pytest.fail(msg, pytrace=False)


def test_eligible_pool(replay: Replay, decisions: dict[str, Any]) -> None:
    trial, _, _, _, _, exp = replay
    same_digest(trial, "eligible", decisions, exp)  # its count: test_summary


def test_prescreen_and_order(replay: Replay, decisions: dict[str, Any]) -> None:
    trial, res, _, _, _, exp = replay
    same_digest(trial, "ranked", decisions, exp)
    assert res["ranking"]["prescreened"] == exp["prescreened"]


def test_lookups_end_on_rows_and_every_request_was_recorded(replay: Replay) -> None:
    _, res, _, client, _, _ = replay
    assert res["stopped"] == "rows"
    assert client.misses == []


def test_skips(replay: Replay) -> None:
    trial, res, _, _, _, exp = replay
    assert skip_counts(res["lookups"]) == exp["skips"]
    if trial == "t32":  # the rule change: the recorded run skipped 12 more as "submitted"
        assert exp["skips"] == {"closure": 27}
        assert exp["recorded_skips"] == {"closure": 27, "submitted": 12}


def test_candidates(replay: Replay, decisions: dict[str, Any]) -> None:
    trial, _, _, _, _, exp = replay
    same_digest(trial, "items", decisions, exp)


def test_summary(replay: Replay, decisions: dict[str, Any]) -> None:
    """The whole summary but its digests, exactly: a changed count or name shows as one line each."""
    trial, _, _, _, _, exp = replay
    got = recordings.summary(decisions)
    del got["digests"]
    want = {k: exp[k] for k in got}
    if got != want:
        pytest.fail(
            f"{trial}: the replay's summary differs from tests/expected/{trial}.json\n  "
            + "\n  ".join(recordings.diff_summary(got, want)),
            pytrace=False,
        )


def test_lane(replay: Replay) -> None:
    _, res, _, _, _, exp = replay
    assert [x["theorem_name"] for x in res["assign"]["default"]] == exp["lane"]
    assert len(res["usable"]) == exp["counts"]["usable"]


def test_moderate_hard(replay: Replay) -> None:
    _, res, _, _, _, exp = replay
    assert [x["theorem_name"] for x in res["moderate_hard"]] == exp["moderate_hard"]


def test_expected_counts_match_the_recorded_runs() -> None:
    """The recorded runs' own numbers, so neither a new corpus nor update-expected can drift unnoticed. Needs only
    the summaries in git, so it runs without the recordings too."""
    t31 = recordings.expected("t31")
    assert t31["counts"]["ranked"] == 607 and t31["counts"]["eligible"] == 2773
    # the leaves the recorded run took, in fill order: its two easy leaves, then the moderate ones in lookup order
    assert t31["lane"] == [
        "CatalyticLorenzRE.lemma_12",
        "ZSZLPCodes.lemma_D_2",
        "ColourCodeMWD.lemma_5",
        "OrderTrotter.lemma_1",
        "RightEntanglement.sec_2_3_confusability_graph",
        "ModularHypQEC.eq_S62",
        "BrandaoWitnessEnt.proposition_2",
        "CoupledLayerCodes.lemma_1",
    ]
    assert len(t31["moderate_hard"]) == 4 and len(t31["lane"]) + 4 == recordings.RECORDED_SIZE[31]
    t32 = recordings.expected("t32")
    assert t32["counts"]["ranked"] == 48 and t32["counts"]["eligible"] == 2462
    assert len(t32["moderate_hard"]) == 8 and len(t32["lane"]) + 8 == recordings.RECORDED_SIZE[32]
    for exp in (t31, t32):
        c = exp["counts"]
        assert c["read"] == sum(c["classes"].values()) and c["usable"] <= c["read"] <= c["candidates"]
        assert c["candidates"] <= c["looked_up"] <= c["ranked"] <= c["eligible"]
        assert set(exp["digests"]) == set(recordings.DIGESTED)


def test_a_digest_mismatch_names_what_changed() -> None:
    """The diff a digest mismatch prints: ids that entered, left or moved, candidates whose fields changed."""
    lines = recordings.diff_ids(["a", "c", "b", "e"], ["a", "b", "c", "d"], {"e": "E.thm"})
    assert lines[0] == "4 ids expected, 4 now: 1 entered, 1 left, 1 moved"
    assert "  e E.thm at 4" in lines and "  d was at 4" in lines
    assert lines[lines.index("moved (1):") + 1] in ("  b 2 -> 3", "  c 3 -> 2")

    def item(t: str, **kw: Any) -> dict[str, Any]:
        return {"theorem_id": t, "theorem_name": t.upper(), "class": None, "usable": False, **kw}

    want = [item(f"x{k}") for k in range(15)]
    got = [item(f"x{k}", **{"class": "easy", "usable": True}) for k in range(12)] + [item("y")]
    lines = recordings.diff_items(got, want, n=3)
    assert lines[0] == "15 candidates expected, 13 now: 1 entered, 3 left, 12 changed"
    assert lines[1] == "fields changed: class 12, usable 12"
    assert "changed (12, the first 3):" in lines
    assert "  x0 X0: class None -> 'easy'; usable False -> True" in lines
    assert "  y Y (class None, usable False)" in lines
    got = {"lane": ["A", "C"], "counts": {"read": 5, "classes": {"easy": 2}}}
    want = {"lane": ["A", "B"], "counts": {"read": 4, "classes": {"easy": 1}}}
    assert recordings.diff_summary(got, want) == [
        "lane: + C; - B",
        "counts.read: 4 -> 5",
        "counts.classes.easy: 1 -> 2",
    ]


def test_proposal_and_plans(replay: Replay) -> None:
    _trial, res, run, _, _, exp = replay
    from prove2me_agent.selection import proposal

    sel = proposal.selection_record(run.settings, res, {}, exp["start"], dry_run=True)
    assert [x["theorem_name"] for x in sel["leaves"]] == exp["lane"]
    assert all(x["leaf_id"] == "p2m-" + x["theorem_id"].replace("-", "")[:6] for x in sel["leaves"])
    plans = proposal.plans(run.settings, sel)
    lane = plans[f"t{run.settings.trial}.json"]
    assert lane["blocks"][0]["leaves"] == ["p2m-3ad60f"] and len(lane["blocks"][1]["leaves"]) == len(exp["lane"])
    assert lane["case_cap"] == {"gpu_h": run.settings.raw["lanes"]["default"]["case_cap_gpu_h"]}
    assert lane["blocks"][0]["case_cap"] == {"gpu_h": run.settings.raw["lanes"]["calibration"]["case_cap_gpu_h"]}
    mh = plans[f"t{run.settings.trial}-mh.json"]
    assert len(mh["blocks"][0]["leaves"]) == len(exp["moderate_hard"])
    from prove2me_agent.runtime.post import plan as post_plan

    for name, p in plans.items():  # the poster reads what the selection writes
        assert post_plan.errors(json.loads(json.dumps(p))) == [], name
    assert "dry run" in proposal.markdown(sel)


def test_cli_dry_run_writes_the_proposal(replay: Replay, tmp_path: Path) -> None:
    _, res, run, _, _, exp = replay
    from prove2me_agent.selection import cli
    from prove2me_agent.selection.store import write_json

    out = {k: res[k] for k in ("stopped", "ranking", "ranked", "lookups", "requests", "assign", "moderate_hard")}
    out["items"] = [cli.slim(x) for x in res["items"]]
    out["usable"] = [x["theorem_id"] for x in res["usable"]]
    write_json(tmp_path / "result.json.gz", out, indent=None)
    fixture = recording(f"t{run.settings.trial}")
    assert (
        cli.main(
            [
                "write",
                "--settings",
                str(recordings.settings_file(fixture, tmp_path / "settings")),
                "--run",
                str(tmp_path),
                "--state",
                str(fixture),
                "--dry-run",
            ]
        )
        == 0
    )
    sel = read_json(tmp_path / "dry-run" / "selection.json")
    assert [x["theorem_name"] for x in sel["moderate_hard"]] == exp["moderate_hard"]
    assert (tmp_path / "dry-run" / "proposal.md").exists()
    assert (tmp_path / "dry-run" / "plans" / f"t{run.settings.trial}.json").exists()


def test_prerank_matches_the_recorded_pool() -> None:
    """The pre-rank of every candidate with its full text in trial 31's pool, as the research code computed it."""
    pool = read_json(recording("t31") / "pool.json.gz")
    full = [r for r in pool if "formal_statement" in r]
    assert len(full) > 500
    assert [screens.prerank(r) for r in full] == [r["prerank"] for r in full]


def test_with_no_lane_leaf_the_calibration_leaf_is_the_campaigns_part(replay: Replay) -> None:
    """Moderate-hard as the whole trial: its plan is the campaign's main one and the calibration plan its part, so the
    label reads "<mh scaffold> (calibration leaf: <default scaffold>)" whichever plan is posted first."""
    _trial, res, run, _, _, exp = replay
    from prove2me_agent.runtime.post import campaign
    from prove2me_agent.selection import proposal

    sel = proposal.selection_record(run.settings, res, {}, exp["start"], dry_run=True)
    if not sel["moderate_hard"]:
        pytest.skip("this recording has no moderate-hard leaf")
    plans = proposal.plans(run.settings, {**sel, "leaves": []})
    n, lanes = run.settings.trial, run.settings.raw["lanes"]
    cal, mh = plans[f"t{n}.json"], plans[f"t{n}-mh.json"]
    assert cal["campaign_part"] == "calibration leaf" and "campaign_part" not in mh
    assert mh["text"].startswith(f"Trial {n} runs scaffold {lanes['moderate_hard']['scaffold']}")
    for order in ((mh, cal), (cal, mh)):
        parts: list[tuple[str, str, str]] = []
        main = main_text = None
        for p in order:
            part = p.get("campaign_part")
            if part is None:
                main, main_text = p["scaffold"], p["text"]
            else:
                parts = [*parts, (part, p["scaffold"], p["text"])]
        label, _ = campaign.compose(main, main_text, parts)
        assert label == f"{lanes['moderate_hard']['scaffold']} (calibration leaf: {lanes['default']['scaffold']})"
    with_lane = proposal.plans(run.settings, sel)
    if sel["leaves"]:  # a lane leaf keeps the old shape: the default lane is the trial, moderate-hard its part
        assert "campaign_part" not in with_lane[f"t{n}.json"]
        assert with_lane[f"t{n}-mh.json"]["campaign_part"] == lanes["moderate_hard"]["campaign_part"]
