# SPDX-License-Identifier: Apache-2.0
"""One replenisher run: hold, policy, resume, trigger, select, post, report (the package's README, "Replenisher").

1. Hold: `--hold` names a reason, with an optional `until=<ISO time>`; while it holds the decision is `hold`.
2. Policy (policy.py): an approval that does not hold makes the decision `unapproved` (a dry run or a trigger-only
   run goes on and reports it).
3. Resume: a replenisher campaign (`posted_by=replenisher`) still `preparing` is finished first. With no task and
   older than VOID_AFTER it is voided, never deleted: after a fresh GET shows it still preparing, empty and the same
   run's, it is PATCHed `finished` with the label `voided=<run id>` (its number is burned) and the run goes on; with
   no task and younger, another run is posting it (`wait`); with tasks, its plans are posted again from its bundle,
   checked against the policy copy the bundle holds (the approval is the current policy's), read back and set running
   (`resume`; the poster answers `exists` for the tasks already there; nothing is rechecked).
4. Trigger (trigger.py): `post` or `wait`. `--trigger-only` stops here and needs no key.
5. Select: `p2m-select auto` in the run, under the policy's selection rules, into a root of the run's own
   (`root-tN-<run id>`). A new half the candidates cannot fill is filled with retries and posted all the same: the
   reason, the line, replenish.json (`short`) and the heartbeat's decision (`post (new half N short)`) say how short,
   every time. `short` (exit 3) is only a selection that made no trial at all: no new leaf, or fewer leaves than half
   the rules' size; it needs a person (the catalog's supply). replenish.json keeps the selection's counts either way
   (`selection`: `new_half`, where the new half's candidates went, `pool`, `recheck`, `shortfall`, `supply`).
   With `--catalog-from-store` the catalog is the store's current
   snapshot (selection/catalog_store.py), fetched and checked first: a missing pointer, a mismatch or an unsafe
   archive is `error`, and so is a snapshot older than the policy's `catalog_max_age_h` when it sets one. When the
   snapshot holds the register, the earlier selections or the taken seed, each one the run was not given comes from
   it (`catalog_store.inputs.used` in replenish.json).
6. Post: first the whole root through the personal-data screen and the poster's dry run (its own screen and the
   policy's checks), and the campaigns read again for the post limits; nothing is written before. Then the campaign,
   `preparing`, labelled `posted_by`, `run`, `plan_sha256` and `bundle`, created with
   `If-None-Match: *` after a GET (a campaign that is there, or a 412, means the number is taken: the run stops with
   `wait`, and the next run selects on fresh data). Its priority is the default, as a hand-posted trial's: the
   poster sets the class `trial` and no number, so trials run in posting order. Then the bundle
   (the whole root, plans included, content-addressed), then the tasks through the poster (`--policy`, the policy's
   kind), then the read-back (each posted task's own GET with a key, else the public list read again for up to 60 s;
   a task it does not find is `error`), then the items with
   their register labels (a failed write is `error`: the campaign stays preparing and the next run's resume finishes
   it), and only then the campaign goes running.
7. Report: one decision line on stdout (and in $GITHUB_STEP_SUMMARY), replenish.json in `--out`, and, with a key, a
   heartbeat to the gateway (a 404 is logged; never from a dry run or a trigger-only run). A run that fetched the
   catalog records the snapshot (`catalog_store` in replenish.json, `catalog=<sha12> catalog_age_h=<n>` in the line;
   `-` when it fetched none).

After each phase the run says one line of its memory, `replenish: mem phase=<name> rss_mb= hwm_mb= cg_anon_mb=
cg_file_mb= cg_peak_mb=` (common/mem.py; the numbers that can be read, none off Linux): `trigger`, `catalog-fetch`,
`selected`, `packed-screened`, `uploaded`, `posted`. The selection runs in the same process and says its own between
`catalog-fetch` and `selected`, as `auto: mem ...` on stderr: `inputs`, `caches` (with the two cache files' sizes),
`new-half`, `retries`, `root-written` (the cache save included).

A bundle under BUNDLE_PREFIX that the store gives but that does not unpack (not gzip, cut short, not a tar) ends the
run with `error`, naming its key: a content-addressed bundle that is damaged needs a look, it is not a gap to skip.

A leaf of the plans that another open trial holds (the poster's check, in its dry run and again in the real post)
posts nothing: `wait` when that trial took it after this run read the task list (the next run selects on fresh data),
`error` when the run's own read already showed it held (the selection should have passed it over). Any refusal of the
real post's first plan (this check, a task list it cannot read, a bundle it cannot store) comes after the campaign was
created and before its first task, and voids the campaign; a campaign that cannot be voided is `error`, naming it.
Earlier trials' selections are never taken from a voided campaign's bundle. A resume is not refused: its
leaves were checked when it was first posted, and a refusal would leave its holes.

A dry run does all of it but writes nothing to the gateway or the store: the selection uses `--recheck-from` when it
is given (and then writes a root the poster checks in a dry run), else it is chosen without a recheck. A run that
posts always rechecks live: `--recheck-from` is refused without `--dry-run`.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import gzip
import hashlib
import http.client
import io
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
import time
import uuid
import zlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import EllipsisType
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast

from prove2me_agent.common import mem
from prove2me_agent.replenish import gw, trigger
from prove2me_agent.replenish import policy as RP
from prove2me_agent.runtime.post import campaign as C
from prove2me_agent.runtime.post.registry import Registry
from prove2me_agent.selection import campaignreg as CR
from prove2me_agent.selection import catalog_store as CS
from prove2me_agent.selection.store import write_json

if TYPE_CHECKING:  # the poster and the store need the harness; a trigger-only run imports neither
    from prove2me_agent.runtime.post import command as PC

Json = dict[str, Any]
Decision = Literal["post", "wait", "hold", "unapproved", "resume", "short", "error"]
EXIT: dict[Decision, int] = {"post": 0, "wait": 0, "hold": 0, "resume": 0, "unapproved": 2, "short": 3, "error": 1}
EXIT_SOFT: dict[Decision, int] = {**EXIT, "unapproved": 0}  # a dry or trigger-only run reports it
SCHEMA = "p2m-replenish/1"
POSTED_BY = "replenisher"
VOID_AFTER = dt.timedelta(hours=2)
BUNDLE_PREFIX = "env/replenish/"
ROOT_TAR = "root.tar.gz"
MANIFEST = "manifest.json"
EXIT_SHORT = 3  # p2m-select auto's
# What replenish.json keeps of the selection's record (auto.json, which is removed with the run's work folder).
SELECTION_KEYS = ("decision", "reason", "trial", "supply", "recheck", "shortfall", "new_half", "rules_sha256")
TRIAL = re.compile(r"^t(\d+)$")
# a number the records hold: a trial t<N>, or a paired run's bench bench-t<N>-<arm>, which is filed as trial N
NUMBERED = re.compile(r"^(?:t(\d+)|bench-t(\d+)-[a-z0-9]+)$")
MAX_CAMPAIGN_BODY = 120 << 10  # the gateway's 128 KB, with room
MAX_CAMPAIGN_ITEMS = 200
POLICY_COPY = "replenish-policy.json"  # the policy a trial was posted under, in its bundle (a resume checks against it)
# The campaign label naming the policy whose approval posted the trial, and the day: `<sha256[:12]> <YYYY-MM-DD>`.
# Written when the campaign is created and kept; a campaign an older release created gets the resuming run's.
APPROVAL_LABEL = "approval"
APPROVAL_VALUE = re.compile(r"([0-9a-f]{12}) (\d{4}-\d{2}-\d{2})")
READBACK_WAIT_S = 60.0  # the public task list is a cached snapshot (15 s): without a key, the read-back retries
READBACK_STEP_S = 10.0
C_PREPARING = "preparing"


class Blobs(Protocol):
    """The store, as the replenisher uses it (`runtime.store`'s S3Store and DirStore are)."""

    def get_or_none(self, key: str) -> bytes | None: ...

    def put_new(self, key: str, data: bytes) -> bool: ...


class Store(Blobs, Protocol):
    """The store a run opens: `Blobs`, and a read into a file for the catalog snapshot (`catalog_store.Reader`)."""

    def get_file_or_none(self, key: str, path: Path) -> bool: ...


class Stop(Exception):
    """A run's end, with its decision."""

    def __init__(self, decision: Decision, reason: str, trial: str | None = None) -> None:
        super().__init__(reason)
        self.decision: Decision = decision
        self.reason = reason
        self.trial = trial


@dataclass(frozen=True)
class Hold:
    reason: str
    until: dt.datetime | None


def parse_hold(text: str | None, now: dt.datetime) -> Hold | None:
    """`--hold`: empty, none; else a reason and an optional `until=<ISO time>` (past it, none). An `until` that is not
    a time holds without an end (a hold is never lifted by a typo)."""
    if not text or not text.strip():
        return None
    words = text.split()
    until_raw = next((w[len("until=") :] for w in words if w.startswith("until=")), None)
    reason = " ".join(w for w in words if not w.startswith("until=")) or "held"
    if until_raw is None:
        return Hold(reason, None)
    until = trigger.parse_time(until_raw if "T" in until_raw else until_raw + "T00:00:00Z")
    if until is None:
        return Hold(f"{reason} (until={until_raw} is not a time: held)", None)
    return None if now >= until else Hold(reason, until)


@dataclass(frozen=True, kw_only=True)
class Args:
    policy: Path
    catalog: Path | None
    out: Path
    cache: Path | None = None
    hold: str | None = None
    release: str | None = None  # the poster's --release: the runner package that runs every task posted
    dry_run: bool = False
    trigger_only: bool = False
    registry: Path | None = None
    selections: Path | None = None
    state: Path | None = None
    taken_seed: Path | None = None
    recheck_from: tuple[Path, ...] = ()
    run_id: str | None = None
    next_check_s: int = 3600
    catalog_from_store: bool = False


@dataclass(frozen=True, kw_only=True)
class Deps:
    api: gw.Api
    store: Callable[[], Store]
    select: Callable[[list[str]], int]
    post: Callable[[PC.Options], int]
    now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC)
    say: Callable[[str], None] = lambda m: print(m, flush=True)
    sleep: Callable[[float], None] = time.sleep
    env: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))


