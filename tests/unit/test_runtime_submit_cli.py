# SPDX-License-Identifier: Apache-2.0
"""The proof task's auto-submit step, the submit key's SSM read and the CLI's worker and release commands. No
network: the queue, SSM and the credentials are fakes."""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import urllib.error
from pathlib import Path
from typing import Any, cast

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

import research_v22 as T
from aisathome_harness.project import SubmitRefused, Task, Workspace

from prove2me_agent.runtime import cli
from prove2me_agent.runtime import submit as SB


def NOLOG(_m: object) -> None:
    """A log that drops what it is given."""


@pytest.fixture
def proof(tmp_path: Path) -> Path:
    (tmp_path / "solution.lean").write_text(T.SOL)
    (tmp_path / "explanation.md").write_text("By rfl.")
    return tmp_path


SPEC = T.load("submit_records")["spec"]


def test_after_proved(proof: Path) -> None:
    q = cast(Any, T.FakeQueue())
    got = SB.after_proved(SPEC, proof, proof, q, log=NOLOG)
    assert got == {"task": q.created[0]["id"], "state": "created"} and q.created[0]["kind"] == "p2m-submit"
    assert SB.after_proved(SPEC, proof, proof, cast(Any, T.FakeQueue([200])), log=NOLOG)["state"] == "exists"
    assert SB.after_proved(SPEC, proof, proof, cast(Any, T.FakeQueue([400])), log=NOLOG)["error"] == "HTTP 400"
    slept: list[float] = []
    got = SB.after_proved(SPEC, proof, proof, cast(Any, T.FakeQueue(["net", "net"])), sleep=slept.append, log=NOLOG)
    assert got["error"] == "gateway unreachable" and slept == [SB.CREATE_RETRY_S]
    assert SB.after_proved(SPEC, proof, proof, cast(Any, T.FakeQueue(["net"])), sleep=slept.append, log=NOLOG)["state"]
    assert SB.after_proved({**SPEC, "submit": "off"}, proof, proof, cast(Any, T.FakeQueue()), log=NOLOG) == {
        "skipped": SB.skip_reason({**SPEC, "submit": "off"})
    }
    assert (
        "no solution.lean"
        in SB.after_proved(SPEC, proof / "none", proof, cast(Any, T.FakeQueue()), log=NOLOG)["skipped"]
    )
    assert SB.after_proved(
        {k: v for k, v in SPEC.items() if k != "trial"}, proof, proof, cast(Any, T.FakeQueue()), log=NOLOG
    )


@pytest.mark.parametrize(
    "bench",
    [{"trial": "bench-t90-v27"}, {"ledger_isolate": True}],
    ids=["a bench's trial", "an isolated ledger"],
)
def test_a_bench_task_never_adds_a_submit_task(proof: Path, bench: dict[str, Any]) -> None:
    # even with submit auto in its spec (the poster refuses that for a bench): the bench's runner never submits
    q = cast(Any, T.FakeQueue())
    spec = {**SPEC, **bench, "submit": "auto"}
    assert SB.skip_reason(spec) == "a bench task"
    assert SB.after_proved(spec, proof, proof, q, log=NOLOG) == {"skipped": "a bench task"} and q.created == []


class Creds:
    def get(self) -> tuple[str, str, str | None]:
        return "AKIDEXAMPLE", "secret-key", "session-token"


def test_ssm_key_signs_and_reads() -> None:
    sent: list[Any] = []

    def opener(req: Any) -> bytes:
        sent.append(req)
        return json.dumps({"Parameter": {"Value": " p2m-key \n"}}).encode()

    fixed = dt.datetime(2030, 1, 2, 3, 4, 5, tzinfo=dt.UTC)
    get = SB.ssm_key("/runner/submit/key", "xx-north-1", Creds(), opener, clock=lambda: fixed)  # pyright: ignore[reportArgumentType]
    assert sent == []  # read only when first needed
    assert get() == "p2m-key"
    req = sent[0]
    assert req.full_url == "https://ssm.xx-north-1.amazonaws.com/"
    h = {k.lower(): v for k, v in req.header_items()}
    assert h["x-amz-target"] == "AmazonSSM.GetParameter" and h["x-amz-date"] == "20300102T030405Z"
    assert h["x-amz-security-token"] == "session-token"
    assert h["authorization"].startswith(
        "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20300102/xx-north-1/ssm/aws4_request, "
        "SignedHeaders=content-type;host;x-amz-date;x-amz-security-token;x-amz-target, Signature="
    )
    assert json.loads(req.data) == {"Name": "/runner/submit/key", "WithDecryption": True}

    def denied(req: Any) -> bytes:
        raise urllib.error.HTTPError(req.full_url, 400, "denied", None, io.BytesIO(b"{}"))  # type: ignore[arg-type]

    with pytest.raises(RuntimeError, match="HTTP 400"):
        SB.ssm_key("/k", "xx-north-1", Creds(), denied)()  # pyright: ignore[reportArgumentType]
    with pytest.raises(RuntimeError, match="KeyError") as e:
        SB.ssm_key("/k", "xx-north-1", Creds(), lambda _r: b"{}")()  # pyright: ignore[reportArgumentType]
    assert "secret" not in str(e.value)


