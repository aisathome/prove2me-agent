# SPDX-License-Identifier: Apache-2.0
"""What the runtime's equivalence tests share with the goldens they read (tests/expected/research-v22/).

The goldens are the research runtime's (scaffold v22's code) answers to the cases they list, recorded by running that
code on the same synthetic inputs, built with the helpers here: a scripted prove2me (`Server`), the gateway's results
and queue as the runtime calls them (`FakeGw`, `FakeQueue`), the folders a submit task finds (`setup_submit`,
`setup_run`) and the trial bundles (`tars`). Nothing here reaches a network.
"""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import tarfile
import urllib.error
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from aisathome_harness import checkpoint as K
from aisathome_harness.project import ProjectStatus, read_status

EXPECTED = Path(__file__).parent / "expected" / "research-v22"
DATE = "2030-01-02"
LEAF: dict[str, Any] = {
    "id": "N01",
    "theorem_id": "0a1b2c3d-0000-4000-8000-000000000001",
    "theorem_name": "Foo.bar",
    "selection": "2030-01-01-t90",
    "trial": "t90",
    "leaf": "N01",
    "leaf_id": "p2m-0a1b2c",
}
SOL = "theorem bar (n : Nat) : n = n := rfl\n"
MIRROR = "theorem bar (n : Nat) : n = n := by sorry\n"
THM: dict[str, Any] = {"status": "Open", "mathlib_rev": None, "formal_statement": "theorem bar (n : Nat) : n = n"}
CHECK: dict[str, Any] = {"outcome": "proved", "verified": "kernel-replay-v1"}
PROJECT_ACTIVE = "status: active\nagreement: on file\n"
FIXED_CLOCK = 1_900_000_000.0
PROOF_TASK = "t90-p2m-0a1b2c-s1"
VOLATILE = ("at", "submitted_at")

Json = dict[str, Any]


def load(section: str) -> Any:
    return json.loads((EXPECTED / f"{section}.json").read_text())


def scrub(x: Any) -> Any:
    """`x` with the times replaced (`at`: when a record was written)."""
    if isinstance(x, dict):
        d = cast("dict[str, Any]", x)
        return {k: ("<t>" if k in VOLATILE else scrub(v)) for k, v in d.items()}
    if isinstance(x, list):
        return [scrub(v) for v in cast("list[Any]", x)]
    return x


def listing(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): p.read_text() for p in sorted(root.rglob("*")) if p.is_file()}


# ----------------------------------------------------------------------------- trial bundles

SELJ = json.dumps({"snapshot": "b-sel", "leaves": [{"id": "N01", "closure": ["Foo"]}]}).encode()
# name -> the tar's entries: (path, bytes), (path, None) a folder, (path, "LINK") a symbolic link
TAR_ENTRIES: dict[str, list[tuple[str, bytes | str | None]]] = {
    "good": [("mirror", None), ("mirror/Definitions/Def_Foo.lean", b"def foo := 1\n"), ("selection.json", SELJ)],
    "other": [("selection.json", json.dumps({"snapshot": "other"}).encode())],
    "badpath": [("../evil", b"x"), ("selection.json", SELJ)],
    "link": [("selection.json", SELJ), ("l", "LINK")],
    "nosel": [("mirror/x", b"1")],
    "notjson": [("selection.json", b"{nope")],
}