def _labels(x: Mapping[str, Any]) -> Mapping[str, Any]:
    raw = x.get("labels")
    return cast(Mapping[str, Any], raw) if isinstance(raw, Mapping) else {}


def trial_tasks(tasks: Sequence[Mapping[str, Any]], cid: str) -> list[Mapping[str, Any]]:
    return [t for t in tasks if _labels(t).get("trial") == cid]


def next_trial(camps: Sequence[Mapping[str, Any]], tasks: Sequence[Mapping[str, Any]]) -> int:
    """One above every trial number a campaign or a task names, a bench's (bench-t<N>-<arm>) included: a bench
    posted by hand has tasks but no campaign, and its number is a trial in the records."""
    names = [str(c.get("id")) for c in camps] + [str(_labels(t).get("trial") or "") for t in tasks]
    ns = [int(m[1] or m[2]) for x in names if (m := NUMBERED.match(x))]
    return max(ns, default=0) + 1


def ours(camps: Sequence[Json]) -> list[Json]:
    return [c for c in camps if _labels(c).get("posted_by") == POSTED_BY]


def voided(c: Mapping[str, Any]) -> bool:
    """A campaign a run voided (finished, labelled `voided`): its number is burned, and it is not a post."""
    return bool(_labels(c).get("voided"))


def posts_since(camps: Sequence[Json], since: dt.datetime) -> int:
    """The replenisher's campaigns made since `since`, not counting the voided ones."""
    return sum(
        1
        for c in ours(camps)
        if not voided(c) and (t := trigger.parse_time(c.get("created_at"))) is not None and t >= since
    )


def screen_root(root: Path) -> list[str]:
    """Every file of the root through the personal-data screen (`common.pii`, as the gateway's): `path: kind masked`
    for each hit. The whole root goes into the store, so all of it is screened, not only the plans' leaves."""
    from prove2me_agent.common import pii

    out: list[str] = []
    for rel, data in root_files(root):
        if rel.endswith(".gz"):
            with contextlib.suppress(OSError, EOFError):  # not gzip after all: screened as it is
                data = gzip.decompress(data)
        for h in pii.hits(data.decode("utf-8", errors="replace")):
            out.append(f"{rel}: {' '.join(str(v) for v in h.values())}")
    return out


