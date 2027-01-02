# SPDX-License-Identifier: Apache-2.0
"""Either-model (runtime/model_pick.py): a task with no model runs on the role chosen once, at its first start, when
the runner lists interchangeable roles; the default is unchanged."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, cast

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

from aisathome_harness import slotgate as SG
from test_runtime_task import ENV, NOLOG, PINS, FakeStages, spec_of

from prove2me_agent.runtime import config
from prove2me_agent.runtime import model_pick as MP
from prove2me_agent.runtime import release as R
from prove2me_agent.runtime import store as S
from prove2me_agent.runtime import task as TK
from prove2me_agent.runtime import worker as W
from prove2me_agent.runtime.holes import tasks as HT

Json = dict[str, Any]
EITHER = {**ENV, "P2M_MODEL": "agent", "P2M_MODEL_EITHER": "agent,agent-muse"}
TID = "t90-p2m-0a1b2c-s1"


class Stats:
    """The gateway's /v1/stats as the child's queue reads it; counts each read."""

    def __init__(self, slots: Json | None) -> None:
        self.slots, self.reads = slots, 0

    def stats(self) -> Json:
        self.reads += 1
        return {"model_slots": self.slots} if self.slots is not None else {}


class Seen(FakeStages):
    """Records the model every call named and the spec the rounds ran with."""

    def __init__(self, **a: Any) -> None:
        super().__init__(**a)
        self.models: list[str] = []
        self.specs: list[Json] = []

    def wait_for_gateway(self, ep: TK.Endpoint) -> None:
        self.models.append(ep.model)

    def run_rounds(self, spec: Any, lf: Json, raw: Path, ep: TK.Endpoint, room: Any, log: Any) -> Json:
        self.specs.append(dict(spec))
        (raw / "rounds.json").write_text(json.dumps({"rounds": [{"round": 1}]}))
        return super().run_rounds(spec, lf, raw, ep, room, log)


@pytest.fixture(autouse=True)
def no_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    def engine_build(*_a: object, **_k: object) -> dict[str, str]:
        return {"system_fingerprint": "b1", "model": "deep"}

    monkeypatch.setattr(R, "engine_build", engine_build)


def child(tmp_path: Path, env: dict[str, str], stages: Any, slots: Json | None, work: str = "work") -> TK.Child:
    c = TK.Child(env, tmp_path / work, S.DirStore(tmp_path / "store"), stages, log=NOLOG, queue=None)
    c.queue = cast(Any, Stats(slots))
    return c


def raw_of(tmp_path: Path, work: str = "work") -> Path:
    return tmp_path / work / "raw" / "2030-01-02" / TID


MUSE_FREE = {"agent": {"slots": 4, "busy": 4}, "agent-muse": {"slots": 3, "busy": 1}}
AGENT_FREE = {"agent": {"slots": 4, "busy": 1}, "agent-muse": {"slots": 3, "busy": 3}}


def test_off_by_default_runs_p2m_model_and_writes_nothing(tmp_path: Path) -> None:
    stages = Seen()
    c = child(tmp_path, {**ENV, "P2M_MODEL": "agent"}, stages, MUSE_FREE)
    res = TK.run_task(c, spec_of(v5={"role": "skeleton", "gen": 1}))
    assert stages.models == ["agent"] and "model" not in stages.specs[0]
    assert not (raw_of(tmp_path) / MP.FILE).exists()
    assert "model_chosen" not in res["score"]["provenance"] and res["score"]["provenance"]["model"] == "agent"
    assert cast(Any, c.queue).reads == 2  # the slot log's start and end only: no choice was made


def test_a_spec_model_wins_over_the_setting(tmp_path: Path) -> None:
    stages = Seen()
    c = child(tmp_path, {**EITHER, "P2M_RELEASE_ID": "rel-abc"}, stages, MUSE_FREE)
    pins = {**PINS, "spec": 3}
    TK.run_task(c, spec_of(v=3, release="rel-abc", model="bench-x", pins=pins, v5={"role": "skeleton", "gen": 1}))
    assert stages.models == ["bench-x"] and not (raw_of(tmp_path) / MP.FILE).exists()


@pytest.mark.parametrize(("slots", "want"), [(MUSE_FREE, "agent-muse"), (AGENT_FREE, "agent"), (None, "agent")])
def test_the_role_with_most_free_slots_is_chosen_and_recorded(tmp_path: Path, slots: Json | None, want: str) -> None:
    stages = Seen()
    res = TK.run_task(child(tmp_path, EITHER, stages, slots), spec_of(v5={"role": "skeleton", "gen": 1}))
    assert stages.models == [want]
    assert stages.specs[0]["model"] == want and stages.specs[0]["model_chosen"] is True
    rec = json.loads((raw_of(tmp_path) / MP.FILE).read_text())
    assert rec["role"] == want and rec["roles"] == ["agent", "agent-muse"] and rec["task"] == TID
    assert rec["runs"][0]["role"] == want and rec["runs"][0]["served"] == "deep"  # the engine's answer
    assert [(r["round"], r["role"], r.get("last")) for r in rec["rounds"]] == [(1, want, None), (1, want, True)]
    prov = res["score"]["provenance"]
    assert prov["model"] == want and prov["model_chosen"] is True
    stored = json.loads(S.DirStore(tmp_path / "store").get(MP.store_key("t90", TID)))
    assert stored["role"] == want


def test_a_resume_keeps_the_role_though_the_slots_changed(tmp_path: Path) -> None:
    sk: Json = {"role": "skeleton", "gen": 1}
    TK.run_task(child(tmp_path, EITHER, Seen(), MUSE_FREE), spec_of(v5=sk))
    again = Seen()
    c = child(tmp_path, EITHER, again, AGENT_FREE)
    TK.run_task(c, spec_of(v5=sk))
    assert again.models == ["agent-muse"]
    assert cast(Any, c.queue).reads == 2  # no stats read for a choice: only the slot log's
    rec = json.loads((raw_of(tmp_path) / MP.FILE).read_text())
    assert [r["role"] for r in rec["runs"]] == ["agent-muse", "agent-muse"]


def test_another_runner_reads_the_stored_choice(tmp_path: Path) -> None:
    """Given back before any checkpoint reached this host: the store's write-once record holds the role."""
    sk: Json = {"role": "skeleton", "gen": 1}
    raw = raw_of(tmp_path, "w1")
    MP.pick(
        ("agent", "agent-muse"),
        raw,
        "t90",
        TID,
        lambda: {"model_slots": MUSE_FREE},
        S.DirStore(tmp_path / "store"),
        NOLOG,
    )
    other = Seen()
    TK.run_task(child(tmp_path, EITHER, other, AGENT_FREE, work="w2"), spec_of(v5=sk))
    assert other.models == ["agent-muse"]