class FakeSsm:
    """SSM GetParameter over a dict: a value, an HTTP status (with ParameterNotFound for 400) or an exception."""

    def __init__(self, params: dict[str, Any]) -> None:
        self.params = params
        self.read: list[str] = []

    def __call__(self, req: Any) -> bytes:
        name = json.loads(req.data)["Name"]
        self.read.append(name)
        v = self.params.get(name, 400)
        if isinstance(v, BaseException):
            raise v
        if isinstance(v, int):
            body = json.dumps({"__type": "ParameterNotFound"} if v == 400 else {"message": "no"}).encode()
            raise urllib.error.HTTPError(req.full_url, v, "error", None, io.BytesIO(body))  # type: ignore[arg-type]
        return json.dumps({"Parameter": {"Value": v}}).encode()


STATUS, AGREEMENT = "/runner/submit/status", "/runner/submit/agreement"


def switch_of(params: dict[str, Any]) -> tuple[SB.Switch, FakeSsm]:
    ssm = FakeSsm(params)
    return SB.ssm_switch(STATUS, AGREEMENT, "xx-north-1", Creds(), ssm), ssm  # pyright: ignore[reportArgumentType]


class Posting(SB.SubmitProject):
    """The submit lock over a switch; `_submit` records that it ran (it would POST)."""

    def __init__(self, switch: SB.Switch) -> None:
        super().__init__(switch)
        self.posted = 0

    def _submit(self, task: Task, ws: Workspace) -> dict[str, Any]:
        self.posted += 1
        return {"result": "accepted"}


WS = Workspace(tree=Path("/x"), home=Path("/x"), raw=Path("/x"), state=Path("/x"))


def test_the_submit_switch_active_posts() -> None:
    sw, ssm = switch_of({STATUS: "active", AGREEMENT: " the maintainers agreed, on file \n"})
    st = sw()
    assert st.may_submit and st.agreement == "the maintainers agreed, on file"
    assert ssm.read == [STATUS, AGREEMENT]
    p = Posting(sw)
    assert p.submit(Task("t1"), WS) == {"result": "accepted"} and p.posted == 1


@pytest.mark.parametrize(
    ("params", "why"),
    [
        ({STATUS: "paused", AGREEMENT: "on file"}, "status is paused"),
        ({STATUS: "ended"}, "status is ended"),
        ({AGREEMENT: "on file"}, f"{STATUS} is not set"),
        ({STATUS: "active"}, f"{AGREEMENT} is not set"),
        ({STATUS: 403, AGREEMENT: "on file"}, f"{STATUS} could not be read: SSM GetParameter {STATUS}: HTTP 403"),
        ({STATUS: OSError("no route"), AGREEMENT: "on file"}, "could not be read: SSM GetParameter .*OSError"),
        ({STATUS: "active", AGREEMENT: 500}, f"{AGREEMENT} could not be read"),
        ({STATUS: "active", AGREEMENT: ""}, f"no maintainers' agreement is recorded in {AGREEMENT}"),
        ({STATUS: "active", AGREEMENT: "  "}, "no maintainers' agreement"),
        ({STATUS: "active", AGREEMENT: "none (withdrawn)"}, "no maintainers' agreement"),
        ({STATUS: "Active!", AGREEMENT: "on file"}, "is 'Active!', not one of active, paused"),
        ({STATUS: "", AGREEMENT: "on file"}, "is '', not one of"),
    ],
    ids=[
        "paused",
        "ended",
        "status-missing",
        "agreement-missing",
        "status-denied",
        "ssm-unreachable",
        "agreement-error",
        "agreement-empty",
        "agreement-blank",
        "agreement-none",
        "status-unknown",
        "status-empty",
    ],
)
def test_the_submit_switch_fails_closed(params: dict[str, Any], why: str) -> None:
    sw, _ssm = switch_of(params)
    p = Posting(sw)
    with pytest.raises(SubmitRefused, match=why):
        p.submit(Task("t1"), WS)
    assert p.posted == 0


def test_the_submit_switch_credentials_failure_refuses() -> None:
    class NoCreds:
        def get(self) -> tuple[str, str, str | None]:
            raise RuntimeError("no instance role")

    sw = SB.ssm_switch(STATUS, AGREEMENT, "xx-north-1", NoCreds(), FakeSsm({}))  # pyright: ignore[reportArgumentType]
    with pytest.raises(SubmitRefused, match="could not be read: no instance role"):
        Posting(sw).submit(Task("t1"), WS)


def test_the_submit_switch_is_read_at_each_submission() -> None:
    """Pausing takes effect at the next submission: nothing is cached between calls."""
    params: dict[str, Any] = {STATUS: "active", AGREEMENT: "on file"}
    sw, ssm = switch_of(params)
    p = Posting(sw)
    p.submit(Task("t1"), WS)
    params[STATUS] = "paused"
    with pytest.raises(SubmitRefused, match="status is paused"):
        p.submit(Task("t2"), WS)
    params[STATUS] = "active"
    p.submit(Task("t3"), WS)
    assert p.posted == 2 and ssm.read == [STATUS, AGREEMENT, STATUS, STATUS, AGREEMENT]


