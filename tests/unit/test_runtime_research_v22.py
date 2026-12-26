# SPDX-License-Identifier: Apache-2.0
"""The runtime's worker, store, submit and release against research v22's answers (tests/expected/research-v22/).

Each golden lists its cases and what the research runtime answered; the package runs the same cases here. A case the
package answers differently on purpose is named in `DIFFERS` with the reason.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import urllib.error
from pathlib import Path
from typing import Any, cast

import pytest

if os.environ.get("P2M_HARNESS_REQUIRED") != "1":
    pytest.importorskip("aisathome_harness")

import research_v22 as T
from aisathome_harness import checkpoint as K

from prove2me_agent.common.prove2me import KEY_REJECTED, SUBMIT, Prove2meClient, Transient
from prove2me_agent.runtime import gateway as G
from prove2me_agent.runtime import release as R
from prove2me_agent.runtime import results as RS
from prove2me_agent.runtime import scaffold
from prove2me_agent.runtime import store as S
from prove2me_agent.runtime import submit as SB
from prove2me_agent.runtime import worker as W
from prove2me_agent.runtime.holes import after as HA


def NOLOG(_m: object) -> None:
    """A log that drops what it is given."""


# What the package answers differently on purpose: (golden, case) -> why. The package runs scaffolds v22 to v28 only
# and ships no research CLI.
DIFFERS: dict[tuple[str, str], str] = {
    ("runnable_label", "v21"): "research registers older scaffolds; this release runs v22 to v28 only",
    (
        "lane_table",
        "kinds",
    ): "the log names this release's kinds (the scaffolds' and the canary's), not research's list",
    ("release", "scaffolds"): "the release runs v23 to v28 too (research has none of them)",
    ("release", "canary"): "both scaffolds may be claimed as the canary kind p2m-v18 (opt-in), research's v18 kind",
    ("pin_misses", "canary"): "a pin miss names both kinds the scaffold may be claimed as",
    ("pin_misses", "version 3"): "spec version 3 (a task that names its release) is read; pins of another version "
    "than the spec's are still a miss",
    ("release", "spec_versions"): "the release reads spec version 3 too (a task that names its release)",
    ("gateway", "IdError"): "research's IdError is a ValueError; the package raises ValueError",
    ("submit_proof", "no-explanation"): "the reason names no research CLI option (--explanation, v8)",
    ("submit_run", "check-same-expr-false"): "still refused (the solution does not state the leaf's statement), with "
    "a reason that says so; research refused every `same_expr` false as 'did not prove this file'",
    ("client", "refresh-401"): "a refused key reads 'prove2me key expired or revoked' (KeyRejected), not 'prove2me "
    "auth: HTTP 401', so it is easy to find in a log",
}
# Flaws research v22 has that the package fixes on purpose. No golden case reaches them, so the goldens are unchanged;
# each has its test at the end of this file, where research would answer the other way: what -> the package's answer.
FIXED: dict[str, str] = {
    "submit_run: a saved verify_post without a submission id (a 4xx)": "no POST was made: our check runs again before "
    "the next POST (research skips the check on any saved verify_post)",
    "submit_run: the spec's proof.dir": "a path out of the proof task's evidence (absolute, `..`, a symlink out) is "
    "refused (research copies from wherever it points)",
    "submit_proof: the token refresh before the POST": "done before the intent is written, so prove2me not answering "
    "it leaves no intent (research's left one, and the retry ended as an ambiguous POST)",
    "checkpoint-task of a submit task": "sends the folder under its own day (a resumed one's is not the claim's) and "
    "returns 3 when the upload failed (research: this claim's day, and 0 always)",
    "worker --submit": "named <host>-submit without P2M_WORKER, never the model worker's <host>-1 and its state folder",
    "bundle: install into an existing folder": "the mark is claimed atomically and what an earlier install left must "
    "equal the bundle, else nothing is made present (research kept any existing entry under its own mark)",
}
OTHER_WORDS = (
    "the solution's type equals the target's by the kernel but is not the same expression (same_expr: false), "
    "and `theorem solution` does not state the leaf's statement in the same words"
)
RESEARCH_KINDS = "other, p2m-v7, p2m-v8, p2m-v9, p2m-v17, p2m-v18"
BASE = "https://p2m.invalid/api/v1"


def norm(x: Any, root: Path, name: str) -> Any:
    return json.loads(json.dumps(x).replace(str(root), name))


# ----------------------------------------------------------------------------- claims


@pytest.mark.parametrize("case", T.load("claim_rule"), ids=lambda c: repr(c["claim"]))
def test_claim_rule(case: dict[str, Any]) -> None:
    try:
        got: dict[str, Any] = {"ok": R.claim_rule(["p2m-v17"], R.OPT_IN_KINDS, case["claim"])}
    except ValueError as e:
        got = {"error": str(e)}
    assert got == {k: v for k, v in case.items() if k != "claim"}


@pytest.mark.parametrize("i", range(len(T.load("lane_table"))))
def test_lane_table(i: int, tmp_path: Path) -> None:
    case = T.load("lane_table")[i]
    f = tmp_path / "table.json"
    doc = case["doc"]
    f.write_text(doc if isinstance(doc, str) else json.dumps(doc))
    logs: list[str] = []
    try:
        t = W.read_lane_table(f, tmp_path, log=logs.append)
    except ValueError as e:
        assert {"error": str(e).replace(str(f), "<table>")} == {"error": case["error"]}
        return
    assert "error" not in case
    assert t.kinds == case["kinds"]
    assert [{"name": ln.name, "kinds": list(ln.kinds)} for ln in t.lanes] == case["lanes"]
    assert [norm(t.env(ln), Path(t.no_index), "<no-index>") for ln in t.lanes] == case["env"]

    def name(ln: W.Lane | None) -> str | None:
        return ln.name if ln else None

    assert {
        "claimed": name(t.lane_of("p2m-v17")),
        "pinned": name(t.lane_of(None, {"pins": {"kind": "p2m-v17"}})),
        "scaffold": name(t.lane_of(None, {"scaffold": "v22"})),
        "none": name(t.lane_of(None, {})),
    } == case["lane_of"]
    assert logs == [m.replace(RESEARCH_KINDS, "p2m-v17, p2m-v18") for m in case["logs"]]  # DIFFERS lane_table kinds


@pytest.mark.parametrize("case", T.load("pin_misses"), ids=lambda c: json.dumps(c["spec"])[:60])
def test_pin_misses(case: dict[str, Any]) -> None:
    canary = [
        m.replace("as 'p2m-v17'", "as 'p2m-v17' or 'p2m-v18'") for m in case["misses"]
    ]  # DIFFERS pin_misses canary
    if case["spec"]["v"] == 3:  # DIFFERS pin_misses version 3
        assert case["misses"] == ["spec version 3 unknown to this release"]
        canary = ["spec version 2 in the pins"]
    assert W.pin_misses(case["spec"], case["harness"]) == canary


@pytest.fixture
def sel_root(tmp_path: Path) -> Path:
    for rel, text in T.load("selection_files").items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    return tmp_path


def test_selection_misses(sel_root: Path) -> None:
    for case in T.load("selection_misses"):
        assert W.selection_misses(case["spec"], sel_root) == case["misses"], case["spec"]


def test_runnable_label(sel_root: Path) -> None:
    for case in T.load("runnable_label"):
        why = W.runnable_label(case["task"], sel_root)
        labels: dict[str, Any] = case["task"].get("labels") or {}
        if labels.get("scaffold") == "v21":  # DIFFERS runnable_label v21
            assert (case["why"], why) == (None, "scaffold v21 is not in this release")
            continue
        assert why == case["why"], case["task"]


# ----------------------------------------------------------------------------- bundles and the store


@pytest.mark.parametrize("case", T.load("bundle"), ids=lambda c: c["name"])
def test_bundle(case: dict[str, Any], tmp_path: Path) -> None:
    t = T.tars()
    if case["tar"]:
        assert case["bundle"] == T.bid_of(t[case["tar"]])  # the same tar bytes as research's
    root = tmp_path / case["name"]
    raw = T.bundle_raw(case, root, t)
    st = T.bundle_store(case, root, t)
    logs: list[str] = []
    why = S.ensure_bundle({"selection": case["snap"], "bundle": case["bundle"]}, raw, st, log=logs.append)
    assert norm(why, root, "<case>") == case["why"]
    assert T.listing(raw) == case["after"]
    assert norm(logs, root, "<case>") == case["logs"]


def test_store_keys_and_manifests(tmp_path: Path) -> None:
    """A checkpoint and the evidence go to the same keys, with the same manifests, as research's."""
    g = T.load("store")
    work = tmp_path / "work"
    for rel, text in g["files"].items():
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text(text)
    st = K.DirStore(tmp_path / "store")
    p = S.Paths.of(work, g["task"], g["date"])
    vol = ("at", "made_at", "host", "size", "sha256", "seconds", "created")
    m1 = S.save(st, p, g["trial"], g["date"], "round", worker="w-1", log=NOLOG)
    rounds = work / "raw" / g["date"] / g["task"] / "rounds.json"
    rounds.write_text(json.dumps({"rounds": [{"n": 1}, {"n": 2}, {"n": 3}]}))
    m2 = S.save(st, p, g["trial"], g["date"], "final", worker="w-1", log=NOLOG)
    n = S.sync_evidence(st, p, g["date"], log=NOLOG)

    def fixed(m: dict[str, Any] | None) -> dict[str, Any]:
        return {k: v for k, v in norm(m or {}, work, "<work>").items() if k not in vol}

    assert sorted(st.list("")) == g["keys"]
    assert [fixed(m) for m in (m1, m2)] == [{k: v for k, v in m.items() if k not in vol} for m in g["manifests"]]
    assert sorted(m2) == g["manifest_keys"]
    assert n == g["evidence_sent"]
    assert sorted(json.loads(st.get(f"evidence/{g['task']}/_index.json"))) == g["evidence_index_keys"]
    assert fixed(S.remote_manifest(st, g["trial"], g["task"])) == {
        k: v for k, v in g["remote_latest"].items() if k not in vol
    }
    assert S.remote_manifest(st, g["trial"], "no-such-task") == g["remote_missing"]