def test_of_two_writers_the_first_stands(tmp_path: Path) -> None:
    st = S.DirStore(tmp_path / "store")
    listed = ("agent", "agent-muse")
    st.put_new(MP.store_key("t90", TID), json.dumps({"role": "agent-muse"}).encode())  # the other runner won
    got = MP.pick(listed, tmp_path / "raw", "t90", TID, lambda: {"model_slots": AGENT_FREE}, _Racing(st), NOLOG)
    assert got == "agent-muse" and MP.read_local(tmp_path / "raw") == {"role": "agent-muse", "runs": [], "rounds": []}


class _Racing:
    """A store whose first read misses (the other writer's put lands between the read and ours)."""

    def __init__(self, st: S.DirStore) -> None:
        self.st, self.first = st, True

    def get_or_none(self, key: str) -> bytes | None:
        if self.first:
            self.first = False
            return None
        return self.st.get_or_none(key)

    def put_new(self, key: str, data: bytes) -> bool:
        return self.st.put_new(key, data)


def test_children_inherit_the_role_and_their_labels_match(tmp_path: Path) -> None:
    from prove2me_agent.runtime import gateway as G

    run = MP.with_role(spec_of(v5={"role": "skeleton", "gen": 1}), "agent-muse")
    kid = HT.child_spec(cast(Any, run), "hole", "t90-p2m-0a1b2c-s1-h1", key="k", gen=1)
    assert kid["model"] == "agent-muse" and kid["model_chosen"] is True
    assert G.labels(cast(Any, kid))["model"] == "agent-muse"
    assert W.label_misses({"spec": kid, "labels": G.labels(cast(Any, kid))}) == []
    # a child that names its role is run on it, never chosen again
    stages = Seen()
    kid.update(task="t90-p2m-0a1b2c-s1-h1", date="2030-01-02", worker="w-1")
    TK.run_task(child(tmp_path, EITHER, stages, AGENT_FREE), cast(Any, kid))
    assert stages.models == ["agent-muse"]