def tar_of(entries: list[tuple[str, bytes | str | None]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tf:
        for name, data in entries:
            ti = tarfile.TarInfo(name)
            if data is None:
                ti.type, ti.mode = tarfile.DIRTYPE, 0o755
                tf.addfile(ti)
            elif data == "LINK":
                ti.type, ti.linkname = tarfile.SYMTYPE, "selection.json"
                tf.addfile(ti)
            else:
                assert isinstance(data, bytes)
                ti.size, ti.mode, ti.mtime = len(data), 0o644, 0
                tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def tars() -> dict[str, bytes]:
    return {k: tar_of(v) for k, v in TAR_ENTRIES.items()}


def bid_of(t: bytes) -> str:
    return "sha256-" + hashlib.sha256(t).hexdigest()


def subst(s: str, t: dict[str, bytes]) -> str:
    """`@good` -> the good tar's bundle id, `@good16` -> its first 16 hex (a checked mark's name)."""
    for k, v in t.items():
        s = s.replace(f"@{k}16", bid_of(v)[7:23]).replace(f"@{k}", bid_of(v))
    return s


def bundle_store(case: Json, root: Path, t: dict[str, bytes]) -> K.DirStore | None:
    """The store a bundle case names (None: no store), filled with its tars."""
    if case["store"] is None:
        return None
    st = K.DirStore(root / "store")
    (root / "store").mkdir(parents=True, exist_ok=True)
    for name in case["store"]:
        if name == "good-as-other":  # the good tar under the other's id: its hash does not match
            st.put(f"env/trial/{bid_of(t['other'])}/bundle.tar", t["good"])
        else:
            st.put(f"env/trial/{bid_of(t[name])}/bundle.tar", t[name])
    return st


def bundle_raw(case: Json, root: Path, t: dict[str, bytes]) -> Path:
    raw = root / "raw"
    raw.mkdir(parents=True)
    for rel, text in case["before"].items():
        f = raw / subst(rel, t)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(subst(text, t))
    return raw


# ----------------------------------------------------------------------------- a scripted prove2me


class Server:
    """A scripted prove2me: the theorem, the imports, what POST /verify answers (in order), the verdicts polled."""

    def __init__(self, sc: Json) -> None:
        self.sc = sc
        self.posts: list[Json] = list(sc.get("posts") or [])
        self.polls: list[Json] = list(sc.get("verdicts") or [])
        self.log: list[list[str]] = []

    def get(self, path: str) -> tuple[int, Any]:
        self.log.append(["GET", path.split("?")[0]])
        if path.startswith("/theorems/"):
            th = self.sc.get("theorem")
            return (200, {"theorem": th}) if th is not None else (404, {"error": "not found"})
        if path.startswith("/theorems?"):
            name = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)["theorem_name"][0]
            imports: dict[str, Any] = self.sc.get("imports") or {}
            return 200, {"theorems": imports.get(name, [])}
        if path.startswith("/verify?"):
            return 200, self.polls.pop(0) if self.polls else {"status": "PENDING"}
        return 404, {"error": "no route"}

    def post(self) -> Json:
        self.log.append(["POST", "/verify"])
        return self.posts.pop(0) if self.posts else {"status": 500, "body": "no script"}

    def transport(self) -> Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, bytes]]:
        """The package client's transport over this server (the token refresh answered too)."""
        import socket

        def t(method: str, url: str, _h: dict[str, str], _b: bytes | None, _to: float) -> tuple[int, bytes]:
            path = "/" + url.split("/api/v1/", 1)[1]
            if method == "POST" and path == "/agent/refresh":
                return 200, json.dumps({"access_token": "tok", "expires_at": 4e9}).encode()
            if method == "POST":
                a = self.post()
                if a.get("refused"):
                    raise urllib.error.URLError(ConnectionRefusedError(111, "refused"))
                if a.get("noname"):
                    raise urllib.error.URLError(socket.gaierror(-2, "no name"))
                if a.get("timeout"):
                    raise TimeoutError("timed out")
                return int(a["status"]), json.dumps(a.get("body")).encode()
            code, body = self.get(path)
            return code, json.dumps(body).encode()

        return t


# ----------------------------------------------------------------------------- the gateway as the runtime calls it


class FakeGw:
    """The gateway's results API (`call(method, path, body, auth)`): answers in order ("net": unreachable), then
    201 with the result's id."""

    def __init__(self, answers: list[Any] | None = None) -> None:
        self.answers: list[Any] = list(answers or [])
        self.posted: list[list[Any]] = []

    def call(self, method: str, path: str, body: Json | None = None, auth: bool = True) -> tuple[int, Json]:
        self.posted.append([method, path, body])
        if self.answers:
            a = self.answers.pop(0)
            if a == "net":
                raise urllib.error.URLError("down")
            return int(a[0]), a[1]
        ext = (body or {}).get("external_id")
        rid = "r-" + hashlib.sha256(f"prove2me\x00{ext}".encode()).hexdigest()[:16] if ext else None
        return 201, {"result": {"id": rid}}

    def post_result(self, body: Json) -> tuple[int, Json]:
        return self.call("POST", "/results", body)


class FakeQueue:
    """The queue's `create`: answers in order (a status, or "net"), then 201."""

    def __init__(self, answers: list[Any] | None = None) -> None:
        self.answers: list[Any] = list(answers or [])
        self.created: list[Json] = []

    def create(self, t: Json) -> tuple[int, Json]:
        self.created.append(t)
        if self.answers:
            a = self.answers.pop(0)
            if a == "net":
                raise OSError("down")
            return int(a), {}
        return 201, {"task": {"id": t["id"]}}


# ----------------------------------------------------------------------------- the folders a submit finds