def test_store_restores_what_it_saved(tmp_path: Path) -> None:
    g = T.load("store")
    work = tmp_path / "work"
    for rel, text in g["files"].items():
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text(text)
    st = K.DirStore(tmp_path / "store")
    p = S.Paths.of(work, g["task"], g["date"])
    S.save(st, p, g["trial"], g["date"], "round", worker="w-1", log=NOLOG)
    other = tmp_path / "other"
    q = S.Paths.of(other, g["task"], g["date"])
    S.restore(st, q, g["trial"], log=NOLOG)
    assert (q.raw / "run.json").read_text() == g["files"][f"raw/{g['date']}/{g['task']}/run.json"]
    assert (q.tree / "Proof.lean").exists()
    assert not (q.tree / ".lake" / "packages").exists()


# ----------------------------------------------------------------------------- the submit task's records


def test_submit_records(tmp_path: Path) -> None:
    g = T.load("submit_records")
    raw = tmp_path / "raw"
    for rel, text in g["proof_files"].items():
        (raw / rel).parent.mkdir(parents=True, exist_ok=True)
        (raw / rel).write_text(text)
    for c in g["skip"]:
        assert SB.skip_reason(c["spec"]) == c["why"], c["spec"]
    assert SB.task_record(g["spec"], raw, raw) == g["record_own"]
    assert SB.task_record(g["spec"], raw / "assembly", raw) == g["record_assembly"]
    spec = {**g["spec"], "role": "submit", "proof": {"task": g["spec"]["task"]}, "worker": "w", "auto_retry": 0}
    assert SB.retry_record(spec, "Token scanner timed out", clock=lambda: 1_900_000_000) == g["retry"]
    assert SB.retry_id("t90-x-submit-abc") == g["retry_id"]
    for c in g["transient"]:
        assert (SB.transient_verdict(c["v"]), SB.verdict_text(c["v"])) == (c["why"], c["text"]), c["v"]
    for c in g["result_of"]:
        assert SB.result_of(c["out"]) == c["result"], c["out"]
    for c in g["credits"]:
        assert SB.credits_missing(c["expl"], c["imports"]) == c["missing"], c
    for c in g["imports"]:
        assert list(SB.platform_imports(c["solution"], c["fp"])) == c["out"], c
        assert SB.has_sorry(c["solution"]) == c["sorry"], c


