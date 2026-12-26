# SPDX-License-Identifier: Apache-2.0
"""The boot release switch (the RELEASE.json feature `boot_switch`; runtime/worker.py `BootRelease`, `Worker.step`,
`Worker.run_forever`, `write_status`): an idle worker with no task held exits with BOOT_EXIT when the runner's boot
release file names another commit as current, never mid-task and never with a task held; a missing, unreadable or
refused file, or the same commit, changes nothing; the submit worker does the same; the status file. Fakes only: no
gateway, no child process."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, cast

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

from prove2me_agent.runtime import cli, config
from prove2me_agent.runtime import release as R
from prove2me_agent.runtime import worker as W

Json = dict[str, Any]
OWN = "a" * 40
NEW = "c" * 40
PINS = {"scaffold": "v22", "kind": "p2m-v17", "spec": 2, "harness_min": "0.4.1"}
TABLE = {
    "format": 1,
    "lanes": [
        {"name": "v17", "image": "img/p2m:v17", "statement_index": "/idx/a/index.sqlite", "claim_kinds": "p2m-v17"}
    ],
}


class Client:
    """The queue: claims answer 204 (nothing queued) unless a task is given; heartbeats answer `beat`."""

    base = "http://queue.invalid"

    def __init__(self, task: Json | None = None) -> None:
        self.calls: list[str] = []
        self.task = task
        self.beat: tuple[int, Any] = (503, {"error": "busy"})

    def claim(self, *_a: Any, **_k: Any) -> tuple[int, Any]:
        self.calls.append("claim")
        if self.task is not None:
            task, self.task = self.task, None
            return 200, {"task": task, "lease": {"id": "l1"}}
        return 204, None

    def heartbeat(self, *_a: Any, **_k: Any) -> tuple[int, Any]:
        self.calls.append("heartbeat")
        return self.beat

    def fail(self, *_a: Any, **_k: Any) -> tuple[int, Any]:
        self.calls.append("fail")
        return 200, {"state": "queued"}


class Clock:
    def time(self) -> float:
        return 1_900_000_000.0

    def monotonic(self) -> float:
        return 1_900_000_000.0

    def sleep(self, _s: float) -> None:
        pass


class Proc:
    def __init__(self, running: bool) -> None:
        self.running = running

    def poll(self) -> int | None:
        return None if self.running else 0


def boot_file(tmp_path: Path, **kw: Any) -> Path:
    f = tmp_path / "boot-release.json"
    doc: Json = {"v": 1, "desired": "rel-1", "commit": NEW, "dir": "/x", "state": "current", "at": "2030-01-01T00:00Z"}
    f.write_text(json.dumps({**doc, **kw}))
    return f


def worker(
    tmp_path: Path, boot: Path | None, *, submit: bool = False, client: Client | None = None, **kw: Any
) -> tuple[W.Worker, Client, list[str]]:
    kw.setdefault("commit", OWN)
    logs: list[str] = []
    c = client or Client()
    lt = None
    if not submit:
        f = tmp_path / "lanes.json"
        f.write_text(json.dumps(TABLE))
        lt = W.read_lane_table(f, tmp_path, log=logs.append)
    w = W.Worker(
        c,
        "w-1",
        tmp_path / "state",
        work=tmp_path / "work",
        child=["true"],
        submit=submit,
        lanes=lt,
        store=None,
        harness_version="0.4.2",
        boot_release=boot,
        poll_s=0,
        log=logs.append,
        clock=Clock(),
        **kw,
    )
    return w, c, logs


def hold(w: W.Worker, tid: str = "t1") -> None:
    w.hold({"task": tid, "lease": "l0", "spec": {}, "phase": "running", "since": 0})


def test_feature_declared() -> None:
    assert "boot_switch" in R.FEATURES
    assert config.TUNING["P2M_BOOT_RELEASE"] == ""
    assert W.boot_file({"P2M_BOOT_RELEASE": " /b.json "}) == "/b.json" and W.boot_file({}) is None


def test_boot_release_reads(tmp_path: Path) -> None:
    logs: list[str] = []
    f = tmp_path / "b.json"
    b = W.BootRelease(f, OWN, logs.append)
    assert b.due() is None and logs == []  # missing: carry on, quietly
    boot_file(tmp_path).rename(f)
    assert b.due() == NEW
    f.write_text(json.dumps({"v": 1, "commit": OWN, "state": "current"}))
    assert b.due() is None  # the same commit
    f.write_text(json.dumps({"v": 1, "desired": "rel-2", "commit": NEW, "state": "refused", "reason": "env_key"}))
    assert b.due() is None and "rel-2 refused by the runner (env_key)" in logs[-1]
    for bad in ("{", "[]", json.dumps({"v": 2, "commit": NEW, "state": "current"})):
        f.write_text(bad)
        assert b.due() is None
    f.write_text(json.dumps({"v": 1, "commit": "C" * 40, "state": "current"}))
    assert b.due() is None and "not usable" in logs[-1]
    f.write_text(json.dumps({"v": 1, "commit": NEW, "state": "pending"}))
    assert b.due() is None
    f.write_text(" " * (W.BOOT_MAX_BYTES + 1))
    assert b.due() is None and "not read" in logs[-1]
    f.unlink()
    assert b.due() is None


def test_boot_release_parses_only_a_changed_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = boot_file(tmp_path)
    logs: list[str] = []
    b = W.BootRelease(f, OWN, logs.append)
    parses: list[bytes] = []
    real = json.loads

    def counted(raw: Any) -> Any:
        parses.append(raw)
        return real(raw)

    monkeypatch.setattr(json, "loads", counted)
    assert [b.due() for _ in range(5)] == [NEW] * 5 and len(parses) == 1
    f.write_text(json.dumps({"v": 1, "desired": "r", "commit": NEW, "state": "refused", "reason": "x"}))
    assert [b.due() for _ in range(3)] == [None] * 3 and len(parses) == 2
    assert sum("refused" in m for m in logs) == 1  # said once per change, not per look
    tmp = tmp_path / "next.json"
    tmp.write_text(json.dumps({"v": 1, "commit": NEW, "state": "current"}))
    tmp.replace(f)  # the runner's set-up moves a new file into place
    assert b.due() == NEW and len(parses) == 3


def test_boot_release_off_without_own_commit(tmp_path: Path) -> None:
    logs: list[str] = []
    f = boot_file(tmp_path)
    for own in (None, OWN + "+dirty", "abc"):
        b = W.BootRelease(f, own, logs.append)
        assert b.path is None and b.due() is None
    assert len(logs) == 3 and all("off" in m for m in logs)


def test_idle_worker_exits_for_a_new_boot_release(tmp_path: Path) -> None:
    w, c, logs = worker(tmp_path, boot_file(tmp_path))
    assert w.run_forever() == W.BOOT_EXIT
    assert c.calls == []  # stopped before any claim
    loud = [m for m in logs if "BOOT RELEASE CHANGED" in m]
    assert len(loud) == 1 and NEW in loud[0] and OWN in loud[0]
    st = json.loads((tmp_path / "state" / "release.json").read_text())
    assert st == {"v": 1, "commit": OWN, "pid": os.getpid(), "started": "2030-03-17T17:46:40Z", "submit": False}


@pytest.mark.parametrize(
    "boot",
    [
        None,  # no P2M_BOOT_RELEASE
        {"missing": True},
        {"state": "refused", "reason": "needs new runners"},
        {"commit": OWN},
        {"commit": "not-a-commit"},
    ],
)
def test_worker_carries_on(tmp_path: Path, boot: Json | None) -> None:
    f: Path | None = None
    if boot is not None:
        f = tmp_path / "boot-release.json" if boot.get("missing") else boot_file(tmp_path, **boot)
    w, c, _logs = worker(tmp_path, f)
    assert w.run_forever(once=True) == 0
    assert c.calls == ["claim"] and w.exit_status is None


def test_never_with_a_task_held(tmp_path: Path) -> None:
    w, c, _logs = worker(tmp_path, boot_file(tmp_path))
    hold(w)
    assert w.step() is True  # the held task is resumed (the gateway is busy: it stays held)
    assert c.calls == ["heartbeat"] and not w.stopping.is_set() and w.exit_status is None
    assert w.held_file("t1").exists()
    w.release("t1")  # reported: nothing held any more
    assert w.step() is True and w.exit_status == W.BOOT_EXIT and c.calls == ["heartbeat"]


def test_never_while_a_child_runs(tmp_path: Path) -> None:
    w, _c, _logs = worker(tmp_path, boot_file(tmp_path))
    w.proc = cast(Any, Proc(running=True))
    assert w.boot_switch() is False
    w.proc = cast(Any, Proc(running=False))
    assert w.boot_switch() is True and w.exit_status == W.BOOT_EXIT


def test_never_mid_task(tmp_path: Path) -> None:
    """The switch lands while a task runs: the worker finishes it and exits at its next idle step, without claiming."""
    f = tmp_path / "boot-release.json"
    spec = {"v": 2, "leaf": "N01", "trial": "t90", "scaffold": "v22", "pins": PINS}
    task = {"id": "t9", "kind": "p2m-v17", "spec": spec}
    w, c, _logs = worker(tmp_path, f, client=Client(task))
    seen: list[bool] = []

    def execute(rec: Json) -> None:
        boot_file(tmp_path)  # the runner switched while the task runs
        seen.append(w.held_file(rec["task"]).exists())
        seen.append(w.boot_switch())  # held: not now
        w.release(rec["task"])  # done and reported

    w.execute = execute
    assert w.step() is True and seen == [True, False] and c.calls == ["claim"]
    assert w.exit_status is None and not w.stopping.is_set()
    assert w.run_forever() == W.BOOT_EXIT and c.calls == ["claim"]


def test_submit_worker(tmp_path: Path) -> None:
    w, c, _logs = worker(tmp_path, boot_file(tmp_path), submit=True, reconcile=["reconcile"], reconcile_every_s=3600)
    w.reconcile_proc = cast(Any, Proc(running=True))
    assert w.boot_switch() is False  # its reconcile child still runs
    w.reconcile_proc = cast(Any, Proc(running=False))
    hold(w, "s1")
    assert w.boot_switch() is False
    w.release("s1")
    assert w.run_forever() == W.BOOT_EXIT and c.calls == []
    assert json.loads((tmp_path / "state" / "release.json").read_text())["submit"] is True
    ws, cs, _ = worker(tmp_path / "b", boot_file(tmp_path, state="refused"), submit=True, reconcile=None)
    assert ws.run_forever(once=True) == 0 and cs.calls == ["claim"]


def test_status_file(tmp_path: Path) -> None:
    logs: list[str] = []
    st = tmp_path / "queue" / "w-1"
    assert W.write_status(st, OWN, False, logs.append, Clock()) is True
    assert json.loads((st / "release.json").read_text())["commit"] == OWN
    assert W.write_status(st, None, True, logs.append, Clock()) is True  # replaced whole
    doc = json.loads((st / "release.json").read_text())
    assert doc["commit"] is None and doc["submit"] is True
    assert sorted(doc) == ["commit", "pid", "started", "submit", "v"]
    assert [p.name for p in st.iterdir()] == ["release.json"]  # no temporary file left
    blocked = tmp_path / "file"
    blocked.write_text("")
    assert W.write_status(blocked / "w-1", OWN, False, logs.append, Clock()) is False and "not written" in logs[-1]


def test_cli_worker_returns_the_exit_status(monkeypatch: pytest.MonkeyPatch) -> None:
    class Stub:
        def run_forever(self, once: bool = False) -> int:
            return W.BOOT_EXIT

    def build(*_a: object, **_k: object) -> Stub:
        return Stub()

    monkeypatch.setattr(W, "build", build)
    assert cli.main(["worker"]) == W.BOOT_EXIT


def test_switch_only_on_a_packaged_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A checkout's HEAD (git, clean or not) or a DEPLOYED file is never the runner's boot release: switch off."""
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "RELEASE.json").write_text(json.dumps({"commit": OWN}))
    assert W.packaged_commit(pkg) == OWN
    dep = tmp_path / "dep"
    dep.mkdir()
    (dep / "DEPLOYED").write_text(OWN + "\n")
    assert W.packaged_commit(dep) is None

    def checkout(*_a: object, **_k: object) -> Json:  # a clean checkout's HEAD
        return {"commit": OWN, "source": "git"}

    monkeypatch.setattr(R, "release", checkout)
    assert W.packaged_commit() is None
    w, _, logs = worker(tmp_path, boot_file(tmp_path), commit=None)
    assert w.boot is None or w.boot.path is None
    assert not w.boot_switch() and any("off" in m for m in logs)


