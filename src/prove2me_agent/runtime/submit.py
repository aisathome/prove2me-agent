# SPDX-License-Identifier: Apache-2.0
"""Auto-submit: a proved leaf's submit task, and the submit task itself (prove2me's one POST, behind every check).

Two halves, both in a worker's child (task.py):

1. A proof task (`after_proved`): when a leaf of a plan with `"submit": "auto"` is proved by our full check, its task
   adds one task to the gateway's queue, kind `p2m-submit`, role `submit`, id `<trial>-<leaf id>-submit-<12 hex of the
   proof's sha256>` (a re-run of the same proof makes no second task; a different proof is another). The task carries
   a reference to the proof, never the proof: the proof task's id, its evidence date and folder (`assembly` or the
   task's own), and the sha256 of solution.lean and explanation.md; the evidence is in the store before the task
   exists (the caller syncs first). Not for: a plan without `"submit": "auto"`, calibration leaves, bench tasks, the
   Codex control, a spec without a leaf id. The task's labels are `leaf` and `campaign` (no `trial`: the site's task
   tables leave it out; its verdict reaches the page as the gateway's external result).
2. The submit task (`run`), on a worker that claims kind `p2m-submit` only: its evidence folder raw/<date>/<task>/
   gets the proof's leaf.json, solution.lean, explanation.md and check.json from the proof task's evidence (this
   host's copy, else the store), checked against the task's sha256 and our check's record (check.json: proved, by the
   kernel replay), then our check runs again on that very file (`Recheck`, the Lean check's) before anything is
   posted. Then the submit lock (`SubmitProject`, the harness's: the status must be `active` with an agreement, else
   SubmitRefused; the status is the operator's switch, read at this submission: `ssm_switch`) runs `submit_proof`:
   the theorem still Open in our environment with our statement,
   each platform import Proved and credited, an explanation, never `sorry` and never the Codex control, before the one
   POST; then the verdict. The result goes to the gateway (results.after_submit) and the task completes with outcome
   accepted | rejected | pending | refused | error | closed_elsewhere and the reason in its score.

   A refusal and an `error` (a POST that may have reached prove2me) end the task, never retried. prove2me not
   answering (`Transient`, after the client's own retries) is retried here after TRANSIENT_WAIT_S; after the last the
   task fails (the worker's crash path) and nothing was posted. A final verdict that is prove2me's own transient fault
   (its import parser or token scanner timed out, its disk was full) adds one retry task (`retry_transient`): the same
   proof under `<id>-t1`, which waits RETRY_DELAY_S after the verdict before its checks and its POST.

It never posts twice: submit-intent.json is written (and synced) just before the POST, submit.json right after it
with prove2me's submission id; a second run polls that submission, and one that finds the intent without an id ends
`error` without posting.

The prove2me key is an SSM SecureString (config part "submit": P2M_SUBMIT_KEY_SSM, in P2M_S3_REGION), read by this
child only when it submits, kept in memory (`ssm_key`); the model's sandbox never runs in this process. The submit
switch is two SSM parameters beside it (P2M_SUBMIT_STATUS_SSM, P2M_SUBMIT_AGREEMENT_SSM), read at each submission
(`ssm_switch`): pausing takes effect at the next one, without a release or a restart. It fails closed: a missing
parameter, an SSM error, a status other than `active` or an empty agreement ends the task `refused`.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import shutil
import socket
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, assert_never, cast

from aisathome_harness import aws as HA
from aisathome_harness import queue as HQ
from aisathome_harness import worker as HW
from aisathome_harness.lean import axioms as AX
from aisathome_harness.project import Project, ProjectStatus, Status, SubmitRefused, Task, Workspace

from prove2me_agent.common.prove2me import SUBMIT, Prove2meClient, Transient, no_redirect_transport, redact
from prove2me_agent.runtime import lean_text as LT
from prove2me_agent.runtime import results as R
from prove2me_agent.runtime import store as S

SUBMIT_KIND = "p2m-submit"
ROLE = "submit"
ENV = "0df444a360eaa60ab8c11dca51a86af692955474"  # prove2me's Mathlib revision our checks run against
USER_AGENT = "prove2me-agent-submit/0.1"
TRANSIENT_WAIT_S = (300.0, 900.0, 1800.0)
RETRY_DELAY_S = 1800  # a transient verdict's one retry starts this long after it
RETRIES = 1  # automatic retries per proof
CREATE_RETRY_S = 30.0
CREATE_TRIES = 3  # the retry task's create, against a network failure or a 5xx
POST_WAIT_S = (60.0, 300.0, 900.0)  # a POST refused with 429 or never sent: tried again after these waits
POLL_S = 15.0
POLLS = 120
PROOF_FILES = ("leaf.json", "solution.lean", "explanation.md", "check.json")
REUSE_FILES = ("formalpedia.json", "formalpedia-leaf.json")  # results.reuse_rule reads them
VERIFIED = "kernel-replay-v1"  # the check a proof must have passed (check.json `verified`)
INTENT = "submit-intent.json"
CRASH_FILE = "crash.json"
TRANSIENT_VERDICT = re.compile(
    r"Import parser timed out|Token scanner timed out|No space left on device|\[Errno 28\]|"
    r"Failed to materialize the target's dependencies"
)

Outcome = Literal["accepted", "rejected", "pending", "refused", "error", "closed_elsewhere"]
OUTCOMES: tuple[Outcome, ...] = ("accepted", "rejected", "pending", "refused", "error", "closed_elsewhere")
Json = dict[str, Any]
Log = Callable[[str], None]


def _print(msg: str) -> None:
    print(msg, flush=True)


def sha256(f: Path) -> str | None:
    return hashlib.sha256(f.read_bytes()).hexdigest() if f.exists() else None


def is_submit(spec: Mapping[str, Any] | None) -> bool:
    return (spec or {}).get("role") == ROLE


class Creator(Protocol):
    """What creates a task: the harness's plain QueueClient.create (never a fallback to another kind)."""

    def create(self, task: Json) -> HQ.Reply: ...


def _plain_create(cl: Creator) -> Callable[[Json], tuple[int, Any]]:
    if isinstance(cl, HQ.QueueClient):
        return lambda x: HQ.QueueClient.create(cl, x)
    return cl.create


# ----------------------------------------------------------------------------- 1. the proof task adds the submit task


def skip_reason(spec: Mapping[str, Any], agent: str = "") -> str | None:
    """Why this proof task adds no submit task, or None. `agent`: the coding agent this child runs."""
    if spec.get("submit") != "auto":
        return "the plan's submit is not auto"
    if spec.get("v") != 2 or not spec.get("leaf_id"):
        return "not a v7+ task (spec v2 with a leaf id)"
    if spec.get("bench") or str(spec.get("trial") or "").startswith("bench") or spec.get("ledger_isolate"):
        return "a bench task"  # a bench's trial is bench-<...> (post/approval.py); an isolated ledger is a bench's
    if spec.get("group") == "calibration":
        return "a calibration leaf"
    if agent == "codex" or "codex" in str(spec.get("trial") or ""):
        return "the Codex control"
    return None


def task_id(spec: Mapping[str, Any], sha: str) -> str:
    return f"{spec['trial']}-{spec['leaf_id']}-submit-{sha[:12]}"