# ----------------------------------------------------------------------------- prove2me's submit flow


def client_over(server: T.Server) -> Prove2meClient:
    """The submit task's client over a scripted prove2me, its token already fetched (the research side's fake client
    counted no token refresh among its requests)."""
    c = Prove2meClient(BASE, "k", policy=SUBMIT, transport=server.transport(), sleep=NOLOG)
    c._token = {"access_token": "tok", "expires_at": 4e9}  # pyright: ignore[reportPrivateUsage] - a token in hand: no refresh
    return c


@pytest.mark.parametrize("case", T.load("submit_proof")["cases"], ids=lambda c: c["scenario"]["name"])
def test_submit_proof(case: dict[str, Any], tmp_path: Path) -> None:
    sc = case["scenario"]
    root = tmp_path / sc["name"]
    raw, d = T.setup_submit(sc, root)
    server = T.Server(sc)
    slept: list[float] = []
    syncs: list[bool] = []

    def sync() -> bool:
        syncs.append(True)
        return not sc.get("sync_false")

    try:
        out = SB.submit_proof(
            d,
            client=client_over(server),
            raw_root=raw,
            log=NOLOG,
            out_log=NOLOG,
            sync=sync,
            poll_s=15,
            polls=sc.get("polls", 120),
            sleep=slept.append,
        )
        got: dict[str, Any] = {"out": T.scrub(norm(out, root, "<case>"))}
    except Transient as e:
        got = {"transient": str(e)}
    want = {k: case[k] for k in ("out", "transient") if k in case}
    if sc["name"] == "no-explanation":  # DIFFERS submit_proof no-explanation
        old = "v8 writes explanation.md beside a proof, or give --explanation"
        want["out"]["reason"] = want["out"]["reason"].replace(
            old, "the proof task writes explanation.md beside a proof"
        )
    assert got == want
    assert sorted(p.name for p in d.iterdir()) == case["files"]
    sj = json.loads((d / "submit.json").read_text()) if (d / "submit.json").exists() else None
    assert T.scrub(sj) == case["submit_json"]
    assert server.log == case["requests"]
    assert slept == case["slept"]
    assert len(syncs) == case["syncs"]


# ----------------------------------------------------------------------------- the submit task