def test_the_setting_is_checked() -> None:
    assert MP.roles({}) == () and config.TUNING[MP.VAR] == ""
    assert MP.roles({MP.VAR: " agent , agent-muse,agent "}) == ("agent", "agent-muse")
    with pytest.raises(config.ConfigError, match="two or more"):
        MP.roles({MP.VAR: "agent"})
    with pytest.raises(config.ConfigError, match="not a role name"):
        MP.roles({MP.VAR: "agent,Bad Role"})
    with pytest.raises(config.ConfigError, match="not a role name"):
        MP.roles({MP.VAR: "agent,sk-research"})  # the gateway refuses it as a public label


def test_free_slots_and_choice_on_odd_stats() -> None:
    assert MP.free_slots({"model_slots": {"a": {"slots": 2, "busy": "x"}, "b": 3}}) == {}
    assert MP.free_slots([]) is None

    def boom() -> object:
        raise OSError("down")

    assert MP.choose(("a", "b"), boom) == ("a", None)
    tie = {"model_slots": {"a": {"slots": 1, "busy": 0}, "b": {"slots": 1, "busy": 0}}}
    assert MP.choose(("b", "a"), lambda: tie)[0] == "b"  # a tie: the first listed


def test_the_harness_count_is_used_when_it_has_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """A harness with `slotgate.free_roles` ranks the roles; one without it, the stats are read here."""
    seen: list[list[str]] = []

    def free_roles(st: object, roles: list[str], only_free: bool = True) -> list[tuple[str, int]]:
        seen.append(roles)
        return [("agent", 9), ("agent-muse", 0)]

    monkeypatch.setattr(SG, "free_roles", free_roles, raising=False)
    assert MP.choose(("agent", "agent-muse"), lambda: {"model_slots": MUSE_FREE}) == (
        "agent",
        {"agent": 9, "agent-muse": 0},
    )
    assert seen == [["agent", "agent-muse"]]
    monkeypatch.delattr(SG, "free_roles")
    assert MP.choose(("agent", "agent-muse"), lambda: {"model_slots": MUSE_FREE})[0] == "agent-muse"


def test_the_gate_gets_the_pool_only_from_a_harness_that_takes_it(monkeypatch: pytest.MonkeyPatch) -> None:
    got: list[dict[str, Any]] = []

    class Gate:
        def __init__(self, *a: Any, default_model: str | None = None, any_models: list[str] | None = None, **k: Any):
            got.append({"default_model": default_model, "any_models": any_models})

    class Old:
        def __init__(self, *a: Any, default_model: str | None = None, **k: Any):
            got.append({"default_model": default_model})

    wc = config.worker({}, "h")
    for cls in (Gate, Old):
        monkeypatch.setattr(SG, "SlotGate", cls)
        W.slot_gate(
            cast(Any, Stats(None)),
            wc,
            "w",
            [],
            Path("/x"),
            None,
            default_model="agent",
            any_models=("agent", "agent-muse"),
        )
    assert got == [{"default_model": "agent", "any_models": ["agent", "agent-muse"]}, {"default_model": "agent"}]


def test_a_runner_without_the_setting_keeps_a_chosen_role(tmp_path: Path) -> None:
    sk: Json = {"role": "skeleton", "gen": 1}
    TK.run_task(child(tmp_path, EITHER, Seen(), MUSE_FREE, work="w1"), spec_of(v5=sk))
    plain = Seen()
    TK.run_task(child(tmp_path, {**ENV, "P2M_MODEL": "agent"}, plain, AGENT_FREE, work="w2"), spec_of(v5=sk))
    assert plain.models == ["agent-muse"] and plain.specs[0]["model_chosen"] is True


class _Broken:
    def __init__(self, get: bool, put: bool | None) -> None:
        self.get, self.put = get, put

    def get_or_none(self, key: str) -> bytes | None:
        if not self.get:
            raise OSError("store down")
        return None

    def put_new(self, key: str, data: bytes) -> bool:
        if self.put is None:
            raise OSError("store down")
        return self.put


@pytest.mark.parametrize(
    ("get", "put", "says"),
    [(False, True, "not read"), (True, None, "not written"), (True, False, "not readable")],
)
def test_a_store_that_cannot_keep_the_choice_gives_the_task_back(
    tmp_path: Path, get: bool, put: bool | None, says: str
) -> None:
    c = child(tmp_path, EITHER, Seen(), MUSE_FREE)
    c.store = cast(Any, _Broken(get, put))
    with pytest.raises(TK.GiveBack, match=says):
        TK.pick_model(c, spec_of(v5={"role": "skeleton", "gen": 1}))
    assert not (raw_of(tmp_path) / MP.FILE).exists()


def test_a_round_one_retry_keeps_the_choice() -> None:
    from prove2me_agent.runtime import runner

    assert MP.FILE in runner.KEEP_ON_RETRY