def test_ssm_get_names_a_missing_parameter() -> None:
    with pytest.raises(SB.SsmMissing, match="ParameterNotFound"):
        SB.ssm_get("/nope", "xx-north-1", Creds(), FakeSsm({}))  # pyright: ignore[reportArgumentType]
    with pytest.raises(RuntimeError, match=r"HTTP 400$"):  # another 400 is no missing parameter
        SB.ssm_get(
            "/bad",
            "xx-north-1",
            Creds(),  # pyright: ignore[reportArgumentType]
            lambda r: (_ for _ in ()).throw(urllib.error.HTTPError(r.full_url, 400, "e", None, io.BytesIO(b"x"))),  # type: ignore[arg-type]
        )
    sent: list[Any] = []

    def opener(r: Any) -> bytes:
        sent.append(r)
        return b'{"Parameter": {"Value": "v"}}'

    assert SB.ssm_get("/s", "xx-north-1", Creds(), opener, decrypt=False) == "v"  # pyright: ignore[reportArgumentType]
    assert json.loads(sent[0].data) == {"Name": "/s", "WithDecryption": False}


def test_cli_release(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["release", "claims", "--claim-kinds", "p2m-v17"]) == 0
    assert json.loads(capsys.readouterr().out) == {"kinds": ["p2m-v17"]}
    assert cli.main(["release", "claims", "--claim-kinds", "p2m-zz"]) == 3
    assert cli.main(["release", "write", str(tmp_path), "--commit", "nope"]) == 2
    capsys.readouterr()
    assert cli.main(["release", "write", str(tmp_path), "--commit", "a" * 40, "--date", "2030-01-01"]) == 0
    assert json.loads(capsys.readouterr().out)["commit"] == "a" * 40
    assert cli.main(["release", "show", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["date"] == "2030-01-01"
    assert cli.main(["release", "show", str(tmp_path / "none")]) == 0
    assert json.loads(capsys.readouterr().out)["source"] in ("unknown", "git")
    assert cli.main(["release", "package"]) == 2
    manifest = tmp_path / "lake-manifest.json"
    manifest.write_text("{}")
    args = ["release", "package", "--tree", str(tmp_path), "--out", str(tmp_path / "o"), "--commit", "x"]
    assert cli.main([*args, "--lake-manifest", str(manifest)]) == 1


def test_cli_worker_config_error(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    for var in ("P2M_GATEWAY", "P2M_WORK", "P2M_SUBMIT_KEY_SSM"):
        monkeypatch.delenv(var, raising=False)
    assert cli.main(["worker", "--once"]) == 2
    assert "worker:" in capsys.readouterr().err


def test_the_submit_child_builds_its_stages_without_the_lanes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A submit task's child reads the submit part and builds stages that need no lane (no statement index, no lane
    table); a model task's child builds the full ones."""
    from prove2me_agent.runtime import task as TK

    built: list[bool] = []
    ran: list[tuple[list[str], bool]] = []
    monkeypatch.setattr(cli, "stages", lambda submit=False: built.append(submit) or TK.NoStages())

    def child_main(argv: list[str], c: object, submit: object) -> int:
        ran.append((argv, submit is not None))
        return 0

    monkeypatch.setattr(TK, "child_main", child_main)
    for k, v in {
        "P2M_WORK": str(tmp_path / "work"),
        "P2M_IMAGE": "img:1",
        "P2M_ELAN_HOME": str(tmp_path / "elan"),
        "P2M_GATEWAY": "https://gateway.invalid",
        "P2M_QUEUE_PROJECT": "prove2me",
        "P2M_QUEUE_KEY": str(tmp_path / "key"),
        "P2M_MODEL_KEY": str(tmp_path / "key"),
        "P2M_BASE_URL": "https://endpoint.invalid/v1",
        "P2M_MODEL": "m",
        "P2M_SUBMIT_KEY_SSM": "/k",
        "P2M_SUBMIT_STATUS_SSM": "/s/status",
        "P2M_SUBMIT_AGREEMENT_SSM": "/s/agreement",
        "P2M_S3_BUCKET": "b",
        "P2M_S3_REGION": "r",
    }.items():
        monkeypatch.setenv(k, v)
    for k in ("P2M_STATEMENT_INDEX", "P2M_LANE_TABLE", "P2M_S3_DIR"):
        monkeypatch.delenv(k, raising=False)
    sub, model = tmp_path / "submit.json", tmp_path / "model.json"
    sub.write_text(json.dumps({"role": "submit"}))
    model.write_text(json.dumps({"scaffold": "v23"}))
    assert cli.main(["run-task", str(sub), "out", "err"]) == 0
    assert cli.main(["run-task", str(model), "out", "err"]) == 0
    assert built == [True, False] and [r[1] for r in ran] == [True, False]