@pytest.mark.parametrize("case", T.load("submit_run")["cases"], ids=lambda c: c["scenario"]["name"])
def test_submit_run(case: dict[str, Any], tmp_path: Path) -> None:
    g = T.load("submit_run")
    sc = case["scenario"]
    spec = {**g["spec"], **sc.get("spec", {})}
    root = tmp_path / sc["name"]
    work, raw, st, pmd = T.setup_run(sc, root, spec["task"])
    server = T.Server({**sc, "theorem": sc.get("theorem", T.THM)})
    if sc.get("theorem_transient"):
        server.get = lambda _path: (503, {"error": "busy"})  # type: ignore[method-assign]
    gw, queue = T.FakeGw(sc.get("gw")), T.FakeQueue(sc.get("queue"))
    slept: list[float] = []
    rechecks: list[list[Any]] = []

    def recheck(leaf: Any, solution: Path, out: Path, kind: str) -> dict[str, Any]:
        rechecks.append([leaf.get("selection"), leaf.get("theorem_name"), solution.parent.name])
        return sc.get("recheck", T.CHECK)

    try:
        res = SB.run(
            spec,
            work=work,
            st=st,
            project=SB.SubmitProject(T.file_switch(pmd)),
            client_factory=lambda: client_over(server),
            gw=cast(Any, gw),
            queue=cast(Any, queue),
            recheck=recheck,
            log=NOLOG,
            sleep=slept.append,
            poll_s=15,
            clock=lambda: T.FIXED_CLOCK,
        )
        got: dict[str, Any] = {"result": T.scrub(res)}
    except Transient as e:
        # research's fake raised with the path cut at the theorem's id; the live client names the whole path
        got = {"raised": re.sub(r"/theorems/[0-9a-f-]+", "/theorems", f"Transient: {e}")}
    want = {k: case[k] for k in ("result", "raised") if k in case}
    if sc["name"] == "check-same-expr-false":  # DIFFERS submit_run check-same-expr-false
        assert want["result"]["score"]["reason"] == "our full check did not prove this file (check.json: proved)"
        why = f"our full check (check.json): {OTHER_WORDS}"
        want["result"]["score"].update(reason=why, detail=why)
    assert got == want
    d = raw / T.DATE / spec["task"]
    files = sorted(p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file()) if d.exists() else []
    assert files == case["files"]
    assert slept == case["slept"]
    assert rechecks == case["rechecks"]
    assert T.scrub(queue.created) == case["created"]
    assert T.scrub(gw.posted) == case["posted"]
    marker = json.loads((d / "result-post.json").read_text()) if (d / "result-post.json").exists() else None
    assert T.scrub(marker) == case["marker"]
    crash = json.loads((d / "crash.json").read_text())["error"] if (d / "crash.json").exists() else None
    assert (re.sub(r"/theorems/[0-9a-f-]+", "/theorems", crash) if crash else None) == case["crash"]
    keys = sorted(k for k in st.list("") if not k.startswith(f"evidence/{T.PROOF_TASK}/"))
    assert keys == case["store_keys"]


@pytest.mark.parametrize(
    ("params", "outcome"),
    [
        ({"/s/status": "active", "/s/agreement": "on file"}, "accepted"),
        ({"/s/status": "paused", "/s/agreement": "on file"}, "refused"),
        ({"/s/agreement": "on file"}, "refused"),
        ({"/s/status": 500, "/s/agreement": "on file"}, "refused"),
        ({"/s/status": "active", "/s/agreement": ""}, "refused"),
    ],
    ids=["active", "paused", "missing", "ssm-error", "empty-agreement"],
)
def test_submit_run_behind_the_ssm_switch(params: dict[str, Any], outcome: str, tmp_path: Path) -> None:
    """The recorded `accepted` case with the runner's switch (SSM) in place of the project file: only `active` with an
    agreement posts; anything else ends the task `refused`, nothing posted to prove2me or the gateway."""

    def ssm(req: Any) -> bytes:
        v = params.get(json.loads(req.data)["Name"], 400)
        if isinstance(v, int):
            body = json.dumps({"__type": "ParameterNotFound"} if v == 400 else {}).encode()
            raise urllib.error.HTTPError(req.full_url, v, "e", None, io.BytesIO(body))  # type: ignore[arg-type]
        return json.dumps({"Parameter": {"Value": v}}).encode()

    class Creds:
        def get(self) -> tuple[str, str, str | None]:
            return "AKID", "sk", None

    def recheck(leaf: Any, solution: Path, out: Path, kind: str) -> dict[str, Any]:
        return T.CHECK

    g = T.load("submit_run")
    case = next(c for c in g["cases"] if c["scenario"]["name"] == "accepted")
    sc = case["scenario"]
    work, _raw, st, _pmd = T.setup_run(sc, tmp_path / "w", g["spec"]["task"])
    server = T.Server({**sc, "theorem": sc.get("theorem", T.THM)})
    gw, queue = T.FakeGw(sc.get("gw")), T.FakeQueue(sc.get("queue"))
    switch = SB.ssm_switch("/s/status", "/s/agreement", "xx-north-1", Creds(), ssm)  # pyright: ignore[reportArgumentType]
    res = SB.run(
        g["spec"],
        work=work,
        st=st,
        project=SB.SubmitProject(switch),
        client_factory=lambda: client_over(server),
        gw=cast(Any, gw),
        queue=cast(Any, queue),
        recheck=recheck,
        log=NOLOG,
        sleep=lambda _s: None,
        poll_s=15,
        clock=lambda: T.FIXED_CLOCK,
    )
    assert res["outcome"] == outcome
    posted = ["POST", "/verify"] in server.log
    assert posted == (outcome == "accepted") and bool(gw.posted) == (outcome == "accepted")
    if outcome == "refused":
        assert any(w in res["score"]["reason"] for w in ("submit switch", "status is paused", "agreement"))