def root_files(root: Path) -> list[tuple[str, bytes]]:
    return sorted((p.relative_to(root).as_posix(), p.read_bytes()) for p in root.rglob("*") if p.is_file())


def plan_sha256(root: Path, plans: Sequence[Path]) -> str:
    h = hashlib.sha256()
    for p in plans:
        h.update(p.relative_to(root).as_posix().encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def pack_root(root: Path) -> tuple[str, bytes]:
    """The root as one gzip'd tar (the same bytes from the same files) and its store key (by content)."""
    from prove2me_agent.runtime.post import bundle as B

    data = gzip.compress(B.pack(root_files(root)), mtime=0)
    return f"{BUNDLE_PREFIX}sha256-{hashlib.sha256(data).hexdigest()}/{ROOT_TAR}", data


def unpack_root(data: bytes, dest: Path) -> None:
    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(data)), mode="r:") as tf:
        tf.extractall(dest, filter="data")


def unpack_bundle(data: bytes, dest: Path, key: str, trial: str | None = None) -> None:
    """A bundle from the store, unpacked into a fresh `dest` (an earlier extraction there, from a reused `--out`, is
    removed first: every fetched bundle is checked); one that does not unpack is the run's `error`, naming its key
    (`dest` is removed again, so no half-unpacked folder is taken for a whole one)."""
    shutil.rmtree(dest, ignore_errors=True)
    try:
        unpack_root(data, dest)
    except (OSError, EOFError, zlib.error, tarfile.TarError) as e:
        shutil.rmtree(dest, ignore_errors=True)
        raise Stop("error", f"bundle {key} does not unpack ({type(e).__name__}: {e})", trial) from None


def plans_of(root: Path, trial: str) -> list[Path]:
    """The trial's plans in posting order: the main plan, then the calibration plan."""
    return [p for p in (root / "plans" / f"{trial}-mh.json", root / "plans" / f"{trial}.json") if p.is_file()]