def setup_submit(sc: Json, root: Path) -> tuple[Path, Path]:
    """A submit folder for submit_proof: (raw root, the folder)."""
    shutil.rmtree(root, ignore_errors=True)
    raw = root / "raw"
    d = raw / DATE / "t90-p2m-0a1b2c-submit-x"
    d.mkdir(parents=True)
    (d / "leaf.json").write_text(json.dumps(sc.get("leaf", LEAF)))
    (d / "solution.lean").write_text(sc.get("solution", SOL))
    ex = sc.get("explanation", "By rfl.")
    if ex is not None:
        (d / "explanation.md").write_text(ex)
    if sc.get("mirror", MIRROR) is not None:
        m = raw / "2030-01-01-t90" / "mirror" / "Theorems" / "Thm_Foo_bar.lean"
        m.parent.mkdir(parents=True)
        m.write_text(sc.get("mirror", MIRROR))
    if sc.get("codex"):
        (d / "CODEX_CONTROL").write_text("")
    if sc.get("prev"):
        (d / "submit.json").write_text(json.dumps(sc["prev"]))
    if sc.get("intent"):
        (d / "submit-intent.json").write_text("{}")
    return raw, d


def file_switch(pmd: Path) -> Callable[[], ProjectStatus]:
    """The submit switch as research's runtime had it: the PROJECT.md block, read at each submission (the runner's is
    submit.ssm_switch; the recorded cases give the project file's text)."""
    return lambda: read_status(pmd)


def setup_run(sc: Json, root: Path, task: str) -> tuple[Path, Path, K.DirStore, Path]:
    """A submit task's world: (work, raw root, the store, PROJECT.md), the proof in the proof task's evidence (this
    host's, or only the store's)."""
    shutil.rmtree(root, ignore_errors=True)
    work = root / "work"
    raw = work / "raw"
    st = K.DirStore(root / "store")
    (root / "store").mkdir(parents=True, exist_ok=True)
    src = raw / "2030-01-01" / PROOF_TASK / "assembly"
    if not sc.get("no_proof"):
        src.mkdir(parents=True)
        (src / "leaf.json").write_text(json.dumps(sc.get("leaf", LEAF)))
        (src / "solution.lean").write_text(sc.get("proof_sol", SOL))
        (src / "explanation.md").write_text(sc.get("proof_expl", "By rfl."))
        (src / "check.json").write_text(json.dumps(sc.get("check", CHECK)))
        if sc.get("reuse"):
            (src.parent / "formalpedia.json").write_text(json.dumps({"gate": {"exact": ["Foo.baz"]}}))
            imp = {"name": "Foo.baz", "theorem_id": "0a1b2c3d-0000-4000-8000-000000000009", "author": "@alice"}
            (src.parent / "formalpedia-leaf.json").write_text(json.dumps({"imports": [imp]}))
    m = raw / "2030-01-01-t90" / "mirror" / "Theorems" / "Thm_Foo_bar.lean"
    m.parent.mkdir(parents=True)
    m.write_text(sc.get("mirror", MIRROR))
    if sc.get("proof_in_store"):
        from prove2me_agent.runtime import store as S

        pp = S.Paths(src.parent, src.parent, src.parent, work, PROOF_TASK)
        S.sync_evidence(st, pp, "2030-01-01", log=lambda _m: None)
        shutil.rmtree(src.parent)
    if sc.get("prev"):
        d = raw / DATE / task
        d.mkdir(parents=True)
        for n in ("leaf.json", "solution.lean", "explanation.md", "check.json"):
            if (src / n).exists():
                shutil.copyfile(src / n, d / n)
        (d / "submit.json").write_text(json.dumps(sc["prev"]))
    pmd = root / "PROJECT.md"
    pmd.write_text(sc.get("project", PROJECT_ACTIVE))
    return work, raw, st, pmd


def folder_case(root: Path, sj: Json, extra: dict[str, str] | None, parent: str, dname: str) -> Path:
    """A submission folder for result_body: leaf.json, submit.json and the extra files."""
    d = root / parent / dname
    shutil.rmtree(root, ignore_errors=True)
    d.mkdir(parents=True)
    (d / "leaf.json").write_text(json.dumps(LEAF))
    (d / "submit.json").write_text(json.dumps(sj))
    for rel, text in (extra or {}).items():
        (d / rel).write_text(text)
    return d


def rec_fetch(evid: dict[str, Any], markers: dict[str, Any], root: Path) -> Callable[[str], Path | None]:
    """Reconcile's fetch over the given evidence (task -> submit.json, None: the folder without one)."""

    def fetch(tid: str) -> Path | None:
        if tid not in evid:
            return None
        d = root / "2030-01-02" / tid
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
        (d / "leaf.json").write_text(json.dumps(LEAF))
        if evid[tid] is not None:
            (d / "submit.json").write_text(json.dumps(evid[tid]))
        if tid in markers:
            (d / "result-post.json").write_text(json.dumps(markers[tid]))
        return d

    return fetch