# ----------------------------------------------------------------------------- results on the gateway


def test_result_body(tmp_path: Path) -> None:
    g = T.load("result_body")
    want = {(o["name"], o["task"]): o for o in g["out"]}
    for c in g["cases"]:
        where: dict[str, Any] = c["where"] or {}
        d = T.folder_case(
            tmp_path / c["name"],
            c["submit"],
            c["extra"],
            where.get("parent", "2030-01-02"),
            where.get("dname", "t90-p2m-0a1b2c-submit-x"),
        )
        for task in (None, T.PROOF_TASK):
            w = want[(c["name"], task)]
            try:
                got: dict[str, Any] = {"body": RS.result_body(d, c["submit"], None, task=task, log=NOLOG)}
            except Exception:  # noqa: BLE001 - the golden records only that it raised
                got = {"error": "raised"}
            assert got == {k: w[k] for k in ("body", "error") if k in w}, (c["name"], task)


def test_plan_update() -> None:
    for c in T.load("plan_update"):
        action, why = RS.plan_update(c["body"], c["old"])
        assert [action, why] == [c["action"], c["why"]], c
        assert RS.update_body(c["body"], c["old"], action) == c["update"], c


def test_post_with_retry() -> None:
    for c in T.load("post_with_retry"):
        gw = T.FakeGw(c["answers"])
        slept: list[float] = []
        body = {
            "source": "prove2me",
            "external_id": "sub-1",
            "item": "p2m-0a1b2c",
            "state": "accepted",
            "verdict": "ACCEPTED: fine",
            "reuse": {"name": "Foo.baz"},
            "submitted_at": "2030-01-02T09:00:00Z",
        }
        code, r, n, e = RS.post_with_retry(cast(Any, gw), body, sleep=slept.append, log=NOLOG)
        assert [code, r, n, e is not None, slept] == [c["code"], c["body"], c["tries"], c["error"], c["slept"]]
        assert [p[2] for p in gw.posted] == c["posted"]


def test_reconcile(tmp_path: Path) -> None:
    g = T.load("reconcile")

    def verdict(sid: str) -> dict[str, Any]:
        v = g["verdicts"].get(sid, {"http": 200, "status": "PENDING"})
        if v == "raise":
            raise RS.VerdictUnread("GET /verify: HTTP 500")
        return v

    gw = T.FakeGw(g["gw"])
    res = RS.reconcile(
        cast(Any, gw),
        since=g["since"],
        fetch=T.rec_fetch(g["evidence"], g["markers"], tmp_path),
        verdict=verdict,
        tasks=g["tasks"],
        results=g["results"],
        sleep=NOLOG,
        out=NOLOG,
    )
    assert {k: res[k] for k in ("rows", "counts", "bad")} == g["out"]
    assert [p[2] for p in gw.posted] == g["posted"]


# ----------------------------------------------------------------------------- release, gateway records, client


def test_release_eligibility() -> None:
    g = T.load("release")
    kinds = ["p2m-v17", "p2m-v18"]  # DIFFERS release canary
    assert R.eligibility() == {
        **g["eligibility"],
        "scaffolds": list(scaffold.SCAFFOLDS),
        "model_kinds": kinds,
        "opt_in_kinds": kinds,
        "spec_versions": [2, 3],  # DIFFERS release spec_versions
    }
    assert sorted(R.eligibility()) == g["research_eligibility_keys"]
    assert set(g["research_make_keys"]) <= set(R.make("0" * 40))
    for c in g["eligible"]:
        why = R.eligible(g["eligibility"], c["task"], c["claim"], model_workers=c["model"], submit_worker=c["submit"])
        assert why == c["why"], c


def test_gateway_records() -> None:
    g = T.load("gateway")
    for c in g["typed"]:
        try:
            got: dict[str, Any] = {
                "record": G.task_record(c["spec"], "t90-x", "A title " * 40, 7, c["role"], **c["kw"])
            }
        except ValueError as e:  # the golden records the exception's type
            got = {"error": type(e).__name__}
        want = {k: c[k] for k in ("record", "error") if k in c}
        if want.get("error") == "IdError":  # DIFFERS gateway IdError
            want["error"] = "ValueError"
        assert got == want, c["role"]
    for c in g["legacy"]:
        assert G.legacy_forms(c["task"]) == c["forms"]
    for c in g["closed_by"]:
        assert HA.closed_by_text(c["s"]) == c["out"]
    for c in g["uses_model"]:
        assert G.uses_model(c["t"]) == c["out"]