class Run:
    def __init__(self, a: Args, d: Deps) -> None:
        self.a, self.d = a, d
        self.now = d.now()
        self.run_id = a.run_id or d.env.get("GITHUB_RUN_ID") or uuid.uuid4().hex[:12]
        self.rep: Json = {
            "schema": SCHEMA,
            "run": self.run_id,
            "at": self.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "dry_run": a.dry_run,
            "trigger_only": a.trigger_only,
        }
        self.trig: trigger.Trigger | None = None
        self.pol: RP.Policy | None = None
        self.tasks: list[Json] = []
        self.camps: list[Json] = []
        self.cat: CS.Fetched | None = None
        self.from_snapshot: dict[str, Path] = {}  # the selection inputs the store's snapshot gave (not given here)
        self.short: Json | None = None  # the selection's `short` when the trial it wrote is short of the rules'

    # 1-4 -----------------------------------------------------------------------------------------------------------
    def steps(self) -> tuple[Decision, str, str | None]:
        a, d = self.a, self.d
        h = parse_hold(a.hold, self.now)
        if h is not None:
            self.rep["hold"] = {"reason": h.reason, "until": h.until.isoformat() if h.until else None}
            return "hold", h.reason + (f" (until {h.until:%Y-%m-%dT%H:%MZ})" if h.until else ""), None
        # The policy is read once: its bytes are what the run checks, the bundle keeps, the poster approves with and the
        # campaign's approval label names (a deploy may replace the file while a run is active).
        try:
            data = a.policy.read_bytes()
            self.pol = RP.from_bytes(data, a.policy.name)
        except OSError as e:
            return "error", f"{a.policy}: {e.strerror or e}", None
        except RP.PolicyError as e:
            return "error", str(e), None
        pol = self.pol
        why = pol.approval_problem(self.now.date())
        self.rep["policy"] = {
            "sha256": pol.sha256,
            "approved": pol.approved,
            "by": pol.by,
            "expires": pol.expires.isoformat() if pol.expires else None,
            "problem": why,
            "rules_sha256": pol.rules.sha256,
        }
        if why and not (a.dry_run or a.trigger_only):
            return "unapproved", why, None
        a.out.mkdir(parents=True, exist_ok=True)
        frozen = a.out / POLICY_COPY
        frozen.write_bytes(data)
        self.a = a = replace(a, policy=frozen)
        self.camps = gw.campaigns(d.api)
        self.read_tasks()
        mine = ours(self.camps)
        preparing = sorted(
            (c for c in mine if c.get("status") == C_PREPARING and not voided(c)),
            key=lambda c: str(c.get("created_at") or ""),
        )
        self.rep["preparing"] = [str(c.get("id")) for c in preparing]
        if not a.trigger_only:
            for c in preparing:
                got = self.resume(c)
                if got is not None:
                    return got
        gone = set(self.rep.get("voided", []))
        still = [str(c.get("id")) for c in preparing if str(c.get("id")) not in gone]
        posts = posts_since([c for c in mine if str(c.get("id")) not in gone], self.now - dt.timedelta(hours=24))
        self.trig = trigger.compute(
            self.tasks,
            gw.pressure(d.api),
            now=self.now,
            limits=trigger.Limits(pol.lead_h, pol.max_open_trials, pol.max_posts_per_day, pol.fallback_factor),
            preparing=still,
            posts_24h=posts,
        )
        self.rep["trigger"] = self.trig.as_json()
        self.mem("trigger")
        if a.trigger_only or self.trig.decision == "wait":
            note = " (trigger only)" if a.trigger_only else ""
            return self.trig.decision, self.trig.reason + note, None
        return self.select_and_post()

    def mem(self, phase: str) -> None:
        """`replenish: mem phase=<phase> ...` (common/mem.py): the process's memory after a phase of the run. The
        selection's own phases are `auto: mem ...` lines, from the same process."""
        mem.log(self.d.say, "replenish", phase)

    def read_tasks(self) -> None:
        tl = gw.tasks(self.d.api, self.now.strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.tasks = tl["tasks"]
        write_json(self.a.out / "tasks.json.gz", tl, indent=None)

    # 3 -------------------------------------------------------------------------------------------------------------
    def resume(self, c: Json) -> tuple[Decision, str, str | None] | None:
        cid = str(c.get("id"))
        n = len(trial_tasks(self.tasks, cid))
        created = trigger.parse_time(c.get("created_at"))
        age = self.now - created if created else VOID_AFTER
        if n == 0:
            if age < VOID_AFTER:
                return "wait", f"{cid} is being posted by run {_labels(c).get('run')} (preparing, no task yet)", cid
            if not self.a.dry_run and not self.void(c):
                return "wait", f"{cid} changed since it was read (not voided); next run decides on fresh data", cid
            self.rep.setdefault("voided", []).append(cid)  # kept in the list: its number is burned
            self.mark_voided(cid)  # so this run's selection reads no bundle of it either
            self.d.say(f"replenish: {cid} had no task after {age}: voided{' (dry run)' if self.a.dry_run else ''}")
            return None
        key = str(_labels(c).get("bundle") or "")
        if not key.startswith(BUNDLE_PREFIX):
            raise Stop("error", f"{cid}: preparing with {n} tasks and no bundle label: finish it by hand", cid)
        if self.a.dry_run:
            return "resume", f"{cid}: would finish it from {key} ({n} tasks there; dry run)", cid
        data = self.d.store().get_or_none(key)
        if data is None:
            raise Stop("error", f"{cid}: its bundle {key} is not in the store", cid)
        root = self.a.out / f"resume-{cid}-{self.run_id}"
        unpack_bundle(data, root, key, cid)
        plans = plans_of(root, cid)
        want = str(_labels(c).get("plan_sha256") or "")
        if not plans or plan_sha256(root, plans) != want:
            raise Stop("error", f"{cid}: the bundle's plans are not the campaign's (plan_sha256)", cid)
        # The plans are checked against the policy they were posted under (its copy in the bundle); the approval is
        # the current policy's, which must still hold (a revoked or expired one resumes nothing: checked in steps).
        posted_under = root / POLICY_COPY
        if not posted_under.is_file():
            raise Stop("error", f"{cid}: its bundle holds no copy of the policy it was posted under", cid)
        self.post_tasks(root, cid, plans, policy=posted_under, release=self.posted_release(cid))
        return "resume", f"{cid}: finished from its bundle ({n} tasks were there)", cid

    def mark_voided(self, cid: str) -> None:
        """This run's copy of the campaigns says `cid` is voided, as the gateway now does (a dry run: as it would)."""
        for c in self.camps:
            if str(c.get("id")) == cid:
                c["labels"] = {**_labels(c), "voided": self.run_id}

    def void(self, c: Json) -> bool:
        """A stale empty campaign of ours, finished and labelled `voided=<run id>` (its number is burned; nothing is
        deleted, so a campaign another run made in its place is never removed). Only after a fresh GET shows it still
        preparing, still empty and still the run's that made it; False when it changed."""
        cid = str(c.get("id"))
        code, body = self.d.api.call("GET", "/campaigns/" + cid, auth=False)
        raw = body.get("campaign")
        now = cast(Json, raw) if isinstance(raw, dict) else body
        if code != 200:
            return False
        same = (
            now.get("status") == C_PREPARING
            and not now.get("items")
            and _labels(now).get("posted_by") == POSTED_BY
            and _labels(now).get("run") == _labels(c).get("run")
            and not voided(now)
        )
        if not same:
            return False
        labels = {**_labels(now), "voided": self.run_id}
        code, body = self.d.api.call("PATCH", "/campaigns/" + cid, {"status": "finished", "labels": labels})
        if code != 200:
            raise Stop("error", f"void {cid}: HTTP {code} {body.get('error', '')}", cid)
        return True

    # 5-6 -----------------------------------------------------------------------------------------------------------
    def select(self, n: int) -> Path:
        a, pol = self.a, self.pol
        assert pol is not None
        if a.catalog is None and not a.catalog_from_store:
            raise Stop("error", "--catalog: the selection needs the theorem catalog", f"t{n}")
        if a.recheck_from and not a.dry_run:
            raise Stop("error", "--recheck-from replays recorded rechecks: only with --dry-run", f"t{n}")
        rules = a.out / "rules.json"
        rules.write_bytes(pol.rules_bytes)
        root = a.out / f"root-t{n}-{self.run_id}"  # per run: a short run's leftovers never block the next
        fetched = self.fetch_catalog(n) if a.catalog_from_store else None
        try:
            return self._select(n, rules, root, fetched)
        finally:
            if fetched is not None:  # auto has read it all; the next run fetches the snapshot current then
                shutil.rmtree(fetched.folder.parent, ignore_errors=True)

    def fetch_catalog(self, n: int) -> CS.Fetched:
        """The store's current catalog snapshot, in a new folder under --out, recorded in the report and the line;
        Stop `error` when there is none, it does not check out, or it is older than `catalog_max_age_h`."""
        from prove2me_agent.runtime.config import ConfigError
        from prove2me_agent.runtime.store import StoreError

        a, pol = self.a, self.pol
        assert pol is not None
        dest = Path(tempfile.mkdtemp(prefix="catalog-", dir=a.out)) / "catalog"
        try:
            got = CS.fetch(self.d.store(), dest, self.now, dest.parent / "inputs")
        except (OSError, ValueError, ConfigError, StoreError, CS.CatalogStoreError) as e:
            shutil.rmtree(dest.parent, ignore_errors=True)
            raise Stop("error", f"the catalog from the store: {e}", f"t{n}") from None
        self.mem("catalog-fetch")
        self.cat = got
        self.rep["catalog_store"] = got.record()
        (a.out / "catalog-pointer.json").write_text(json.dumps(got.pointer, indent=1, sort_keys=True) + "\n")
        limit = pol.catalog_max_age_h
        if limit is not None and got.age_h > limit:
            shutil.rmtree(dest.parent, ignore_errors=True)
            raise Stop(
                "error",
                f"the catalog in the store is {got.age_h:g} h old (published {got.pointer['published_at']}), "
                f"over catalog_max_age_h {limit:g}",
                f"t{n}",
            )
        self.d.say(f"replenish: catalog sha256-{got.label} from the store ({got.age_h:g} h old)")
        if got.inputs is not None:
            given = a.taken_seed is not None or a.state is not None
            self.from_snapshot = got.take(registry=a.registry, selections=a.selections, taken=given)
            self.rep["catalog_store"]["inputs"]["used"] = sorted(self.from_snapshot)
            self.d.say(f"replenish: from the snapshot: {', '.join(sorted(self.from_snapshot)) or 'nothing'}")
        return got

    def _select(self, n: int, rules: Path, root: Path, fetched: CS.Fetched | None) -> Path:
        a = self.a
        if fetched is not None:
            cat = ["--catalog", str(fetched.folder), "--catalog-pointer", str(a.out / "catalog-pointer.json")]
        else:
            assert a.catalog is not None
            cat = ["--catalog", str(a.catalog)]
        argv = ["auto", "--rules", str(rules), *cat, "--tasks", str(a.out / "tasks.json.gz")]
        argv += ["--out", str(root), "--trial", str(n), "--now", self.now.strftime("%Y-%m-%dT%H:%M:%SZ")]
        camps = a.out / "campaigns.json"
        write_json(camps, {"campaigns": self.camps}, indent=None)
        argv += ["--campaigns", str(camps)]
        snap = self.from_snapshot
        for flag, v in (
            ("--cache", a.cache),
            ("--registry", snap.get("registry", a.registry)),
            ("--selections", self.selections(snap.get("selections", a.selections))),
            ("--state", a.state),
            ("--taken-seed", snap.get("taken_seed", a.taken_seed)),
        ):
            if v is not None:
                argv += [flag, str(v)]
        if a.recheck_from:  # a dry run only (refused above otherwise): the root, from recorded results, for the poster
            for f in a.recheck_from:
                argv += ["--recheck-from", str(f)]
            argv.append("--replay")
        elif a.dry_run:
            argv.append("--dry-run")
        try:
            rc = self.d.select(argv)
        except SystemExit as e:
            raise Stop("error", f"select: {e.code}", f"t{n}") from None
        rep = _read(root / "auto.json")
        # The work folder is removed after the run: the record keeps the counts a short run is read by.
        self.rep["selection"] = {k: rep.get(k) for k in SELECTION_KEYS if k in rep}
        pool = rep.get("pool")
        if isinstance(pool, dict):  # the counts, not the list of every easy and moderate theorem left out
            self.rep["selection"]["pool"] = {k: v for k, v in cast(Json, pool).items() if k != "easy_moderate_out"}
        sh = rep.get("short")
        if isinstance(sh, dict):
            self.short = cast(Json, sh)
            self.rep["short"] = self.short
        if rc == EXIT_SHORT:
            raise Stop("short", str(rep.get("reason") or "the selection is short"), f"t{n}")
        if rc != 0:
            raise Stop("error", f"select: exit {rc}", f"t{n}")
        return root

    def selections(self, base: Path | None) -> Path | None:
        """`base` (--selections, or the snapshot's), with the selections of the replenisher's earlier trials from
        their bundles (which hold them: no git file does), so a leaf it posted can be retried. A bundle the store
        cannot give is logged and left out; its leaves' retries are then passed over by the selection. One it gives
        that does not unpack is `error`."""
        from prove2me_agent.runtime.store import StoreError

        a = self.a
        keys = [  # a voided campaign posted no task: its bundle is no earlier trial's
            k
            for c in ours(self.camps)
            if not voided(c) and (k := str(_labels(c).get("bundle") or "")).startswith(BUNDLE_PREFIX)
        ]
        if not keys:
            return base
        try:
            st = self.d.store()
        except (OSError, ValueError, StoreError) as e:
            self.d.say(f"replenish: warning: no store ({e}): the earlier replenisher selections are left out")
            return base
        given = sorted(p for p in base.iterdir() if p.is_dir()) if base and base.is_dir() else []
        names = {p.name for p in given}
        extra: dict[str, Path] = {}
        for key in sorted(set(keys)):
            try:
                data = st.get_or_none(key)
            except (OSError, StoreError) as e:
                self.d.say(f"replenish: warning: bundle {key}: {e}")
                continue
            if data is None:
                self.d.say(f"replenish: warning: bundle {key} is not in the store")
                continue
            dest = a.out / "bundles" / hashlib.sha256(key.encode()).hexdigest()[:16]
            unpack_bundle(data, dest, key)
            raw = dest / "raw"
            for d in sorted(raw.iterdir()) if raw.is_dir() else []:
                if (d / "selection.json").is_file() and d.name not in names:
                    extra.setdefault(d.name, d)
        if not extra:
            return base
        merged = a.out / "selections"
        if merged.is_symlink() or merged.is_file():
            merged.unlink()
        # Made anew each run: an earlier run's links may point into its own fetched folders, removed since (rmtree
        # removes the links, never what they point at).
        shutil.rmtree(merged, ignore_errors=True)
        merged.mkdir(parents=True)
        for d in [*given, *extra.values()]:
            link = merged / d.name
            if not link.exists():
                link.symlink_to(d.resolve(), target_is_directory=True)
        self.rep["selections_from_bundles"] = sorted(extra)
        return merged

    def posted_release(self, cid: str) -> str | None:
        """The release the tasks of a partly posted trial name (their public label; None: they name none): the rest
        is posted with the same, whatever this run was started with, as the tasks that are there cannot change."""
        named = {_labels(t).get("release") for t in trial_tasks(self.tasks, cid)}
        if len(named) != 1:
            raise Stop(
                "error", f"{cid}: its tasks do not name one release ({len(named)} values): finish it by hand", cid
            )
        was = named.pop()
        was = str(was) if was is not None else None
        if was != self.a.release:
            self.d.say(
                f"replenish: {cid} was posted with {'release ' + was if was else 'no release'}; it is finished with "
                f"that, not this run's {'release ' + self.a.release if self.a.release else 'none'}"
            )
        return was

    def select_and_post(self) -> tuple[Decision, str, str | None]:
        n = next_trial(self.camps, self.tasks)
        cid = f"t{n}"
        root = self.select(n)
        self.mem("selected")
        plans = plans_of(root, cid)
        if not plans:  # a dry run without recorded rechecks: chosen, not written
            return "post", f"{cid} chosen (dry run, not rechecked; nothing written){self._short()}", cid
        (root / POLICY_COPY).write_bytes(self.a.policy.read_bytes())  # the policy it is posted under, in its bundle
        sha = plan_sha256(root, plans)
        key, data = pack_root(root)
        self.rep["post"] = {"trial": cid, "plans": [p.name for p in plans], "plan_sha256": sha, "bundle": key}
        # Nothing is written anywhere before the whole root passed the personal-data screen and the poster's checks.
        hits = screen_root(root)
        if hits:
            self.rep["post"]["personal_data"] = hits[:20]
            raise Stop("error", f"{cid}: the root holds what looks like personal data: {'; '.join(hits[:3])}", cid)
        self.mem("packed-screened")
        self.post_tasks(root, cid, plans, dry=True)
        if self.a.dry_run:
            return "post", f"{cid} would be posted (dry run){self._short()}" + self._why(), cid
        stale = self.limits_now()
        if stale:
            self.rep["post"]["fresh_read"] = stale
            return "wait", f"{stale} on a fresh read before the create; nothing posted", cid
        if next_trial(self.camps, gw.tasks(self.d.api, self.now.strftime("%Y-%m-%dT%H:%M:%SZ"))["tasks"]) > n:
            # A bench posted by hand meanwhile has tasks but no campaign: the campaign GET below would not see it.
            self.rep["post"]["taken"] = "by tasks posted meanwhile"
            return "wait", f"trial {cid} was taken meanwhile; next run decides on fresh data", cid
        if not self.create_campaign(cid, sha, key):
            # Another poster took the number between the read and the create: its trial may hold the same leaves
            # and changes the queue, so this selection is stale. No second selection in the same run.
            self.rep["post"]["taken"] = "by another poster"
            return "wait", f"trial {cid} was taken meanwhile; next run decides on fresh data", cid
        self.upload(key, data, cid, sha)
        self.mem("uploaded")
        self.post_tasks(root, cid, plans, fresh=True)
        self.mem("posted")
        return "post", f"{cid} posted{self._short()}" + self._why(), cid

    def _why(self) -> str:
        return f": {self.trig.reason}" if self.trig else ""

    def _short(self) -> str:
        """The words a short trial's reason carries, right after the trial (so a cut reason keeps them)."""
        return f", SHORT ({self.short.get('text')})" if self.short else ""

    def limits_now(self) -> str | None:
        """The campaigns read again right before the create: why the post limits now refuse it, else None. A campaign
        another run made since the first read counts as an unfinished trial and as a post."""
        assert self.pol is not None and self.trig is not None
        fresh = gw.campaigns(self.d.api)
        seen = {str(c.get("id")) for c in self.camps}
        new = {
            str(c.get("id"))
            for c in ours(fresh)
            if str(c.get("id")) not in seen and not voided(c) and c.get("status") != "finished"
        }
        n_open = len(set(self.trig.open_trials) | set(self.trig.preparing) | new)
        posts = posts_since(fresh, self.now - dt.timedelta(hours=24))
        self.camps = fresh
        if n_open >= self.pol.max_open_trials:
            return f"{n_open} unfinished trials (max {self.pol.max_open_trials})"
        if posts >= self.pol.max_posts_per_day:
            return f"{posts} replenisher posts in 24 h (max {self.pol.max_posts_per_day})"
        return None

    def create_campaign(self, cid: str, sha: str, key: str) -> bool:
        """The campaign, preparing; False when the number is taken."""
        api = self.d.api
        code, body = api.call("GET", "/campaigns/" + cid, auth=False)
        if code == 200:
            return False
        if code != 404:
            raise Stop("error", f"GET campaign {cid}: HTTP {code} {body.get('error', '')}", cid)
        assert self.pol is not None
        put: Json = {
            "title": C.title_of(cid),
            "status": C_PREPARING,
            "labels": {
                "kind": "trial",
                "scaffold": self.pol.rules.scaffold,
                "posted_by": POSTED_BY,
                "run": self.run_id,
                "plan_sha256": sha,
                "bundle": key,
                # the policy whose approval posts it (the bytes the bundle keeps) and the day, before any task exists
                APPROVAL_LABEL: f"{self.pol.sha256[:12]} {self.d.now().date().isoformat()}",
            },
            "items": [],
        }
        code, body = api.call("PUT", "/campaigns/" + cid, put, headers={"If-None-Match": "*"})
        if code == 412:
            return False
        if code not in (200, 201):
            raise Stop("error", f"PUT campaign {cid}: HTTP {code} {body.get('error', '')}", cid)
        self.d.say(f"replenish: campaign {cid} created, preparing")
        return True

    def upload(self, key: str, data: bytes, cid: str, sha: str) -> None:
        from prove2me_agent.runtime.store import StoreError

        st = self.d.store()
        try:
            new = st.put_new(key, data)
            man = {"trial": cid, "run": self.run_id, "plan_sha256": sha, "bytes": len(data)}
            st.put_new(key.rsplit("/", 1)[0] + "/" + MANIFEST, (json.dumps(man, sort_keys=True) + "\n").encode())
        except (OSError, http.client.HTTPException, StoreError) as e:
            raise Stop(
                "error", f"{cid}: the bundle {key} was not stored ({e}); the campaign stays preparing", cid
            ) from None
        self.d.say(f"replenish: bundle {key} ({'stored' if new else 'already there'})")

    def post_tasks(
        self,
        root: Path,
        cid: str,
        plans: list[Path],
        *,
        dry: bool = False,
        policy: Path | None = None,
        release: str | EllipsisType | None = ...,
        fresh: bool = False,
    ) -> None:
        """Each plan's tasks through the poster, then the read-back, then the campaign running (not in a dry run;
        `dry`: the poster's dry run only, its checks and screens before anything is written). `policy`: the policy
        the plans are checked against (a resumed trial's own), the approval being the current policy's. `release`:
        the release the tasks name (a resumed trial's own, None for none), else this run's. `fresh`: the campaign
        was created by this run and has no task yet; a refusal of its first plan voids it."""
        from prove2me_agent.runtime.post import command as PC

        assert self.pol is not None
        dry = dry or self.a.dry_run
        approved_on = self.d.now().date()  # the day the poster checks the approval on (its first plan, next)
        posted: dict[Path, list[Json]] = {}
        for p in plans:
            js = self.a.out / f"tasks-{p.stem}{'-dry' if dry else ''}.json"
            o = PC.Options(
                plan=p,
                trial_file=None,
                root=root,
                dry_run=dry,
                allow_pii=False,
                no_bundle=False,
                show_spec=False,
                json_out=js,
                kind=self.pol.rules.kind,
                release=self.a.release if isinstance(release, EllipsisType) else release,
                policy=policy or self.a.policy,
                approval=self.a.policy if policy is not None else None,
                campaign=False,
                allow_shared_leaves=policy is not None,  # a resume: its leaves were checked when it was first posted
            )
            try:
                rc = self.d.post(o)
            except PC.SharedLeaves as e:
                raise self.shared(cid, e.held, created=fresh and not posted) from None
            except SystemExit as e:  # the poster refused before its first create
                why = f"post {p.name}: {e.code}"
                if fresh and not posted:
                    _ok, note = self.void_fresh(cid)
                    why += f"; {note}"
                raise Stop("error", why, cid) from None
            if rc != 0:
                raise Stop("error", f"post {p.name}: exit {rc}; the campaign stays preparing", cid)
            posted[p] = cast(list[Json], json.loads(js.read_text(encoding="utf-8")))
        ids = {str(t["id"]) for ts in posted.values() for t in ts}
        self.rep.setdefault("post", {})["tasks"] = len(ids)
        if dry:
            return
        missing, how = self.read_back(cid, ids)
        self.rep["post"]["read_back"] = {"by": how, "posted": len(ids), "missing": missing[:20]}
        if missing:
            raise Stop("error", f"read back: {len(missing)} of {len(ids)} tasks of {cid} are not listed", cid)
        reg = Registry(root / "leaves.jsonl")
        for p, ts in posted.items():
            plan = cast(Json, json.loads(p.read_text(encoding="utf-8")))
            C.after_post(plan, ts, self.d.api, reg, root, self.d.say, status=C_PREPARING)
        self.label_items(root, cid, plans, reg, approved_on)
        code, body = self.d.api.call("PATCH", "/campaigns/" + cid, {"status": "running"})
        if code != 200:
            raise Stop("error", f"PATCH campaign {cid} running: HTTP {code} {body.get('error', '')}", cid)

    def shared(self, cid: str, held: dict[str, list[str]], *, created: bool) -> Stop:
        """The poster's refusal of leaves other open trials hold (nothing written). `wait` when this run's own read
        did not show them held (the queue changed since: the next run selects on fresh data, as for a taken number);
        `error` when it did (the selection should have passed them over). `created`: the refusal came after the
        campaign was created and before any task of it; the campaign is voided, so no empty one is left preparing."""
        from prove2me_agent.runtime.post import busy

        seen = busy.held(self.tasks, cid, held)
        self.rep.setdefault("post", {})["shared_leaves"] = held
        if created:
            ok, note = self.void_fresh(cid)
            if not ok:
                return Stop("error", f"{cid}: open trials hold leaves of it: {busy.text(held)}; {note}", cid)
        if seen:
            why = f"the selection took leaves that open trials hold: {busy.text(seen)}; nothing posted"
            return Stop("error", f"{cid}: {why}", cid)
        why = f"open trials took leaves of it since this run's read: {busy.text(held)}; nothing posted"
        return Stop("wait", f"{cid}: {why}, next run selects on fresh data", cid)

    def void_fresh(self, cid: str) -> tuple[bool, str]:
        """The campaign this run created, voided after its first plan was refused before any task (so no empty one
        waits VOID_AFTER as preparing): whether it was, and the words for the reason."""
        try:
            ok, why = self.void({"id": cid, "labels": {"run": self.run_id}}), "it changed since it was read"
        except (OSError, http.client.HTTPException, Stop) as e:  # a response cut short is HTTPException
            ok, why = False, str(e) or type(e).__name__
        if ok:
            self.rep.setdefault("voided", []).append(cid)
            self.mark_voided(cid)
            return True, f"nothing posted; campaign {cid} voided"
        self.rep.setdefault("post", {})["not_voided"] = cid
        return False, f"nothing posted, but campaign {cid} was not voided ({why}): it stays preparing"

    def read_back(self, cid: str, ids: set[str]) -> tuple[list[str], str]:
        """The posted tasks that the gateway does not list. With a key, each task's own GET (not cached); without,
        the public list (a snapshot cached for 15 s), read again until it lists them or READBACK_WAIT_S passed."""
        api = self.d.api
        if api.keyed:
            missing: list[str] = []
            for tid in sorted(ids):
                code, _body = api.call("GET", "/tasks/" + tid)
                if code != 200:
                    missing.append(tid)
            return missing, "task GET"
        waited = 0.0
        while True:
            self.read_tasks()
            listed = {str(t.get("id")) for t in trial_tasks(self.tasks, cid)}
            missing = sorted(ids - listed)
            if not missing or waited >= READBACK_WAIT_S:
                return missing, f"public list ({waited:g} s)"
            self.d.sleep(READBACK_STEP_S)
            waited += READBACK_STEP_S

    def label_items(self, root: Path, cid: str, plans: list[Path], reg: Registry, approved_on: dt.date) -> None:
        """Each campaign item's register fields in its labels (campaignreg.py): the record a later selection reads
        the leaf's register line from, as no git file has it. Written while the campaign is still preparing; a write
        that fails, or leaves a posted leaf without its labels, is `error` (the next run's resume writes them)."""
        first = reg.first_lines()
        marks: dict[str, tuple[str | None, bool]] = {}
        for p in plans:
            for b in RP.blocks(cast(Json, json.loads(p.read_text(encoding="utf-8")))):
                raw_c, raw_o = b.get("classes"), b.get("orphans")
                classes = cast(Mapping[str, Any], raw_c if isinstance(raw_c, Mapping) else {})
                orphans = cast(Mapping[str, Any], raw_o if isinstance(raw_o, Mapping) else {})
                for leaf in RP.leaves(b):
                    cls = classes.get(leaf)
                    marks[leaf] = (str(cls) if cls else None, leaf in orphans)
        code, body = self.d.api.call("GET", "/campaigns/" + cid, auth=False)
        raw = body.get("campaign")
        camp = cast(Json, raw) if isinstance(raw, dict) else body
        if code != 200 or not camp:
            raise Stop(
                "error", f"{cid}: its items were not labelled (GET HTTP {code}); the campaign stays preparing", cid
            )
        items: list[Json] = []
        for it in cast(list[Any], camp.get("items") or []):
            if not isinstance(it, dict):
                continue
            item = C.stored_item(cast(Json, it))
            line = first.get(str(item["id"]))
            if line is not None:
                cls, orphan = marks.get(str(item["id"]), (None, None))
                item["labels"] = {**cast(Json, item["labels"]), **CR.register_labels(line, cls=cls, orphan=orphan)}
            items.append(item)
        want = sorted(leaf for leaf in marks if leaf in first)
        missing = sorted(set(want) - {str(i["id"]) for i in items if "theorem_id" in cast(Json, i["labels"])})
        if missing:
            raise Stop(
                "error",
                f"{cid}: {len(missing)} of {len(want)} posted leaves have no campaign item to label "
                f"({', '.join(missing[:5])}); the campaign stays preparing",
                cid,
            )
        assert self.pol is not None
        put: Json = {
            "title": camp.get("title") or C.title_of(cid),
            "status": C_PREPARING,
            # the approving policy and the day, for the writeback's approval line: as the campaign was created with it
            # (a campaign an older release created has none: the run that finishes it labels its own)
            "labels": {
                APPROVAL_LABEL: f"{self.pol.sha256[:12]} {approved_on.isoformat()}",
                **(camp.get("labels") or {}),
            },
            "items": items,
            **{k: camp[k] for k in ("text", "started_at") if camp.get(k)},
        }
        size = len(json.dumps(put).encode())
        if size > MAX_CAMPAIGN_BODY or len(items) > MAX_CAMPAIGN_ITEMS:
            self.rep.setdefault("post", {})["register_labels"] = "not written: over the gateway's limits"
            raise Stop(
                "error",
                f"{cid}: {len(items)} items, {size} bytes: over the gateway's limits; the campaign stays preparing",
                cid,
            )
        code, body = self.d.api.call("PUT", "/campaigns/" + cid, put)
        if code != 200:
            self.rep.setdefault("post", {})["register_labels"] = f"HTTP {code}"
            raise Stop(
                "error",
                f"{cid}: the register labels were not written (PUT HTTP {code} {body.get('error', '')}); "
                "the campaign stays preparing",
                cid,
            )
        self.rep.setdefault("post", {})["register_labels"] = len(want)

    # 7 -------------------------------------------------------------------------------------------------------------
    def finish(self, decision: Decision, reason: str, trial: str | None) -> int:
        t = self.trig
        exit_code = (EXIT_SOFT if self.a.dry_run or self.a.trigger_only else EXIT)[decision]
        self.rep.update({"decision": decision, "reason": reason, "trial": trial, "exit": exit_code})
        line = decision_line(decision, trial, t, reason, self.cat)
        self.rep["line"] = line
        try:
            self.a.out.mkdir(parents=True, exist_ok=True)
            (self.a.out / "replenish.json").write_text(json.dumps(self.rep, indent=1, default=str) + "\n")
        except OSError as e:
            self.d.say(f"replenish: warning: replenish.json not written ({e})")
        self.d.say(line)
        summary = self.d.env.get("GITHUB_STEP_SUMMARY")
        if summary:
            with Path(summary).open("a", encoding="utf-8") as f:
                f.write(f"`{line}`\n")
        self.heartbeat(decision, reason, t)
        return exit_code

    def heartbeat(self, decision: Decision, reason: str, t: trigger.Trigger | None) -> None:
        api = self.d.api
        # A trigger-only run makes public reads only: it never writes, and never stands in for the scheduled run's
        # heartbeat, even when a key is set.
        if self.a.dry_run or self.a.trigger_only or not api.keyed:
            return
        said: str = decision
        if self.short and decision == "post":  # the watch's mails quote the decision: a short trial says so there
            said = f"post (new half {self.short.get('new')} short)"
            if not self.short.get("new"):
                said = f"post ({self.short.get('size', 0) - self.short.get('leaves', 0)} leaves short)"
        body: Json = {
            "name": POSTED_BY,
            "decision": said,
            "reason": reason[:200],
            "lead_h": t.lead_h if t else None,
            "next_check_s": self.a.next_check_s,
        }
        try:
            code, got = api.call("POST", "/heartbeat", body)
        except OSError as e:
            self.d.say(f"replenish: heartbeat not sent ({e})")
            return
        if code == 404:
            self.d.say("replenish: the gateway has no heartbeat endpoint yet (HTTP 404)")
        elif code not in (200, 201, 204):
            self.d.say(f"replenish: heartbeat: HTTP {code} {got.get('error', '')}")


def _read(p: Path) -> Json:
    try:
        return cast(Json, json.loads(p.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}


def _fmt(x: float | int | None) -> str:
    return "-" if x is None else f"{x:g}"


def decision_line(
    decision: Decision, trial: str | None, t: trigger.Trigger | None, reason: str, cat: CS.Fetched | None = None
) -> str:
    r = " ".join(reason.replace('"', "'").split())
    return (
        f"decision={decision} trial={trial or '-'} lead_h={_fmt(t.lead_h if t else None)} "
        f"unfinished={_fmt(t.unfinished if t else None)} rate_measured={_fmt(t.rate_measured if t else None)} "
        f"rate_projected={_fmt(t.rate_projected if t else None)} slots={_fmt(t.slots if t else None)} "
        f"catalog={cat.label if cat else '-'} catalog_age_h={_fmt(cat.age_h if cat else None)} "
        f'reason="{r}"'
    )


def run(a: Args, d: Deps) -> int:
    r = Run(a, d)
    try:
        return r.finish(*r.steps())
    except Stop as s:
        return r.finish(s.decision, s.reason, s.trial)
    except Exception as e:
        if not isinstance(e, OSError | ValueError | http.client.HTTPException) and not _store_error(e):
            raise
        return r.finish("error", f"{type(e).__name__}: {e}", None)


def _store_error(e: BaseException) -> bool:
    """A store's error (only a run that imported the store can raise one: the module stays unloaded otherwise)."""
    st = sys.modules.get("prove2me_agent.runtime.store")
    return st is not None and isinstance(e, cast(type, st.StoreError))