def task_title(trial: str, leaf_id: str, leaf: str) -> str:
    return f"prove2me submit {trial} {leaf_id} ({leaf})"[:200]


def write_leaf(proof_dir: Path, lf: Mapping[str, Any], selection: str, fp: Json | None = None) -> None:
    """The leaf record submit_proof reads, beside an assembly's proof (the assembly's folder has none of its own)."""
    rec = {k: v for k, v in lf.items() if k not in ("seed_text", "v5_blocks", "v5_lines")}
    rec["selection"] = selection
    if fp is not None:
        rec["fp"] = fp
    proof_dir.mkdir(parents=True, exist_ok=True)
    (proof_dir / "leaf.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1) + "\n")


def task_record(spec: Mapping[str, Any], proof_dir: Path, raw: Path) -> Json:
    sol = sha256(proof_dir / "solution.lean")
    if sol is None:
        raise ValueError("no solution.lean beside the proof")
    rel = "" if proof_dir == raw else str(proof_dir.relative_to(raw))
    sp: Json = {
        "v": spec["v"],
        "role": ROLE,
        "trial": spec["trial"],
        "leaf": spec["leaf"],
        "leaf_id": spec["leaf_id"],
        "selection": spec["selection"],
        "theorem": spec.get("theorem"),
        "scaffold": spec["scaffold"],
        "group": spec.get("group"),
        **({"bundle": spec["bundle"]} if spec.get("bundle") else {}),
        "proof": {
            "task": spec["task"],
            "date": spec["date"],
            "dir": rel,
            "solution_sha256": sol,
            "explanation_sha256": sha256(proof_dir / "explanation.md"),
        },
    }
    return {
        "id": task_id(spec, sol),
        "kind": SUBMIT_KIND,
        "role": ROLE,
        "title": task_title(spec["trial"], spec["leaf_id"], spec["leaf"]),
        "labels": {"leaf": spec["leaf_id"], "campaign": spec["trial"]},
        "parent": spec["task"],
        "spec": sp,
        "created_by": "prove2me-auto",
        "order": 0,
        "max_tries": 3,
    }


def after_proved(
    spec: Mapping[str, Any],
    proof_dir: Path,
    raw: Path,
    client: Creator,
    agent: str = "",
    sleep: Callable[[float], None] = time.sleep,
    log: Log = _print,
) -> Json:
    """The proof task's step (after its evidence is synced): add the submit task. Never raises; what happened
    (`skipped`, or the task id and `state` created | exists, or `error`) for the proof task's score."""
    why = skip_reason(spec, agent)
    if why:
        return {"skipped": why}
    if not (Path(proof_dir) / "solution.lean").exists():
        return {"skipped": "no solution.lean beside the proof"}
    try:
        t = task_record(spec, Path(proof_dir), Path(raw))
    except (KeyError, ValueError, OSError) as e:
        log(f"[{spec.get('task')}] auto-submit: no task ({type(e).__name__}: {e})")
        return {"error": f"{type(e).__name__}"}
    create = _plain_create(client)
    try:
        try:
            code, body = create(t)
        except OSError:
            sleep(CREATE_RETRY_S)  # once more: a create is idempotent by its id
            code, body = create(t)
    except OSError as e:
        log(
            f"[{t['id']}] auto-submit: gateway unreachable ({type(e).__name__}). The task may exist anyway: look it up "
            "in the queue before submitting the proof by hand, or both may post it"
        )
        return {"task": t["id"], "error": "gateway unreachable"}
    except Exception as e:  # noqa: BLE001 - the proof task's result must not be lost for this
        log(f"[{t['id']}] auto-submit: no task ({type(e).__name__}: {str(e)[:200]})")
        return {"task": t["id"], "error": type(e).__name__}
    if code in (200, 201):
        log(f"[{t['id']}] auto-submit task {'created' if code == 201 else 'exists'}")
        return {"task": t["id"], "state": "created" if code == 201 else "exists"}
    log(
        f"[{t['id']}] auto-submit: create HTTP {code} {HQ.error_text(body)[:200]} "
        f"(a gateway without kind {SUBMIT_KIND}?)"
    )
    return {"task": t["id"], "error": f"HTTP {code}"}


# ----------------------------------------------------------------------------- the prove2me key


class SsmMissing(RuntimeError):
    """The SSM parameter does not exist (ParameterNotFound)."""


def ssm_get(
    name: str,
    region: str,
    creds: HA.Credentials | None = None,
    opener: Callable[[urllib.request.Request], bytes] | None = None,
    clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    decrypt: bool = True,
) -> str:
    """The SSM parameter `name`'s value, stripped (SigV4, the instance role's credentials). Raises SsmMissing for a
    parameter that does not exist and RuntimeError for any other failure, naming the parameter, never its value."""
    return str(ssm_parameter(name, region, creds, opener, clock, decrypt)["Value"]).strip()


def ssm_parameter(
    name: str,
    region: str,
    creds: HA.Credentials | None = None,
    opener: Callable[[urllib.request.Request], bytes] | None = None,
    clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    decrypt: bool = True,
) -> Json:
    """The SSM parameter `name` as GetParameter answers it (`Value`, `LastModifiedDate`, ...); errors as ssm_get's."""
    ak, sk, tok = (creds or HA.Credentials()).get()
    body = json.dumps({"Name": name, "WithDecryption": decrypt}).encode()
    host = f"ssm.{region}.amazonaws.com"
    now = clock()
    amz, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    h = {
        "content-type": "application/x-amz-json-1.1",
        "host": host,
        "x-amz-date": amz,
        "x-amz-target": "AmazonSSM.GetParameter",
    }
    if tok:
        h["x-amz-security-token"] = tok
    names = sorted(h)
    canon = "\n".join(
        [
            "POST",
            "/",
            "",
            "".join(f"{k}:{h[k]}\n" for k in names),
            ";".join(names),
            hashlib.sha256(body).hexdigest(),
        ]
    )
    scope = f"{day}/{region}/ssm/aws4_request"
    sts = "\n".join(["AWS4-HMAC-SHA256", amz, scope, hashlib.sha256(canon.encode()).hexdigest()])
    k = ("AWS4" + sk).encode()
    for part in (day, region, "ssm", "aws4_request"):
        k = hmac.new(k, part.encode(), hashlib.sha256).digest()
    sig = hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()
    h["authorization"] = f"AWS4-HMAC-SHA256 Credential={ak}/{scope}, SignedHeaders={';'.join(names)}, Signature={sig}"
    req = urllib.request.Request(
        f"https://{host}/", data=body, method="POST", headers={k: v for k, v in h.items() if k != "host"}
    )
    try:
        raw = opener(req) if opener is not None else _ssm_open(req)
        param = json.loads(raw)["Parameter"]
        if not isinstance(param, dict) or "Value" not in param:
            raise KeyError("Value")
        return cast(Json, param)
    except urllib.error.HTTPError as e:
        if e.code == 400 and _aws_error_type(e) == "ParameterNotFound":
            raise SsmMissing(f"SSM GetParameter {name}: HTTP 400 ParameterNotFound") from None
        raise RuntimeError(f"SSM GetParameter {name}: HTTP {e.code}") from None
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise RuntimeError(f"SSM GetParameter {name}: {type(e).__name__}") from None


def _aws_error_type(e: urllib.error.HTTPError) -> str:
    """The `__type` of an AWS JSON error body (`ParameterNotFound`), or ''."""
    try:
        doc: Any = json.loads(e.read() or b"{}")
    except (OSError, ValueError):
        return ""
    t = cast(Json, doc).get("__type") if isinstance(doc, dict) else None
    return str(t).rsplit("#", 1)[-1] if t else ""


def ssm_key(
    name: str,
    region: str,
    creds: HA.Credentials | None = None,
    opener: Callable[[urllib.request.Request], bytes] | None = None,
    clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
) -> Callable[[], str]:
    """A key source: the SSM SecureString `name`, decrypted, read (SigV4, the instance role's credentials) when the
    token is first needed; kept in memory only. Raises RuntimeError naming the parameter, never its value."""

    def get() -> str:
        return ssm_get(name, region, creds, opener, clock)

    return get


# ----------------------------------------------------------------------------- the submit switch

Switch = Callable[[], ProjectStatus]
STATUSES = {s.value: s for s in Status}
NO_AGREEMENT = frozenset({"none", "no", "-", "n/a"})  # the harness's words for no agreement (project.py)


def ssm_switch(
    status_name: str,
    agreement_name: str,
    region: str,
    creds: HA.Credentials | None = None,
    opener: Callable[[urllib.request.Request], bytes] | None = None,
    clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
) -> Switch:
    """The operator's submit switch: the status (`active`, `paused`, `local-only`, `ended`) and the recorded agreement,
    two SSM parameters read on every call (each submission). Fails closed: a missing parameter, an SSM error, an unknown
    status or an empty agreement raise SubmitRefused, naming the parameter."""

    def read(name: str) -> str:
        try:
            return ssm_get(name, region, creds, opener, clock)
        except SsmMissing:
            raise SubmitRefused(f"the submit switch {name} is not set (SSM)") from None
        # the instance role's credentials can fail in more ways than ssm_get's own (the metadata service, the CLI)
        except Exception as e:  # noqa: BLE001 - any failure to read the switch is a refusal, never a post
            raise SubmitRefused(f"the submit switch {name} could not be read: {str(e)[:200]}") from None

    def switch() -> ProjectStatus:
        raw = read(status_name)
        st = STATUSES.get(raw.lower())
        if st is None:
            raise SubmitRefused(f"the submit switch {status_name} is {raw[:40]!r}, not one of {', '.join(STATUSES)}")
        if st is not Status.ACTIVE:
            return ProjectStatus(st)
        agreement = read(agreement_name)
        first = (agreement.split() or [""])[0].lower().strip("(),;:.")
        if not agreement or agreement.lower() in NO_AGREEMENT or first in NO_AGREEMENT:
            raise SubmitRefused(f"no maintainers' agreement is recorded in {agreement_name} (SSM)")
        return ProjectStatus(st, agreement=agreement)

    return switch


def _ssm_open(req: urllib.request.Request) -> bytes:  # pragma: no cover - the network
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


# ----------------------------------------------------------------------------- the checks and the POST


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def statement_of(lean: str) -> str:
    """The binders and type of the target theorem, without the proof (`:= by sorry`)."""
    m = re.search(r"theorem\s+\S+(.*?):=\s*by", lean, re.S)
    return norm(m.group(1)) if m else ""


def states_leaf(leaf: Mapping[str, Any], solution: str) -> bool:
    """Whether the solution's top-level `theorem solution` states the leaf's theorem in the same words: binders and
    type equal as text, comments blanked and whitespace normalised (`norm`, as the mirror's statement is compared with
    prove2me's)."""
    ours = LT.target_statement(str(leaf.get("formal_statement") or ""))
    theirs = LT.solution_statement(solution)
    if ours is None or theirs is None or not ours.strip():
        return False
    return norm(ours) == norm(theirs)


def other_statement(check: Mapping[str, Any], leaf: Mapping[str, Any], solution: Path) -> str | None:
    """Why a proved, verified check does not show that the solution proves the leaf's statement as written, or None
    when it does. The kernel replay passes a solution whose type is the target's: the same expression
    (`same_expr` true), or equal by the kernel's definitional equality (`same_expr` false). The second is what a
    statement with a tactic block in it gives (`Fin.castLE (by omega) j`: the proof term is elaborated once in the
    target's module and once in the solution's), and also what a solution that restates the theorem in other words
    gives. So with `same_expr` false the solution must state the leaf's statement in the same words (`states_leaf`)."""
    if check.get("same_expr") is not False:
        return None
    try:
        same = states_leaf(leaf, solution.read_text())
    except (OSError, ValueError):
        same = False
    if same:
        return None
    return (
        "the solution's type equals the target's by the kernel but is not the same expression (same_expr: false), "
        "and `theorem solution` does not state the leaf's statement in the same words"
    )


def codex_control(d: Path, leaf: Mapping[str, Any]) -> str | None:
    """Why `d` is the Codex ceiling control's, which is never submitted: a CODEX_CONTROL marker in it or above it, a
    leaf from a Codex trial, or a leaf run by the Codex agent."""
    for x in [d.resolve(), *d.resolve().parents]:
        if (x / "CODEX_CONTROL").exists():
            return f"{x / 'CODEX_CONTROL'} exists"
    if "codex" in str(leaf.get("trial") or "") or "codex" in str(leaf.get("id") or ""):
        return f"leaf {leaf.get('id')} of trial {leaf.get('trial')}"
    return None


def platform_imports(solution: str, fp: Mapping[str, Any] | None) -> tuple[list[Json], list[str]]:
    """(the Formalpedia imports of the solution, with their names from `fp`; the modules not in `fp`), found as our
    full check finds them: comments blanked first."""
    code = AX.blank_comments(solution)
    mods = list(dict.fromkeys(m.group(1) for m in re.finditer(AX._KW + r"import\s+(Theorems\.\S+)", code)))  # pyright: ignore[reportPrivateUsage] - the check's own keyword guard
    listed: list[Json] = (fp or {}).get("imports") or []
    by: dict[str, Json] = {i["module"]: i for i in listed}
    return [by[m] for m in mods if m in by], [m for m in mods if m not in by]


def has_sorry(solution: str) -> bool:
    """`sorry` in the solution's code, comments blanked first (a `sorry` in a comment is not one)."""
    return bool(re.search(r"\bsorry\b", AX.blank_comments(solution)))


def credits_missing(expl: str, imports: list[Json]) -> list[str]:
    """The imports `expl` does not credit: each needs its name (in full or its last component) and, when known, its
    author (prove2me's rule: "uses <name> by <author>")."""
    out: list[str] = []
    for i in imports:
        name = str(i.get("name") or i.get("module") or "")
        named = name in expl or name.rsplit(".", 1)[-1] in expl
        if not named or (i.get("author") and str(i["author"]) not in expl):
            out.append(name)
    return out


def verdict_text(v: Mapping[str, Any] | None) -> str | None:
    """prove2me's verdict as one line: `STATUS: message`, or the status alone; None without one."""
    v = v or {}
    st = str(v.get("status") or "").strip()
    if not st:
        return None
    msg = " ".join(str(v.get("error_message") or "").split())
    return f"{st}: {msg}" if msg else st


def transient_verdict(v: Mapping[str, Any] | None) -> str | None:
    """The transient fault a final verdict names (TRANSIENT_VERDICT), or None."""
    v = v or {}
    st = str(v.get("status") or "")
    if not st or st in ("ACCEPTED", "PENDING", "SKETCH_ACCEPTED"):
        return None
    m = TRANSIENT_VERDICT.search(str(v.get("error_message") or ""))
    return m.group(0) if m else None


def import_proved(c: Prove2meClient, name: str) -> Json:
    """The API's word now on an imported theorem."""
    st, r = c.get("/theorems?" + urllib.parse.urlencode({"theorem_name": name, "include_deprecated": "true"}))
    listed: list[Json] = r.get("theorems") or []
    rows = [t for t in listed if t.get("theorem_name") == name]
    t: Json = rows[0] if len(rows) == 1 else {}
    ok = (
        st == 200 and t.get("status") == "Proved" and not t.get("deprecated_at") and t.get("mathlib_rev") in (None, ENV)
    )
    return {
        "name": name,
        "http": st,
        "status": t.get("status"),
        "deprecated_at": t.get("deprecated_at"),
        "mathlib_rev": t.get("mathlib_rev"),
        "rows": len(rows),
        "ok": ok,
    }


def theorem_file(name: str) -> Path:
    return Path("Theorems") / ("Thm_" + name.replace(".", "_") + ".lean")


def mirror_for(leaf: Mapping[str, Any], raw_root: Path) -> tuple[Path, str]:
    """(the mirror to compare the statement with, why that one): the leaf's selection's when it holds the theorem's
    file, else the newest raw/*/mirror that does. FileNotFoundError when none."""
    thm = theorem_file(str(leaf["theorem_name"]))
    sel = leaf.get("selection")
    if sel:
        m = raw_root / str(sel) / "mirror"
        if (m / thm).exists():
            return m, f"the leaf's selection {sel}"
    for m in sorted(raw_root.glob("*/mirror"), key=lambda p: p.parent.name, reverse=True):
        if (m / thm).exists():
            return m, "the newest mirror with the theorem's file"
    raise FileNotFoundError(f"no mirror under {raw_root} has {thm}")


def post_verify(c: Prove2meClient, theorem_id: str, solution: bytes, explanation: str) -> tuple[int, Json]:
    """POST /verify once: (HTTP status, redacted body). 0 with {"error", "sent": False} when the request never left
    (connection refused, no name); -1 with {"error", "sent": None} when it may have reached prove2me (a timeout, a
    connection cut after sending): the caller must not post again then."""
    b = "----p2m" + uuid.uuid4().hex
    parts: list[bytes] = []
    for name, val in (("theorem_id", theorem_id), ("explanation", explanation)):
        parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{val}\r\n'.encode())
    parts.append(
        f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="solution.lean"\r\n'
        f"Content-Type: text/plain\r\n\r\n".encode()
        + solution
        + b"\r\n"
    )
    parts.append(f"--{b}--\r\n".encode())
    c.token()  # outside the try: prove2me not answering the refresh is Transient, before anything is sent
    try:
        code, body = c.post("/verify", b"".join(parts), f"multipart/form-data; boundary={b}", 120)
    except urllib.error.URLError as e:
        r: object = e.reason
        if isinstance(r, (ConnectionRefusedError, socket.gaierror)):
            return 0, {"error": type(r).__name__, "sent": False}
        return -1, {"error": type(r).__name__ if isinstance(r, BaseException) else str(r)[:200], "sent": None}
    except (TimeoutError, OSError, ValueError) as e:
        return -1, {"error": type(e).__name__, "sent": None}
    if not 200 <= code < 300:
        return code, {"error": body[:500].decode(errors="replace")}
    try:
        got: Any = redact(json.loads(body))
    except ValueError as e:  # sent, then no readable answer
        return -1, {"error": type(e).__name__, "sent": None}
    return code, cast(Json, got) if isinstance(got, dict) else {"answer": got}


def result_of(out: Mapping[str, Any]) -> str:
    """accepted | rejected | pending | error | refused | closed_elsewhere | dry_run, from a submit.json."""
    if out.get("result"):
        return str(out["result"])
    verdict: Mapping[str, Any] = out.get("verdict") or {}
    v = verdict.get("status")
    if v == "ACCEPTED":
        return "accepted"
    if v and v != "PENDING":
        return "rejected" if v in ("REJECTED", "SKETCH_ACCEPTED") else "error"
    return "pending" if out.get("submitted") else "refused"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


@dataclass(frozen=True, kw_only=True)
class Proof:
    """What a submission posts, read from the task's folder and passed by every check that needs no request."""

    theorem_id: str
    theorem_name: str
    solution: bytes
    explanation: str
    imports: list[Json]  # the proved Formalpedia imports the solution uses
    statement: str  # the theorem's statement in our mirror


@dataclass(frozen=True)
class Refusal:
    """Why nothing is posted, and submit.json's `code` for it."""

    code: int
    reason: str


# What prove2me shows of the theorem and its imports just before a post (`standing`).
Standing = Literal["import_not_proved", "closed_elsewhere", "not_open", "open"]


def _refused(say: Log, code: int, reason: str) -> Json:
    say(f"refused: {reason}")
    return {"submitted": False, "result": "refused", "reason": reason, "code": code}


def earlier_record(d: Path, dry_run: bool) -> Json | None:
    """submit.json of an earlier run in this folder. A dry run reads none (and writes none)."""
    f = d / "submit.json"
    return json.loads(f.read_text()) if f.exists() and not dry_run else None


def settled_before(prev: Json | None) -> Json | None:
    """The result an earlier run's record ends with, when its submission has a final verdict; None for no record,
    nothing submitted, or a verdict still pending."""
    done = result_of({**prev, "result": None}) if prev and prev.get("submitted") else None
    if not (prev and done and done != "pending"):
        return None
    return {
        **prev,
        "result": done,
        "code": 0 if done == "accepted" else 5,
        **({"reason": verdict_text(prev.get("verdict"))} if done in ("rejected", "error") else {}),
    }


def lost_post(d: Path, prev: Json | None, dry_run: bool) -> Json | None:
    """The result of a run that finds an intent and no submission id: a POST may have reached prove2me before a
    stop, so this run ends `error` and posts nothing. None when there is no such intent."""
    prev_post: Mapping[str, Any] = (prev or {}).get("verify_post") or {}
    posted = bool(prev and prev.get("submitted") and prev_post.get("submission_id"))
    if posted or not (d / INTENT).exists() or dry_run:
        return None
    return {
        "submitted": None,
        "result": "error",
        "code": 4,
        "reason": "a post may have reached prove2me before a stop (submit-intent.json, no submission id): "
        "check the account's submissions; nothing is posted again",
    }


def read_proof(d: Path, raw_root: Path, say: Log) -> Proof | Refusal:
    """The folder's proof, behind the checks that need no request, in this order: never the Codex control, an
    explanation, no `sorry` and no platform import other than a proved Formalpedia one, every import credited, a
    mirror that holds the theorem's statement."""
    leaf: Json = json.loads((d / "leaf.json").read_text())
    why = codex_control(d, leaf)
    if why:
        return Refusal(2, f"the Codex ceiling control is never submitted ({why})")
    tid, name = leaf["theorem_id"], leaf["theorem_name"]
    solution = (d / "solution.lean").read_bytes()
    ex = d / "explanation.md"
    if not ex.exists():
        return Refusal(2, f"no explanation ({ex}; the proof task writes explanation.md beside a proof)")
    say(f"explanation: {ex}")
    expl = ex.read_text()
    imports, unknown = platform_imports(solution.decode(), leaf.get("fp"))
    if has_sorry(solution.decode()) or unknown:
        return Refusal(
            2,
            "solution has sorry or imports a platform theorem that is not a proved Formalpedia import"
            + (f" ({', '.join(unknown)})" if unknown else ""),
        )
    missing = credits_missing(expl, imports)
    if missing:
        return Refusal(
            2, 'the explanation does not credit each import ("uses <name> by <author>"): ' + ", ".join(missing)
        )
    try:
        mdir, mwhy = mirror_for(leaf, raw_root)
    except FileNotFoundError as e:
        return Refusal(2, str(e))
    say(f"mirror: {mdir} ({mwhy})")
    ours = statement_of((mdir / theorem_file(name)).read_text())
    return Proof(
        theorem_id=tid, theorem_name=name, solution=solution, explanation=expl, imports=imports, statement=ours
    )


def write_record(d: Path, out: Mapping[str, Any], sync: Callable[[], bool] | None) -> None:
    """submit.json: the record without this run's `result`, `reason` and `code`; then the sync."""
    keep = {k: v for k, v in out.items() if k not in ("result", "reason", "code")}
    (d / "submit.json").write_text(json.dumps(keep, indent=1) + "\n")
    if sync:
        sync()


def submission_id(out: Mapping[str, Any]) -> str | None:
    """The submission the record's POST made, or None: nothing was submitted yet."""
    vp: Mapping[str, Any] = out.get("verify_post") or {}
    return vp.get("submission_id") if out.get("submitted") else None


def look_before(c: Prove2meClient, proof: Proof, out: Json, out_log: Log) -> Json:
    """The requests before a post: the theorem as prove2me shows it now (returned; the record's `before`) and its
    word on each import (`imports`). An earlier look's findings leave the record first."""
    out["at"] = _now()
    for k in ("closed_elsewhere", "seen_status"):  # an earlier preflight's: this one reads the status again
        out.pop(k, None)
    st, th = c.get(f"/theorems/{proof.theorem_id}")
    t: Json = th.get("theorem", th)
    live = statement_of(str(t.get("formal_statement", "")) + " := by")  # the field holds no proof
    out["before"] = {
        "http": st,
        "status": t.get("status"),
        "mathlib_rev": t.get("mathlib_rev"),
        "statement_matches_mirror": bool(live) and live == proof.statement,
    }
    out_log(json.dumps(out["before"]))
    out["imports"] = [import_proved(c, str(i["name"])) for i in proof.imports]
    if proof.imports:
        out_log(json.dumps(out["imports"]))
    return t


def standing(before: Mapping[str, Any], t: Mapping[str, Any], imports: list[Json]) -> Standing:
    """What `look_before` found, as one word: an import that is not Proved now; the theorem closed by someone else
    (our statement, our environment, a status other than Open); not open to us for any other reason (no answer, no
    status, another environment, another statement); or open."""
    if not all(x["ok"] for x in imports):
        return "import_not_proved"
    st = before["http"]
    same_env = t.get("mathlib_rev") in (None, ENV)
    ours = before["statement_matches_mirror"]
    if st == 200 and t.get("status") and str(t["status"]).lower() != "open" and same_env and ours:
        return "closed_elsewhere"
    if st != 200 or str(t.get("status", "")).lower() != "open" or not same_env or not ours:
        return "not_open"
    return "open"


def stopped_before_post(out: Json, t: Mapping[str, Any], found: Standing, say: Log) -> bool:
    """True when what prove2me shows ends the run before any post, with the record's result saying why."""
    match found:
        case "import_not_proved":
            out.update(
                _refused(
                    say, 3, "an imported platform theorem is not Proved (or deprecated, or another environment) now"
                )
            )
            return True
        case "closed_elsewhere":
            out["closed_elsewhere"] = {"status": t["status"], "at": out["at"]}
            out.update(
                submitted=False,
                result="closed_elsewhere",
                code=7,
                seen_status=t["status"],
                reason=f"closed elsewhere: prove2me shows the theorem {t['status']} before our post; nothing posted",
            )
            say(out["reason"])
            return True
        case "not_open":
            out.update(
                _refused(
                    say,
                    3,
                    f"theorem not open (status {t.get('status')}, HTTP {out['before']['http']}), other environment, "
                    "or statement changed",
                )
            )
            return True
        case "open":
            return False
        case _:
            assert_never(found)


def write_intent(d: Path, solution: bytes) -> None:
    """submit-intent.json: a POST of this solution is about to be made."""
    intent = {"at": _now(), "solution_sha256": hashlib.sha256(solution).hexdigest()}
    (d / INTENT).write_text(json.dumps(intent) + "\n")


def clear_intent(d: Path) -> None:
    """The intent withdrawn: only where it is certain that nothing was posted."""
    (d / INTENT).unlink(missing_ok=True)


def post_under_intent(
    d: Path,
    c: Prove2meClient,
    proof: Proof,
    out: Json,
    *,
    sync: Callable[[], bool] | None,
    sleep: Callable[[float], None],
    say: Log,
    out_log: Log,
) -> tuple[int, str | None]:
    """The one POST: (its HTTP status as `post_verify` gives it, the submission id or None), the answer in the
    record's `verify_post`. Each try keeps this order, and no step moves:

    1. the token, so that prove2me not answering its refresh is Transient with no intent left behind;
    2. the intent, written;
    3. the intent, synced to where another host looks: if that fails the intent is withdrawn and the run is
       Transient, with nothing posted;
    4. the POST.

    Then: a submission id, or an answer that may mean it was sent (-1), ends the tries with the intent in place; a
    POST that was certainly not made (never sent, or HTTP 429) withdraws the intent and is tried again after each of
    POST_WAIT_S; any other answer ends the tries (the caller withdraws the intent for a 4xx: `post_failed`). The
    caller saves the record right after."""
    st: int = 0
    sid: str | None = None
    for wait in (*POST_WAIT_S, None):
        c.token()
        write_intent(d, proof.solution)
        if sync and sync() is False:
            clear_intent(d)
            raise Transient("the submit intent could not be saved to the store; nothing posted")
        st, r = post_verify(c, proof.theorem_id, proof.solution, proof.explanation)
        out["verify_post"] = {"http": st, **r}
        out_log(json.dumps(out["verify_post"])[:400])
        sid = r.get("submission_id")
        if sid or st == -1:
            break  # posted, or perhaps posted: never again
        if st in (0, 429) and wait is not None:
            clear_intent(d)  # not posted: the next try may post
            say(f"POST /verify: {'not sent' if st == 0 else 'HTTP 429'}; again in {wait:g} s")
            sleep(wait)
            continue
        break
    return st, sid


def post_failed(d: Path, st: int) -> Json:
    """The result of a POST that gave no submission id. A 4xx is prove2me's refusal: nothing was posted, and the
    intent is withdrawn. After anything else the post may have reached prove2me, and the intent stays."""
    refused_by_p2m = 400 <= st < 500  # prove2me said no (4xx): nothing was posted
    if refused_by_p2m:
        clear_intent(d)
    return {
        "result": "error",
        "code": 4,
        "reason": (
            f"POST /verify: HTTP {st}, refused by prove2me"
            if refused_by_p2m
            else f"the post may have reached prove2me (HTTP {st}, no submission id): check the "
            "account's submissions; nothing is posted again"
        ),
    }


def await_verdict(
    c: Prove2meClient,
    sid: str,
    out: Json,
    *,
    polls: int,
    poll_s: float,
    sleep: Callable[[float], None],
    out_log: Log,
) -> None:
    """The submission's verdict, polled at most `polls` times: the record's `verdict` once it is not PENDING."""
    for _ in range(polls):
        sleep(poll_s)
        st, v = c.get(f"/verify?submission_id={sid}")
        if v.get("status") and v["status"] != "PENDING":
            out["verdict"] = {"http": st, **v}
            break
    out_log(json.dumps(out.get("verdict", {"status": f"still PENDING after {polls * poll_s / 60:.0f} min"}))[:600])


def conclude(out: Json) -> None:
    """The record's `result` and `code` from its verdict, and prove2me's words as the `reason` of a rejection."""
    res = result_of(out)
    out.update(result=res, code=0 if res == "accepted" else 5)
    if res in ("rejected", "error") and verdict_text(out.get("verdict")):
        out["reason"] = verdict_text(out["verdict"])


def submit_proof(
    d: Path,
    *,
    client: Prove2meClient,
    raw_root: Path,
    dry_run: bool = False,
    log: Log = _print,
    out_log: Log = _print,
    sync: Callable[[], bool] | None = None,
    poll_s: float = POLL_S,
    polls: int = POLLS,
    sleep: Callable[[float], None] = time.sleep,
) -> Json:
    """The checks, then (not `dry_run`) the POST and the verdict; submit.json's record with `result`, `reason` (for
    refused, closed_elsewhere and error) and `code`. Writes `d`/submit.json once a request was made; `sync()` after
    each state file (False before the POST: nothing posted, Transient). Raises Transient when prove2me did not answer
    a GET after its retries.

    The order of the state files is what keeps a proof from being posted twice, on this host or another:

        an earlier run's record or intent  ->  that run's result, or `error`: nothing is posted
        the checks, the theorem and its imports as prove2me shows them now
        the intent, written and synced     (`post_under_intent`)
        the POST
        submit.json, written and synced    with the submission id, before the verdict is waited for
        the verdict
        submit.json, written and synced    again, whatever ended the run after a request was made
    """
    say = log
    prev = earlier_record(d, dry_run)
    settled = settled_before(prev)
    if settled is not None:
        say(f"already submitted: {settled['result']} ({d / 'submit.json'})")
        return settled
    lost = lost_post(d, prev, dry_run)
    if lost is not None:
        return lost
    proof = read_proof(d, raw_root, say)
    if isinstance(proof, Refusal):
        return _refused(say, proof.code, proof.reason)
    c = client
    out: Json = prev or {
        "leaf": d.name,
        "theorem_id": proof.theorem_id,
        "theorem_name": proof.theorem_name,
        "at": _now(),
    }

    def save() -> None:
        if not dry_run:
            write_record(d, out, sync)

    try:
        sid = submission_id(out)
        if not sid:
            t = look_before(c, proof, out, out_log)
            if stopped_before_post(out, t, standing(out["before"], t, out["imports"]), say):
                return out
            if dry_run:
                out.update(submitted=False, result="dry_run", code=0)
                out_log("dry run: all checks passed, nothing submitted")
                return out
            st, sid = post_under_intent(d, c, proof, out, sync=sync, sleep=sleep, say=say, out_log=out_log)
            out["submitted"] = bool(sid)
            if not sid:
                out.update(post_failed(d, st))
                save()
                return out
            save()  # the submission id is recorded before the wait
        await_verdict(c, sid, out, polls=polls, poll_s=poll_s, sleep=sleep, out_log=out_log)
        conclude(out)
        return out
    finally:
        out["requests"] = c.requests
        c.close()
        if not dry_run and (out.get("before") or out.get("verify_post")):
            save()


class SubmitProject(Project):
    """The project's submit lock (the harness's `Project.submit`: the status must be `active` with an agreement, else
    SubmitRefused) around `submit_proof`. The status is `switch`'s (`ssm_switch` on a runner), read at each
    submission; the harness's project file is not read."""

    def __init__(self, switch: Switch) -> None:
        super().__init__(Path(os.devnull))  # the harness's PROJECT.md path: unused, `status` is the switch's
        self.switch = switch
        self.submit_opts: Json = {}

    @property
    def status(self) -> ProjectStatus:
        return self.switch()

    def _submit(self, task: Task, ws: Workspace) -> Json:
        return submit_proof(ws.raw, **self.submit_opts)


# ----------------------------------------------------------------------------- 2. the submit task


class Recheck(Protocol):
    """Our full check run again on a folder's solution.lean before anything is posted (the Lean check's, W6):
    {"outcome": "proved" | ..., "verified": VERIFIED, "same_expr", "detail"}; {"outcome": "error", "detail"} when
    this host cannot run it (no Lean environment, the leaf's definitions not here). Its record goes to `out`."""

    def __call__(self, leaf: Mapping[str, Any], solution: Path, out: Path) -> Mapping[str, Any]: ...


def no_recheck(leaf: Mapping[str, Any], solution: Path, out: Path) -> Mapping[str, Any]:
    """The stand-in until the Lean check is wired in: the task goes back to the queue (nothing is refused or posted)."""
    raise HW.GiveBack(
        f"no Lean check in this build to run our check again on {solution.name} of {leaf.get('id')} ({out})"
    )


def sync(st: S.Store | None, d: Path, work: Path, task: str, date: str, log: Log = _print) -> bool:
    """The submit folder to the store (evidence/<task>/); False (logged) when that failed."""
    if st is None:
        return True
    try:
        S.sync_evidence(st, S.Paths(raw=d, tree=d, run=d, work=work, task=task), date, log=log)
        return True
    except (S.StoreError, OSError) as e:
        log(f"[{task}] evidence sync failed: {type(e).__name__}: {str(e)[:200]}")
        return False


def folder(spec: Mapping[str, Any], st: S.Store | None, root: Path, log: Log = _print) -> Path:
    """The submit task's folder: its own evidence back from the store when another host began it, else
    raw/<date>/<task>."""
    if st is not None:
        got = S.fetch_evidence(st, spec["task"], root, log=log)
        if got:
            return got[0]
    d = root / spec["date"] / spec["task"]
    d.mkdir(parents=True, exist_ok=True)
    return d


PROOF_TASK = re.compile(r"[a-z0-9][a-z0-9.-]*-p2m-[0-9a-f]{6}-[a-z0-9-]+")  # the spec's proof.task
PROOF_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
PROOF_DIR_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")


def proof_ref_ok(p: Mapping[str, Any]) -> bool:
    """Whether the spec's proof reference names a folder inside the proof task's evidence: a task id, a date, and a
    `dir` of plain relative names (no absolute path, no `..`)."""
    task, date, sub = p.get("task"), p.get("date"), p.get("dir", "")
    if not (isinstance(task, str) and PROOF_TASK.fullmatch(task) and isinstance(date, str)):
        return False
    if not PROOF_DATE.fullmatch(date) or not isinstance(sub, str):
        return False
    return sub == "" or all(PROOF_DIR_PART.fullmatch(x) for x in sub.split("/"))


def _inside(base: Path, sub: str) -> Path | None:
    """base/sub when it resolves inside base (a symlink out of it is refused too), else None."""
    got = base / sub
    return got if got.resolve().is_relative_to(base.resolve()) else None


def proof_source(spec: Mapping[str, Any], st: S.Store | None, root: Path, log: Log = _print) -> Path | None:
    """The proof task's folder with the proof (this host's evidence, else fetched from the store), or None. The
    reference must pass `proof_ref_ok` (the caller checks it) and the folder stay inside the task's evidence."""
    p = spec["proof"]
    sub: str = p.get("dir", "")
    local = _inside(root / p["date"] / p["task"], sub)
    if local is not None and (local / "solution.lean").exists():
        return local
    if st is not None:
        got = S.fetch_evidence(st, p["task"], root, log=log)
        there = _inside(got[0], sub) if got else None
        if there is not None and (there / "solution.lean").exists():
            return there
    return None


def result(
    spec: Mapping[str, Any],
    d: Path,
    work: Path,
    outcome: str,
    reason: str | None = None,
    out: Mapping[str, Any] | None = None,
    posted: bool | None = None,
    retry: Json | None = None,
) -> Json:
    out = out or {}
    rel = d.relative_to(work) if d.is_relative_to(work) else d
    v: Json = out.get("verdict") or {}
    vt = verdict_text(v)
    if not reason and outcome in ("rejected", "error") and vt:
        reason = vt
    score: Json = {
        "id": spec["task"],
        "leaf": spec["leaf"],
        "leaf_id": spec["leaf_id"],
        "trial": spec["trial"],
        "role": ROLE,
        "outcome": outcome,
        "proof_task": spec["proof"]["task"],
        "verdict": v.get("status"),
        "verdict_text": (vt or "")[:500] or None,
        "reason": (reason or "")[:500] or None,
        "requests": out.get("requests"),
        "result_posted": posted,
        "detail": ((vt or reason or "")[:500] or None),
    }
    if out.get("seen_status"):
        score["seen_status"] = out["seen_status"]
    if posted is False:
        score["result_post_error"] = str((R.read_marker(d) or {}).get("error") or "not posted")[:300]
    if retry:
        score["retry"] = retry
    return {
        "outcome": outcome,
        "checks_passed": outcome == "accepted",
        "score": score,
        "steps": 0,
        "prompt_tokens": 0,
        "cached_tokens": 0,
        "completion_tokens": 0,
        "model_min": 0,
        "awake_min": 0,
        "raw_ref": str(rel),
    }


def wait_until(
    spec: Mapping[str, Any],
    log: Log = _print,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
) -> None:
    """A transient verdict's retry task waits for its `not_before` (epoch seconds) before its checks and its POST."""
    nb = spec.get("not_before")
    if not isinstance(nb, (int, float)) or isinstance(nb, bool):
        return
    left = float(nb) - clock()
    if left > 0:
        log(f"[{spec.get('task')}] a retry after prove2me's transient fault: waiting {left / 60:.0f} min first")
        sleep(left)


def retry_id(task: str) -> str:
    """The automatic retry's id, fixed by the task: a task that runs again creates the same one."""
    return f"{task}-t1"


def retry_record(spec: Mapping[str, Any], why: str, clock: Callable[[], float] = time.time) -> Json:
    """The one retry of a submit task whose verdict was prove2me's transient fault."""
    sp: Json = {k: v for k, v in spec.items() if k not in ("task", "date", "worker", "not_before", "auto_retry")}
    sp.update(
        auto_retry=int(spec.get("auto_retry") or 0) + 1, not_before=int(clock() + RETRY_DELAY_S), retry_why=why[:200]
    )
    return {
        "id": retry_id(spec["task"]),
        "kind": SUBMIT_KIND,
        "role": ROLE,
        "title": task_title(spec["trial"], spec["leaf_id"], spec["leaf"]),
        "labels": {"leaf": spec["leaf_id"], "campaign": spec["trial"]},
        "parent": spec["proof"]["task"],
        "retry_of": spec["task"],
        "spec": sp,
        "created_by": "prove2me-auto-retry",
        "order": 0,
        "max_tries": 3,
    }


def retry_transient(
    spec: Mapping[str, Any],
    out: Mapping[str, Any],
    queue: Creator,
    log: Log = _print,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> Json | None:
    """After a final verdict that is prove2me's own transient fault, one retry task. None when nothing is due. Never
    raises: {"task", "state" | "error", "why"}."""
    if not out.get("submitted") or out.get("result") not in ("rejected", "error"):
        return None
    why = transient_verdict(out.get("verdict"))
    if not why or int(spec.get("auto_retry") or 0) >= RETRIES:
        return None
    rec = retry_record(spec, why, clock)
    create = _plain_create(queue)
    code = 0
    try:
        for i in range(CREATE_TRIES):
            try:
                code, _body = create(rec)
            except OSError:
                if i + 1 >= CREATE_TRIES:
                    raise
                sleep(CREATE_RETRY_S)
                continue
            if code >= 500 and i + 1 < CREATE_TRIES:
                sleep(CREATE_RETRY_S)
                continue
            break
    except Exception as e:  # noqa: BLE001 - the verdict is recorded either way; an operator can resubmit
        log(
            f"[{spec['task']}] transient verdict ({why}): no retry task "
            f"({type(e).__name__}: {str(e)[:200]}); resubmit it"
        )
        return {"error": type(e).__name__, "why": why}
    if code == 409:
        log(f"[{spec['task']}] transient verdict ({why}): retry task {rec['id']} exists already")
        return {"task": rec["id"], "state": "exists", "why": why}
    if code not in (200, 201):
        log(f"[{spec['task']}] transient verdict ({why}): retry task {rec['id']}: HTTP {code}")
        return {"task": rec["id"], "error": f"HTTP {code}", "why": why}
    at = time.strftime("%H:%M:%SZ", time.gmtime(rec["spec"]["not_before"]))
    log(f"[{spec['task']}] transient verdict ({why}): retry task {rec['id']} from {at}")
    return {"task": rec["id"], "state": "created" if code == 201 else "exists", "why": why}


def write_crash(d: Path, e: BaseException) -> None:
    """`d`/crash.json: the error and its traceback, for the evidence store."""
    try:
        rec = {
            "at": _now(),
            "error": f"{type(e).__name__}: {e}"[:2000],
            "traceback": "".join(traceback.format_exception(type(e), e, e.__traceback__))[-20000:],
        }
        (d / CRASH_FILE).write_text(json.dumps(rec, indent=1) + "\n")
    except OSError:
        pass


def run(
    spec: Mapping[str, Any],
    *,
    work: Path,
    st: S.Store | None,
    project: SubmitProject,
    client_factory: Callable[[], Prove2meClient],
    gw: R.Results,
    queue: Creator,
    recheck: Recheck = no_recheck,
    log: Log = _print,
    sleep: Callable[[float], None] = time.sleep,
    poll_s: float = POLL_S,
    clock: Callable[[], float] = time.time,
) -> Json:
    """The submit task to its end (idempotent: submit_proof resumes from the folder's submit.json)."""
    wait_until(spec, log=log, sleep=sleep, clock=clock)
    root = S.raw_root(work)
    d = folder(spec, st, root, log=log)
    spec = {**spec, "date": d.parent.name}  # the folder's day (the first host's), also when another host resumes it
    try:
        return _run(spec, d, work, st, project, client_factory, gw, queue, recheck, log, sleep, poll_s, clock)
    except Exception as e:
        write_crash(d, e)
        with contextlib.suppress(Exception):  # never in place of the task's own error
            sync(st, d, work, spec["task"], spec["date"], log=log)
        raise


def post_made(d: Path) -> bool:
    """Whether the folder's POST reached prove2me or may have: a submission id in submit.json, or the intent of a
    POST that got no answer. Only then is our check not run again (submit_proof posts nothing more then). A saved
    `verify_post` without either (a 4xx: prove2me refused it, nothing was posted) is no such POST: the next try
    runs the check again before it posts."""
    if (d / INTENT).exists():
        return True
    try:
        prev: Any = json.loads((d / "submit.json").read_text())
    except (OSError, ValueError):
        return False
    if not isinstance(prev, dict):
        return False
    rec = cast(Json, prev)
    vp: Any = rec.get("verify_post")
    return bool(rec.get("submitted")) and isinstance(vp, dict) and bool(cast(Json, vp).get("submission_id"))


def _copy_proof(spec: Mapping[str, Any], d: Path, st: S.Store | None, root: Path, log: Log) -> bool:
    if all((d / n).exists() for n in PROOF_FILES):
        return True
    src = proof_source(spec, st, root, log=log)
    if src is None:
        return False
    # the reuse records sit in the task's own folder (an assembly's proof is one level down)
    pairs = [*((n, src) for n in PROOF_FILES), *((n, src if (src / n).exists() else src.parent) for n in REUSE_FILES)]
    for n, where in pairs:
        if (where / n).exists() and not (d / n).exists():
            tmp = d / (n + ".part")
            shutil.copyfile(where / n, tmp)
            tmp.replace(d / n)
    return True


def _run(
    spec: Json,
    d: Path,
    work: Path,
    st: S.Store | None,
    project: SubmitProject,
    client_factory: Callable[[], Prove2meClient],
    gw: R.Results,
    queue: Creator,
    recheck: Recheck,
    log: Log,
    sleep: Callable[[float], None],
    poll_s: float,
    clock: Callable[[], float],
) -> Json:
    p = spec["proof"]
    root = S.raw_root(work)

    def res(outcome: str, reason: str | None = None, **kw: Any) -> Json:
        return result(spec, d, work, outcome, reason, **kw)

    if not proof_ref_ok(p):
        return res("refused", "the task's proof reference leaves the proof task's evidence (task, date or dir)")
    if not _copy_proof(spec, d, st, root, log):
        return res("error", f"the proof is not in the evidence of {p['task']} ({p.get('dir') or '.'})")
    if sha256(d / "solution.lean") != p["solution_sha256"]:
        return res("refused", "the proof in the evidence is not the one the task names (sha256)")
    try:
        ck: Json = json.loads((d / "check.json").read_text())
    except (OSError, ValueError):
        ck = {}
    if ck.get("outcome") != "proved" or ck.get("proved") is False:
        return res("refused", f"our full check did not prove this file (check.json: {ck.get('outcome')})")
    if ck.get("verified") != VERIFIED:
        return res(
            "refused",
            f"the proof's check is not the verified one "
            f"(check.json verified: {ck.get('verified')!r}, want {VERIFIED!r})",
        )
    lf: Json = json.loads((d / "leaf.json").read_text())
    other = other_statement(ck, lf, d / "solution.lean")
    if other:
        return res("refused", f"our full check (check.json): {other}")
    posted_before = post_made(d)
    # a POST made already is never repeated; the leaf's selection names its definitions
    rv: Mapping[str, Any] = (
        {"outcome": "proved", "verified": VERIFIED}
        if posted_before
        else recheck({"selection": spec.get("selection"), **lf}, d / "solution.lean", d / "reverify")
    )
    if rv.get("outcome") != "proved" or rv.get("verified") != VERIFIED:
        return res(
            "refused",
            f"our check, run again before the post, did not prove this file "
            f"({rv.get('outcome')}: {str(rv.get('detail') or '')[:200]})",
        )
    other = other_statement(rv, lf, d / "solution.lean")
    if other:
        return res("refused", f"our check, run again before the post: {other}")
    if ck.get("same_expr") is False or rv.get("same_expr") is False:
        log(f"[{spec['task']}] same_expr false: the solution states the leaf's statement in the same words")
    if p.get("explanation_sha256") and sha256(d / "explanation.md") != p["explanation_sha256"]:
        return res("refused", "the explanation in the evidence is not the one the task names (sha256)")

    def up() -> bool:
        return sync(st, d, work, spec["task"], spec["date"], log=log)

    up()
    project.submit_opts = {
        "client": client_factory(),
        "raw_root": root,
        "log": log,
        "out_log": log,
        "poll_s": poll_s,
        "sleep": sleep,
        "sync": up,
    }
    ws = Workspace(tree=d, home=d, raw=d, state=d)
    out: Json = {}
    for wait in (*TRANSIENT_WAIT_S, None):
        try:
            out = project.submit(Task(spec["task"], lf), ws)
            break
        except SubmitRefused as e:
            log(f"[{spec['task']}] {e}")
            return res("refused", str(e))
        except Transient as e:
            if wait is None:
                raise
            log(f"[{spec['task']}] prove2me did not answer ({e}); again in {wait:g} s")
            sleep(wait)
            project.submit_opts["client"] = client_factory()
    outcome = out.get("result") if out.get("result") in OUTCOMES else "error"
    posted: bool | None = None
    if out.get("submitted"):
        leaf = R.Leaf(str(spec["leaf_id"]), str(spec.get("leaf") or "") or None)
        posted = R.after_submit(d, out, gw, leaf, task=p["task"], mark=True, sleep=sleep, log=log)
    up()
    log(f"[{spec['task']}] {outcome}" + (f": {out.get('reason')}" if out.get("reason") else ""))
    retry = retry_transient(spec, {**out, "result": outcome}, queue, log=log, clock=clock, sleep=sleep)
    return res(str(outcome), out.get("reason"), out=out, posted=posted, retry=retry)


def client_factory(api_base: str, key: Callable[[], str], log: Log = _print) -> Callable[[], Prove2meClient]:
    """The submit task's prove2me client: policy SUBMIT, no redirects, the key read when first needed."""

    def make() -> Prove2meClient:
        return Prove2meClient(
            api_base, key, policy=SUBMIT, user_agent=USER_AGENT, transport=no_redirect_transport, log=log
        )

    return make