@pytest.mark.parametrize("case", T.load("client"), ids=lambda c: json.dumps(c["answers"])[:50])
def test_client_policy(case: dict[str, Any]) -> None:
    """The submit task's client retries, waits and redacts as research's p2m_api.Client."""
    import urllib.error

    seq: list[Any] = list(case["answers"])
    slept: list[float] = []
    sent: list[str] = []

    def transport(method: str, url: str, _h: dict[str, str], _b: bytes | None, _t: float) -> tuple[Any, ...]:
        sent.append(method)
        a = seq.pop(0)
        if a == "net":
            raise urllib.error.URLError("down")
        if a == "bad":
            return 200, b"{not json"
        status, body, ra = a
        return status, json.dumps(body).encode(), ra

    c = Prove2meClient(BASE, "k", policy=SUBMIT, transport=transport, sleep=slept.append, clock=lambda: 1.0)
    if case["kind"] == "get":
        c._token = {"access_token": "t", "expires_at": 4e9}  # pyright: ignore[reportPrivateUsage] - a token in hand: no refresh
    try:
        got: dict[str, Any] = {"get": list(c.get("/x?y=1"))} if case["kind"] == "get" else {"token": bool(c.token())}
    except Transient as e:
        got = {"transient": str(e)}
    except RuntimeError as e:
        got = {"runtime": str(e)}
    want = {k: case[k] for k in ("get", "token", "transient", "runtime") if k in case}
    if want.get("runtime") == "prove2me auth: HTTP 401":  # DIFFERS client refresh-401
        want["runtime"] = f"{KEY_REJECTED} (HTTP 401 on the token refresh)"
    assert got == want
    assert slept == case["slept"]
    assert c.requests == case["requests"]
    assert len(seq) == case["left"]


# ----------------------------------------------------------------------------- the research flaws fixed (FIXED)


def run_submit(sc: dict[str, Any], root: Path, spec: dict[str, Any] | None = None) -> tuple[Any, T.Server, list[Any]]:
    """SB.run over research's scripted world (as test_submit_run): (the result, the server, the rechecks made)."""
    g = T.load("submit_run")
    spec = {**g["spec"], **(spec or {})}
    work, _raw, st, pmd = T.setup_run(sc, root, spec["task"])
    server = T.Server({**sc, "theorem": sc.get("theorem", T.THM)})
    rechecks: list[Any] = []

    def recheck(leaf: Any, solution: Path, out: Path, kind: str) -> dict[str, Any]:
        rechecks.append(solution.parent.name)
        return sc.get("recheck", T.CHECK)

    res = SB.run(
        spec,
        work=work,
        st=st,
        project=SB.SubmitProject(T.file_switch(pmd)),
        client_factory=lambda: client_over(server),
        gw=cast(Any, T.FakeGw()),
        queue=cast(Any, T.FakeQueue()),
        recheck=recheck,
        log=NOLOG,
        sleep=NOLOG,
        poll_s=15,
        clock=lambda: T.FIXED_CLOCK,
    )
    return res, server, rechecks


def test_fixed_a_refused_post_is_checked_again(tmp_path: Path) -> None:
    prev = {"theorem_id": T.LEAF["theorem_id"], "theorem_name": "Foo.bar", "submitted": False}
    refused = {**prev, "verify_post": {"http": 400, "error": "bad request"}}
    sc = {"name": "4xx", "prev": refused, "recheck": {"outcome": "failed", "detail": "no"}}
    res, server, rechecks = run_submit(sc, tmp_path / "a")
    assert rechecks and res["outcome"] == "refused" and ["POST", "/verify"] not in server.log
    # a POST that may have reached prove2me (its intent) is never checked again or repeated
    g = T.load("submit_run")
    d = tmp_path / "b" / "work" / "raw" / T.DATE / g["spec"]["task"]
    d.mkdir(parents=True)
    (d / SB.INTENT).write_text("{}")
    assert SB.post_made(d)
    assert SB.post_made(d.parent) is False
    (d / SB.INTENT).unlink()
    (d / "submit.json").write_text(json.dumps({**prev, "submitted": True, "verify_post": {"submission_id": "s-1"}}))
    assert SB.post_made(d)
    (d / "submit.json").write_text(json.dumps(refused))
    assert not SB.post_made(d)
    (d / "submit.json").write_text("[]")
    assert not SB.post_made(d)


# ----------------------------------------------------------------------------- a type equal only by the kernel

