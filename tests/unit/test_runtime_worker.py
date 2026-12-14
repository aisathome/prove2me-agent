# SPDX-License-Identifier: Apache-2.0
"""The worker (runtime/worker.py), the worker's configuration and the release record, with fakes: no gateway, no
child process, no network."""

from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path
from typing import Any, cast

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

import research_v22 as T
from aisathome_harness import checkpoint as K
from aisathome_harness import slotgate as SG
from aisathome_harness import worker as HW

from prove2me_agent.runtime import config
from prove2me_agent.runtime import release as R
from prove2me_agent.runtime import worker as W


def NOLOG(_m: object) -> None:
    """A log that drops what it is given."""


PINS = {"scaffold": "v22", "kind": "p2m-v17", "spec": 2, "harness_min": "0.4.1"}
TABLE = {
    "format": 1,
    "lanes": [
        {"name": "v17", "image": "img/p2m:v17", "statement_index": "/idx/a/index.sqlite", "claim_kinds": "p2m-v17"}
    ],
}


class FakeClient:
    """The queue as the worker calls it: what it was asked, and fixed answers."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.fail_answer: Any = (200, {"state": "queued"})

    def claim(self, *a: Any, **k: Any) -> tuple[int, Any]:
        self.calls.append(("claim", a, k))
        return 204, None

    def fail(self, *a: Any, **k: Any) -> tuple[int, Any]:
        self.calls.append(("fail", a, k))
        if isinstance(self.fail_answer, BaseException):
            raise self.fail_answer
        return self.fail_answer

    def stats(self) -> dict[str, Any]:
        return {"nodes": {"slots": 1, "online": 1}}

    def list(self, *a: Any, **k: Any) -> tuple[int, Any]:
        return 200, {"tasks": []}


class Clock:
    def __init__(self) -> None:
        self.t = 1_900_000_000.0

    def time(self) -> float:
        return self.t

    def monotonic(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


def lanes(tmp_path: Path) -> W.LaneTable:
    f = tmp_path / "lanes.json"
    f.write_text(json.dumps(TABLE))
    return W.read_lane_table(f, tmp_path, log=NOLOG)


def worker(tmp_path: Path, submit: bool = False, store: Any = None, **kw: Any) -> tuple[W.Worker, FakeClient]:
    c = FakeClient()
    extra: dict[str, Any] = {"clock": Clock(), **kw}
    w = W.Worker(
        c,
        "w-1",
        tmp_path / "state",
        work=tmp_path / "work",
        child=["true"],
        submit=submit,
        lanes=None if submit else lanes(tmp_path),
        store=store,
        harness_version="0.4.2",
        log=NOLOG,
        **extra,
    )
    return w, c


def spec_of(**kw: Any) -> dict[str, Any]:
    return {"v": 2, "leaf": "N01", "trial": "t90", "scaffold": "v22", "pins": PINS, **kw}


def test_spec_of(tmp_path: Path) -> None:
    st = K.DirStore(tmp_path / "s")
    w, _c = worker(tmp_path, store=st)
    spec = w.spec_of({"id": "t90-a", "kind": "p2m-v17", "spec": spec_of()})
    assert spec["task"] == "t90-a" and spec["date"] == "2030-03-17"
    assert w.claimed_kind == {"t90-a": "p2m-v17"}
    st.put("ckpt/t90/t90-b/latest.json", json.dumps({"date": "2030-01-01"}).encode())
    assert w.spec_of({"id": "t90-b", "spec": spec_of()})["date"] == "2030-01-01"  # the checkpoint's date wins
    for bad, why in (
        ({"v": 1, "leaf": "N01"}, "spec version"),
        (spec_of(role="submit"), "submit task for a model worker"),
    ):
        with pytest.raises(HW.Refuse, match=why):
            w.spec_of({"id": "x", "spec": bad})
    ws, _ = worker(tmp_path / "s2", submit=True)
    with pytest.raises(HW.Refuse, match="model task for the submit worker"):
        ws.spec_of({"id": "x", "spec": spec_of()})


def test_start_skips_what_this_release_cannot_run(tmp_path: Path) -> None:
    w, c = worker(tmp_path)
    w.start({"id": "t1", "spec": spec_of(pins={**PINS, "kind": "p2m-v9"})}, "l1")
    w.start({"id": "t2", "spec": spec_of(selection="s-gone", leaf="N01")}, "l2")
    w.start({"id": "t3", "spec": spec_of(bundle="sha256-" + "0" * 64, selection="b-sel")}, "l3")
    fails = [x for x in c.calls if x[0] == "fail"]
    assert [f[1][0] for f in fails] == ["t1", "t2", "t3"]
    assert all(f[2]["requeue"] is True for f in fails)
    assert "pins name scaffold" in fails[0][1][3] and "selection s-gone" in fails[1][1][3]
    assert "no store configured" in fails[2][1][3]
    assert w.backoff_until == w.clock.time() + W.SKIP_BUNDLE_S
    c.fail_answer = (200, {"state": "failed"})
    w.start({"id": "t4", "spec": spec_of(pins={**PINS, "spec": 3})}, "l4")
    c.fail_answer = OSError("down")
    w.start({"id": "t5", "spec": spec_of(pins={**PINS, "spec": 3})}, "l5")


def test_bundle_fetched_from_the_store(tmp_path: Path) -> None:
    t = T.tars()
    st = K.DirStore(tmp_path / "s")
    st.put(f"env/trial/{T.bid_of(t['good'])}/bundle.tar", t["good"])
    w, _c = worker(tmp_path, store=st)
    assert w.ensure_bundle({"selection": "b-sel", "bundle": T.bid_of(t["good"])}) is None
    assert (w.raw / "b-sel" / "selection.json").exists()
    assert "BundleError" in (w.ensure_bundle({"selection": "b-sel", "bundle": 5}) or "") or w.ensure_bundle(
        {"selection": "b-sel", "bundle": 5}
    )


def test_submit_worker_backs_off_and_reconciles(tmp_path: Path) -> None:
    started: list[list[str]] = []

    class Proc:
        def __init__(self, done: bool) -> None:
            self.done = done

        def poll(self) -> int | None:
            return 0 if self.done else None

    def popen(cmd: list[str], **_k: Any) -> Proc:
        started.append(cmd)
        return Proc(done=len(started) > 1)

    clock = Clock()
    w, c = worker(tmp_path, submit=True, reconcile=["reconcile"], reconcile_every_s=3600, popen=popen, clock=clock)
    assert w.kinds == ["p2m-submit"] and w.lanes is None
    w.backoff_until = w.clock.time() + 10
    assert w.c.claim("w-1") == (204, None) and c.calls == []
    w.backoff_until = 0
    assert w.c.claim("w-1") == (204, None) and c.calls[0][0] == "claim"
    assert w.maybe_reconcile() is True
    assert w.maybe_reconcile() is False  # still running
    w.reconcile_proc = cast(Any, Proc(done=True))
    assert w.maybe_reconcile() is False  # within the hour
    clock.sleep(3600)
    assert w.maybe_reconcile() is True and len(started) == 2

    def broken(*_a: Any, **_k: Any) -> Any:
        raise OSError("no fork")

    w.popen = broken
    clock.sleep(3600)
    assert w.maybe_reconcile() is False
    w.reconcile_every_s = 0
    assert w.maybe_reconcile() is False


def test_lane_env_for_the_children(tmp_path: Path) -> None:
    seen: list[dict[str, str] | None] = []

    def run(*_a: Any, **k: Any) -> subprocess.CompletedProcess[bytes]:
        seen.append(k.get("env"))
        return subprocess.CompletedProcess([], 0)

    w, _c = worker(tmp_path, run=run)
    w.claimed_kind["t1"] = "p2m-v17"
    env = w.task_env({"task": "t1", "spec": {}})
    assert env is not None and env["P2M_LANE"] == "v17" and env["P2M_IMAGE"] == "img/p2m:v17"
    with w._lane(env):  # pyright: ignore[reportPrivateUsage] - the lane's environment is what is tested
        w.run(["x"])
    w.run(["y"])
    assert seen[0] is not None and seen[0]["P2M_STATEMENT_INDEX"] == "/idx/a/index.sqlite" and seen[1] is None
    assert w.task_env({"task": "t2", "spec": {"pins": {"kind": "p2m-zz"}}}) is None
    with w._lane(None):  # pyright: ignore[reportPrivateUsage] - the lane's environment is what is tested
        pass
    ws, _ = worker(tmp_path / "s", submit=True)
    assert ws.task_env({"task": "t1"}) is None
    with pytest.raises(ValueError, match="lane table"):
        W.Worker(FakeClient(), "w", tmp_path, work=tmp_path, child=[], submit=False, lanes=None, store=None)


def test_task_dates_slots_and_warm(tmp_path: Path) -> None:
    assert W.task_date("t1", tmp_path, clock=lambda: 0) == "1970-01-01"
    assert W.task_date("t1", tmp_path, clock=lambda: 1e9) == "1970-01-01"  # fixed by the first claim
    W.set_task_date("t1", "2030-01-01", tmp_path)
    assert W.task_date("t1", tmp_path) == "2030-01-01"
    d = tmp_path / "state" / "slots"
    d.mkdir(parents=True)
    for i in (1, 2, 3, 9):
        (d / f"slot.{i}").write_text("")
    assert W.prune_slots(tmp_path / "state", None) == []
    assert W.prune_slots(tmp_path / "state", 2, log=NOLOG) == ["slot.3", "slot.9"]
    stop = threading.Event()
    n: list[int] = []

    def warm() -> None:
        n.append(1)
        if len(n) == 2:
            stop.set()
        raise RuntimeError("cold")

    logs: list[str] = []
    W.warm_loop(stop, 0.001, warm, log=logs.append)
    assert len(n) == 2 and "cold" in logs[0]


# the submit part of the configuration (the key's and the submit switch's SSM names)
SWITCH = {"P2M_SUBMIT_KEY_SSM": "/k", "P2M_SUBMIT_STATUS_SSM": "/s/status", "P2M_SUBMIT_AGREEMENT_SSM": "/s/agreement"}
ENV_BASE = {
    "P2M_GATEWAY": "https://gateway.invalid",
    "P2M_QUEUE_PROJECT": "prove2me",
    "P2M_QUEUE_KEY": "/nonexistent/queue.key",
    "P2M_MODEL_KEY": "/nonexistent/model.key",
    "P2M_BASE_URL": "https://gateway.invalid/v1",
    "P2M_MODEL": "deep",
    "P2M_IMAGE": "img:1",
    "P2M_ELAN_HOME": "/e",
    "P2M_STATEMENT_INDEX": "/i/x/index.sqlite",
}


def test_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AISATHOME_HARNESS_STATE", str(tmp_path / "hstate"))
    f = tmp_path / "lanes.json"
    f.write_text(json.dumps(TABLE))
    env = {
        **ENV_BASE,
        "P2M_WORK": str(tmp_path / "work"),
        "P2M_LANE_TABLE": str(f),
        "P2M_S3_DIR": str(tmp_path / "s3"),
        "P2M_WORKERS_PER_SLOT": "2",
        "P2M_WARM_EVERY_S": "3600",
    }
    w = W.build(env, submit=False, log=NOLOG, warm=lambda: None)
    assert w.kinds == ["p2m-v17"] and isinstance(w.gate, SG.SlotGate) and isinstance(w.store, K.DirStore)
    assert w.reconcile_cmd is not None and w.reconcile_cmd[-1] == "reconcile"
    with pytest.raises(config.ConfigError, match="submit configuration"):
        W.build(env, submit=True, log=NOLOG)
    ws = W.build({**env, **SWITCH}, submit=True, log=NOLOG)
    assert ws.kinds == ["p2m-submit"] and ws.gate is None
    # the submit worker starts without the model worker's lanes (no lane table, no statement index)
    bare = {k: v for k, v in env.items() if k not in ("P2M_LANE_TABLE", "P2M_STATEMENT_INDEX")}
    wb = W.build({**bare, **SWITCH}, submit=True, log=NOLOG)
    assert wb.kinds == ["p2m-submit"] and wb.lanes is None
    with pytest.raises(config.ConfigError, match="P2M_STATEMENT_INDEX, P2M_LANE_TABLE"):
        W.build(bare, submit=False, log=NOLOG)
    # `worker --submit` on instance 1 is not the model worker <host>-1: its own name, state folder and held tasks
    assert ws.name.endswith("-submit") and ws.name != w.name and ws.state != w.state
    f.write_text("{}")
    with pytest.raises(config.ConfigError, match="lane table"):
        W.build(env, submit=False, log=NOLOG)


def test_worker_config() -> None:
    wc = config.worker({}, "host-a.example")
    assert wc.name == "host-a-1" and not wc.submit and wc.spot_watch is None and wc.reconcile_every_s == 3600
    wc = config.worker({"P2M_WORKER_INSTANCE": "submit", "P2M_SPOT_WATCH": "1", "P2M_BUILD_SLOTS": "4"}, "h")
    assert wc.submit and wc.spot_watch is True and wc.build_slots == 4 and wc.name == "h-submit"
    wc = config.worker({}, "h", submit=True)  # `worker --submit`, instance 1
    assert wc.submit and wc.name == "h-submit"
    assert config.worker({"P2M_WORKER": "mine"}, "h", submit=True).name == "mine"  # an explicit name is kept
    bad = {"P2M_SPOT_WATCH": "yes", "P2M_BUILD_SLOTS": "9", "P2M_MIN_FREE_GB": "x", "P2M_WORKERS_PER_SLOT": "1.5"}
    with pytest.raises(config.ConfigError) as e:
        config.worker(bad, "h")
    msg = str(e.value)
    for var in (
        "P2M_SPOT_WATCH",
        "P2M_BUILD_SLOTS must be 1 to 8",
        "P2M_MIN_FREE_GB is not a number",
        "P2M_WORKERS_PER_SLOT is not a whole number",
    ):
        assert var in msg
    with pytest.raises(config.ConfigError, match="P2M_S3_ENDPOINT"):
        config.worker({"P2M_S3_ENDPOINT": "s3.local"}, "h")
    wc = config.worker({"P2M_S3_ENDPOINT": "https://s3.local/", "P2M_S3_DIR": "/d", "P2M_BUSY_FILE": "/b"}, "h")
    assert (wc.s3_endpoint, wc.s3_dir, wc.busy_file) == ("https://s3.local", Path("/d"), Path("/b"))


# ----------------------------------------------------------------------------- the release record and package


def test_release_record_and_package(tmp_path: Path) -> None:
    rel = R.make("a" * 40, ref="v1", date="2030-01-01", made_at="2030-01-01T00:00:00Z")
    assert rel["commit"] == "a" * 40 and rel["eligibility"] == R.eligibility() and rel["kinds"] == R.kinds()
    assert R.claims(rel["eligibility"]) == [] and R.claims(rel["eligibility"], "p2m-v17") == ["p2m-v17"]  # opt-in
    tree = tmp_path / "tree"
    for rel_path in (
        "src/prove2me_agent/runtime/worker.py",
        "src/prove2me_agent/__pycache__/x.pyc",
        "LICENSE",
        "tests/unit/test_x.py",
        "README.md",
        "notes.txt",
    ):
        (tree / rel_path).parent.mkdir(parents=True, exist_ok=True)
        (tree / rel_path).write_text("x\n")
    # the tree's own Lean environment (its code uses it): the key comes from it, a manifest given must agree
    manifest = tree / R.ENV_MANIFEST
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"version": 7, "packages": [{"name": "mathlib", "rev": "0" * 40}]}))
    out = tmp_path / "out"

    def no_git(_t: Path) -> None:
        return None

    got = R.package(tree, out, "b" * 40, ref="v1", date="2030-01-01", checkout=no_git)
    shipped = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
    assert shipped == [
        "DEPLOYED",
        "LICENSE",
        "README.md",
        "RELEASE-FILES",
        "RELEASE.json",
        R.ENV_MANIFEST,
        "src/prove2me_agent/runtime/worker.py",
    ]
    assert not any("__pycache__" in x or x.startswith("tests/") or x == "notes.txt" for x in shipped)
    rj = json.loads((out / "RELEASE.json").read_text())
    assert rj["commit"] == "b" * 40 and rj["layout"] == "package" and rj["env_key"] == R.env_key(manifest)
    assert "submit_switch" in rj["features"] and "lane_table" in rj["features"]
    assert got["files"]["count"] == 5
    same = tmp_path / "same-manifest.json"
    same.write_bytes(manifest.read_bytes())
    assert R.package(tree, tmp_path / "o-same", "b" * 40, same, checkout=no_git)["env_key"] == rj["env_key"]
    other = tmp_path / "other-manifest.json"
    other.write_text(json.dumps({"version": 7, "packages": [{"name": "mathlib", "rev": "1" * 40}]}))
    with pytest.raises(ValueError, match="not the tree's own"):
        R.package(tree, tmp_path / "o-other", "b" * 40, other, checkout=no_git)
    assert not (tmp_path / "o-other").exists()  # refused before anything is written
    for bad, why in (("x", "40 hex"),):
        with pytest.raises(ValueError, match=why):
            R.package(tree, tmp_path / "o2", bad, manifest, checkout=no_git)
    with pytest.raises(ValueError, match="not empty"):
        R.package(tree, out, "b" * 40, manifest, checkout=no_git)
    with pytest.raises(ValueError, match="checkout"):
        R.package(tree, tmp_path / "o3", "b" * 40, manifest, checkout=lambda t: f"{t} is in a git checkout")
    (tree / "src" / "link").symlink_to(tree / "LICENSE")
    with pytest.raises(ValueError, match="symlink"):
        R.package(tree, tmp_path / "o4", "b" * 40, manifest, checkout=no_git)
    (tree / "src" / "link").unlink()
    manifest.unlink()
    with pytest.raises(ValueError, match=r"no src/prove2me_agent/runtime/data/lean-env/lake-manifest\.json"):
        R.package(tree, tmp_path / "o5", "b" * 40, checkout=no_git)
    assert R.in_checkout(tmp_path / "tree") is None  # pytest's tmp folder is in no repository
    assert "is in a git checkout" in str(R.in_checkout(R.CODE_ROOT))
    assert R.release(out)["source"] == "RELEASE.json"
    (out / "RELEASE.json").write_text("{bad")
    assert R.release(out)["source"] == "RELEASE.json unreadable"
    (tmp_path / "dep").mkdir()
    (tmp_path / "dep" / "DEPLOYED").write_text("c" * 40)
    assert R.release(tmp_path / "dep") == {"commit": "c" * 40, "source": "DEPLOYED"}
    assert R.release(tmp_path / "nothing")["source"] in ("unknown", "git")
    assert R.may_ship("src/prove2me_agent/runtime/task.py") and not R.may_ship("tests/x.py")


def test_engine_build_and_provenance(tmp_path: Path) -> None:
    key = tmp_path / "k"
    key.write_text("secret\n")
    sent: list[Any] = []

    def opener(req: Any, timeout: float) -> bytes:
        sent.append(req)
        return json.dumps({"system_fingerprint": "b123", "model": "deep"}).encode()

    assert R.engine_build("https://g.invalid/v1/", key, "deep", opener=opener) == {
        "system_fingerprint": "b123",
        "model": "deep",
    }
    assert sent[0].full_url == "https://g.invalid/v1/chat/completions"
    assert sent[0].unredirected_hdrs["Authorization"] == "Bearer secret"

    def down(_req: Any, _t: float) -> bytes:
        raise OSError("down")

    assert R.engine_build("https://g.invalid/v1", None, "deep", opener=down) == {}
    p = R.provenance(
        {"P2M_SLOT_IDLE_S": "60", "P2M_SLOT_MAX_PER_SLOT": "2", "P2M_STATEMENT_INDEX": "/i/c0ffee/x"},
        engine={"model": "deep"},
        rel={"commit": "x"},
    )
    assert p["research"] == {"commit": "x"} and p["worker"]["statement_index"] == "c0ffee"
    assert p["worker"]["slot_max_per_slot"] == "2" and p["harness"]["version"]
    assert R.harness_version().count(".") == 2