def test_exits_at_most_once_per_target(tmp_path: Path) -> None:
    """A restart that comes back on the same commit (the unit did not start the new tree) does not exit again: no
    loop, one loud line, and the worker claims on its own release; another target is acted on again."""
    f = boot_file(tmp_path)
    w, _, _ = worker(tmp_path, f)
    assert w.run_forever() == W.BOOT_EXIT
    assert json.loads((tmp_path / "state" / W.BOOT_MARK).read_text()) == {"target": NEW, "from": OWN}
    w2, _, logs = worker(tmp_path, f)  # the same state folder, still on OWN
    assert not w2.boot_switch() and not w2.boot_switch()
    stuck = [m for m in logs if "BOOT RELEASE NOT TAKEN" in m]
    assert len(stuck) == 1 and NEW in stuck[0] and OWN in stuck[0]
    assert w2.exit_status is None and not w2.stopping.is_set()
    other = "d" * 40
    boot_file(tmp_path, commit=other)
    assert w2.boot_switch() and w2.exit_status == W.BOOT_EXIT
    assert json.loads((tmp_path / "state" / W.BOOT_MARK).read_text()) == {"target": other, "from": OWN}


def test_a_worker_on_the_new_commit_is_not_held_by_the_mark(tmp_path: Path) -> None:
    """After a switch that worked, the mark names the old commit as `from`: a later switch back is acted on."""
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / W.BOOT_MARK).write_text(json.dumps({"target": OWN, "from": NEW}))
    w, _, _ = worker(tmp_path, boot_file(tmp_path))  # runs OWN now; the file names NEW (a rollback)
    assert w.boot_switch() and w.exit_status == W.BOOT_EXIT