# A statement with tactic blocks in it, as two refused proofs had: each module elaborates its own proof terms, so the
# kernel replay finds the types equal (the check passes) and not the same expression (`same_expr` false).
DEFEQ_STATEMENT = (
    "{n : Nat} (f : Fin (n + 1) → Nat) (k : Nat) (hk : k < n) :\n"
    "    f ⟨k, by omega⟩ = f (Fin.castLE (by omega) (⟨k, by have := hk; omega⟩ : Fin n))"
)
DEFEQ_FORMAL = f"namespace Foo\n\n/-- The doc comment. -/\ntheorem bar {DEFEQ_STATEMENT} := by sorry\n\nend Foo\n"
DEFEQ_LEAF = {**T.LEAF, "formal_statement": DEFEQ_FORMAL}
DEFEQ_LIVE = {**T.THM, "formal_statement": DEFEQ_FORMAL}
DEFEQ_HEAD = (
    "open Foo\n\nnamespace P2MHole01_0a1b2c3d\ntheorem solution (n : Nat) : n = n := rfl\nend P2MHole01_0a1b2c3d\n\n"
    "-- the assembled proof\ntheorem solution "
)
DEFEQ_SOL = DEFEQ_HEAD + " ".join(DEFEQ_STATEMENT.split()) + " := by\n  have h := hk\n  rfl\n"
DEFEQ_OTHER_SOL = DEFEQ_HEAD + DEFEQ_STATEMENT.replace("f ⟨k, by omega⟩ =", "f (Fin.mk k (by omega)) =") + " := rfl\n"
SAME = {"outcome": "proved", "proved": True, "same_expr": True, "verified": SB.VERIFIED}
DEFEQ = {**SAME, "same_expr": False}


def run_defeq(sol: str, check: dict[str, Any], recheck: dict[str, Any], root: Path) -> tuple[Any, T.Server, list[Any]]:
    """SB.run on a proof of DEFEQ_LEAF: `sol` with `check` as its stored check and `recheck` as the check's answer
    before the post; prove2me accepts what is posted."""
    g = T.load("submit_run")
    accepted = next(c["scenario"] for c in g["cases"] if c["scenario"]["name"] == "accepted")
    world = {"leaf": DEFEQ_LEAF, "mirror": DEFEQ_FORMAL, "theorem": DEFEQ_LIVE}  # one statement everywhere
    sc = {**accepted, **world, "proof_sol": sol, "check": check, "recheck": recheck}
    sha = hashlib.sha256(sol.encode()).hexdigest()
    return run_submit(sc, root, {"proof": {**g["spec"]["proof"], "solution_sha256": sha}})


@pytest.mark.parametrize(("check", "recheck"), [(DEFEQ, DEFEQ), (SAME, DEFEQ), (DEFEQ, SAME)])
def test_a_type_equal_by_the_kernel_is_posted_when_the_solution_states_the_leafs_statement(
    check: dict[str, Any], recheck: dict[str, Any], tmp_path: Path
) -> None:
    res, server, rechecks = run_defeq(DEFEQ_SOL, check, recheck, tmp_path)
    assert res["outcome"] == "accepted" and rechecks and ["POST", "/verify"] in server.log


def test_a_type_equal_by_the_kernel_is_refused_when_the_solution_states_it_in_other_words(tmp_path: Path) -> None:
    res, server, rechecks = run_defeq(DEFEQ_OTHER_SOL, DEFEQ, DEFEQ, tmp_path / "stored")
    assert res["outcome"] == "refused" and not rechecks and not server.log
    assert res["score"]["reason"] == f"our full check (check.json): {OTHER_WORDS}"
    res, server, rechecks = run_defeq(DEFEQ_OTHER_SOL, SAME, DEFEQ, tmp_path / "again")
    assert res["outcome"] == "refused" and rechecks and not server.log
    assert res["score"]["reason"] == f"our check, run again before the post: {OTHER_WORDS}"
    # a check that is not the verified one is refused as before, whatever the solution states
    res, _server, rechecks = run_defeq(DEFEQ_SOL, {**DEFEQ, "verified": "old"}, DEFEQ, tmp_path / "old")
    assert res["outcome"] == "refused" and not rechecks and "not the verified one" in res["score"]["reason"]


def test_the_same_expression_is_posted_whatever_the_solutions_words(tmp_path: Path) -> None:
    res, server, _rechecks = run_defeq(DEFEQ_OTHER_SOL, SAME, SAME, tmp_path)
    assert res["outcome"] == "accepted" and ["POST", "/verify"] in server.log


def test_the_solution_states_the_leafs_statement_only_at_the_top_level() -> None:
    assert SB.states_leaf(DEFEQ_LEAF, DEFEQ_SOL) and not SB.states_leaf(DEFEQ_LEAF, DEFEQ_OTHER_SOL)
    assert not SB.states_leaf(T.LEAF, DEFEQ_SOL)  # a leaf without its statement
    assert not SB.states_leaf(DEFEQ_LEAF, T.SOL)  # no `theorem solution`
    same = " ".join(DEFEQ_STATEMENT.split())
    decoy = f"namespace A\ntheorem solution {same} := by\n  rfl\nend A\ntheorem solution : True := trivial\n"
    assert not SB.states_leaf(DEFEQ_LEAF, decoy)  # the statement's words under another name
    root = f"namespace A\ntheorem _root_.solution {same} := by\n  rfl\nend A\n"
    assert SB.states_leaf(DEFEQ_LEAF, root)
    assert not SB.states_leaf(DEFEQ_LEAF, root + f"theorem solution {same} := by\n  rfl\n")  # two of them
    assert not SB.states_leaf(DEFEQ_LEAF, f"/- theorem solution {same} := by rfl -/\n")  # only in a comment
    assert SB.states_leaf(DEFEQ_LEAF, f"set_option maxHeartbeats 400000 in theorem solution {same} := by\n  rfl\n")
    # a `:=` taken for the proof's on both sides would compare two cut statements: the leaf's must end in `sorry`
    cut = {**T.LEAF, "formal_statement": "theorem bar : haveI' x := 1; x = 1 := by sorry\n"}
    assert not SB.states_leaf(cut, "theorem solution : haveI' x := 1; x = 2 := by\n  rfl\n")


@pytest.mark.parametrize("sub", ["../../2030-01-01-t90", "/etc", "assembly/../..", "a\\b"])
def test_fixed_a_proof_path_out_of_the_evidence_is_refused(sub: str, tmp_path: Path) -> None:
    g = T.load("submit_run")
    res, server, rechecks = run_submit({"name": "path"}, tmp_path, {"proof": {**g["spec"]["proof"], "dir": sub}})
    assert res["outcome"] == "refused" and "leaves the proof task" in res["score"]["reason"]
    assert not rechecks and not server.log


def test_fixed_a_proof_folder_linked_out_of_the_evidence_is_not_read(tmp_path: Path) -> None:
    g = T.load("submit_run")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "solution.lean").write_text(T.SOL)
    root = tmp_path / "w"
    sc: dict[str, Any] = {"name": "link", "no_proof": True}
    spec = {"proof": {**g["spec"]["proof"], "dir": "out"}}
    work, _raw, st, pmd = T.setup_run(sc, root, g["spec"]["task"])
    evid = work / "raw" / "2030-01-01" / T.PROOF_TASK
    evid.mkdir(parents=True)
    (evid / "out").symlink_to(outside)
    res = SB.run(
        {**g["spec"], **spec},
        work=work,
        st=st,
        project=SB.SubmitProject(T.file_switch(pmd)),
        client_factory=lambda: client_over(T.Server({})),
        gw=cast(Any, T.FakeGw()),
        queue=cast(Any, T.FakeQueue()),
        recheck=lambda leaf, solution, out, kind: T.CHECK,
        log=NOLOG,
        sleep=NOLOG,
    )
    assert res["outcome"] == "error" and "not in the evidence" in res["score"]["reason"]
    assert SB.proof_ref_ok({"task": "x", "date": "2030-01-01"}) is False
    assert SB.proof_ref_ok({"task": T.PROOF_TASK, "date": "2030-01-01", "dir": 3}) is False


def test_fixed_no_intent_when_the_token_refresh_fails(tmp_path: Path) -> None:
    raw, d = T.setup_submit({}, tmp_path)
    server = T.Server({"theorem": T.THM})
    c = client_over(server)
    calls: list[int] = []

    def token() -> str:
        calls.append(1)
        if server.log:  # the theorem was read: this is the refresh before the POST
            raise Transient("prove2me did not answer the token refresh")
        return "tok"

    c.token = token  # the refresh made to fail
    with pytest.raises(Transient):
        SB.submit_proof(d, client=c, raw_root=raw, log=NOLOG, out_log=NOLOG, sync=lambda: True, sleep=NOLOG)
    assert not (d / SB.INTENT).exists()
    assert all(r[0] == "GET" for r in server.log) and len(calls) == len(server.log) + 1


BUNDLE_FIXED = [
    # an earlier install's mirror that is not the bundle's: nothing is made present
    ({"b-sel/mirror/Definitions/Def_Foo.lean": "def foo := 2\n"}, "differ from the bundle"),
    # another bundle holds the folder's mark: its entries and ours never mix
    ({"b-sel/.bundle": "@other\n"}, "is here from bundle sha256-"),
    # a partial install of this very bundle (its mark and mirror): completed
    ({"b-sel/.bundle": "@good\n", "b-sel/mirror/Definitions/Def_Foo.lean": "def foo := 1\n"}, None),
]


@pytest.mark.parametrize(("before", "why"), BUNDLE_FIXED)
def test_fixed_a_bundle_into_an_existing_folder(before: dict[str, str], why: str | None, tmp_path: Path) -> None:
    t = T.tars()
    case: dict[str, Any] = {"before": {"b-sel/t1-task/run.json": "{}", **before}, "store": ["good"]}
    raw = T.bundle_raw(case, tmp_path, t)
    st = T.bundle_store(case, tmp_path, t)
    got = S.ensure_bundle({"selection": "b-sel", "bundle": T.bid_of(t["good"])}, raw, st, log=NOLOG)
    after = T.listing(raw)
    if why is None:
        assert got is None and after["b-sel/selection.json"] and after["b-sel/t1-task/run.json"] == "{}"
    else:
        assert got is not None and why in got and "b-sel/selection.json" not in after
