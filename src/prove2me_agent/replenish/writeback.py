# SPDX-License-Identifier: Apache-2.0
"""`p2m-select writeback`: an automatic trial's records, from its replenisher bundle, into a trial records folder.

The replenisher writes no git file (docs/replenisher.md): what it posted is its campaign on the gateway and the bundle
of its posting root in the store (`env/replenish/sha256-<hex>/root.tar.gz`, the campaign's `bundle` label). This
writes that trial into a records folder laid out as the hand selections' (the folder that holds `leaves.jsonl`,
`plans/`, `trials/` and `raw/`):

- the register: the bundle's `leaves.jsonl` lines whose leaf id the folder's register does not have, appended in the
  bundle's order under the register's lock (`registry.lock`). A line is never rewritten; a bundle line whose leaf id
  the register has with another line, or whose theorem it has under another id, is refused. A line the selection
  rebuilt from an earlier replenisher trial's campaign labels (no origin, no first seen) is never written: it matches
  the full line that trial's own writeback wrote, or is left to it;
- `plans/<trial>-mh.json` and `plans/<trial>.json` (refused when the bundle lacks either), other
  `plans/<trial>-*.json`, and `trials/<trial>.json`, the last with `approved` set to the standing approval line, and
  its `decisions` given the entry the poster adds for it
  (`policy.apply`; the bundle was packed before the poster wrote either). The line is that of the policy the
  campaign's `approval` label names (`<sha256[:12]> <day>`; the day is the entry's): the bundle's copy
  (`replenish-policy.json`), or, for a campaign an older release created and a later run finished under another
  policy, that policy given with `--policy`, which is then kept beside the selection's record as
  `approval-policy.json` (both screened for personal data). A local bundle takes the label given with `--approval`; a
  campaign without the label (posted before it was written) and a local bundle without `--approval` take the copy's
  line and the trial file's date;
- every `raw/<selection>/` the bundle holds: the trial's new selection, and the earlier ones its retries and its
  calibration leaf come from (already in the folder, so checked and skipped);
- the selection's record, `auto.json` and `replenish-policy.json`, under `raw/<date>/<trial>-selection/` (the trial
  file's date), where a hand selection keeps its selection files.

A file already there with the same bytes is skipped; one with other bytes is refused, naming it, and then nothing is
written. A second run therefore writes nothing and says so. A dry run lists what it would write. Nothing is committed:
the folder's git is the caller's.

The bundle is a local file, or the store's: the campaign is looked up in the gateway's public campaign list (no key)
and must be the replenisher's (`posted_by=replenisher`), not voided and no longer preparing; its `bundle` label names
the key, the bytes fetched must hash to it, and the bundle's plans must be the campaign's (`plan_sha256`). A bundle
unpacks as `catalog_store.unpack` unpacks a snapshot: regular files and folders only, safe paths, bounded sizes.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import tempfile
import zlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from prove2me_agent.common import pii
from prove2me_agent.replenish import gw
from prove2me_agent.replenish import policy as RP
from prove2me_agent.replenish import run as R
from prove2me_agent.runtime.post.registry import FIELDS, LEAF_ID_RE, Registry, RegistryError, lock
from prove2me_agent.selection import catalog_store as CS

Json = dict[str, Any]
KEY = re.compile(re.escape(R.BUNDLE_PREFIX) + r"sha256-([0-9a-f]{64})/" + re.escape(R.ROOT_TAR))
SELECTION = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]{0,79}")  # runtime.store.SELECTION (that module needs the harness)
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
REGISTER = "leaves.jsonl"
AUTO = "auto.json"
APPROVAL_POLICY = "approval-policy.json"  # the approving policy, when it is not the bundle's copy (a resume)
NOT_RECORDS = frozenset({REGISTER + ".lock"})  # in a root, never a record
MAX_BUNDLE_BYTES = CS.MAX_TAR_BYTES


class WritebackError(ValueError):
    """A writeback refused; nothing was written."""


@dataclass
class Plan:
    """What a writeback writes into the records folder, and what is there already."""

    trial: str
    writes: list[tuple[str, bytes]] = field(default_factory=lambda: list[tuple[str, bytes]]())
    same: list[str] = field(default_factory=lambda: list[str]())
    lines: list[Json] = field(default_factory=lambda: list[Json]())
    lines_there: int = 0
    from_labels: list[str] = field(default_factory=lambda: list[str]())  # leaf ids left to their own trial
    left_out: list[str] = field(default_factory=lambda: list[str]())

    @property
    def empty(self) -> bool:
        return not self.writes and not self.lines


def _labels(c: Mapping[str, Any]) -> Mapping[str, Any]:
    raw = c.get("labels")
    return cast(Mapping[str, Any], raw) if isinstance(raw, Mapping) else {}


def check_trial(cid: str) -> int:
    m = R.TRIAL.fullmatch(cid)
    if not m:
        raise WritebackError(f"{cid[:40]!r} is not a trial (tN)")
    return int(m[1])


def campaign_bundle(camps: Sequence[Mapping[str, Any]], cid: str) -> tuple[str, str, tuple[str, str] | None]:
    """The campaign's bundle key, its plans' sha256 and its approval label (None without one): refused unless the
    replenisher posted it, it was not voided and it is no longer preparing (a resume may still post its tasks, or void
    it)."""
    c = next((x for x in camps if str(x.get("id")) == cid), None)
    if c is None:
        raise WritebackError(f"no campaign {cid} on the gateway")
    labels = _labels(c)
    if labels.get("posted_by") != R.POSTED_BY:
        raise WritebackError(f"{cid} was not posted by the replenisher (posted_by={labels.get('posted_by')!r})")
    if R.voided(c):
        raise WritebackError(f"{cid} was voided (by run {labels.get('voided')}): it posted no trial")
    if c.get("status") == R.C_PREPARING:
        raise WritebackError(f"{cid} is still preparing: the replenisher has not finished posting it")
    key = str(labels.get("bundle") or "")
    if not KEY.fullmatch(key):
        raise WritebackError(f"{cid}: its bundle label {key[:120]!r} is not a replenisher bundle key")
    sha = str(labels.get("plan_sha256") or "")
    if not sha:
        raise WritebackError(f"{cid}: no plan_sha256 label")
    appr = labels.get(R.APPROVAL_LABEL)
    return key, sha, None if appr is None else parse_approval(str(appr), f"{cid}: its approval label")


def parse_approval(value: str, what: str) -> tuple[str, str]:
    """An approval label's value, `<policy sha256[:12]> <YYYY-MM-DD>` (a real day), as (sha256[:12], day)."""
    m = R.APPROVAL_VALUE.fullmatch(value)
    try:
        ok = m is not None and dt.date.fromisoformat(m[2]).isoformat() == m[2]
    except ValueError:
        ok = False
    if not m or not ok:
        raise WritebackError(f"{what} {value[:80]!r} is not '<policy sha256[:12]> <YYYY-MM-DD>'")
    return m[1], m[2]


def fetch(store: R.Blobs, key: str) -> bytes:
    """The bundle under `key`, whose bytes must hash to the key."""
    m = KEY.fullmatch(key)
    if not m:
        raise WritebackError(f"{key[:120]!r} is not a replenisher bundle key")
    data = store.get_or_none(key)
    if data is None:
        raise WritebackError(f"the bundle {key} is not in the store")
    if len(data) > MAX_BUNDLE_BYTES:
        raise WritebackError(f"the bundle {key}: {len(data)} bytes, over {MAX_BUNDLE_BYTES}")
    if hashlib.sha256(data).hexdigest() != m[1]:
        raise WritebackError(f"the store's {key} does not hash to its key")
    return data


@dataclass(frozen=True)
class Source:
    """A bundle's bytes and, when it came by the gateway, the campaign's plans' sha256 to check them against and its
    approval label (the approving policy's sha256[:12] and the day; None without the label)."""

    data: bytes
    plan_sha256: str | None
    where: str
    approval: tuple[str, str] | None = None


def from_gateway(api: gw.Api, store: Callable[[], R.Blobs], cid: str) -> Source:
    """The campaign's bundle from the store, by its label on the gateway (public reads; the store opened only once
    the campaign passed)."""
    check_trial(cid)
    key, sha, approval = campaign_bundle(gw.campaigns(api), cid)
    return Source(fetch(store(), key), sha, key, approval)


def from_file(path: Path, approval: str | None = None) -> Source:
    """A local bundle; `approval`: its campaign's approval label, copied from the gateway (none: the bundle's copy
    approves it, on the trial file's date)."""
    appr = parse_approval(approval, "--approval") if approval is not None else None
    size = path.stat().st_size
    if size > MAX_BUNDLE_BYTES:
        raise WritebackError(f"{path.name}: {size} bytes, over {MAX_BUNDLE_BYTES}")
    return Source(path.read_bytes(), None, str(path), appr)


def unpack(data: bytes, dest: Path) -> None:
    try:
        CS.unpack(data, dest)
    except (CS.CatalogStoreError, zlib.error) as e:  # corrupt deflate data is a zlib.error, not an OSError
        raise WritebackError(f"the bundle does not unpack: {e}") from None


def _json_file(p: Path, what: str) -> Json:
    try:
        d: object = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise WritebackError(f"the bundle's {what}: {e}") from None
    if not isinstance(d, dict):
        raise WritebackError(f"the bundle's {what}: not an object")
    return cast(Json, d)


def _norm(x: Mapping[str, Any]) -> Json:
    """A register line as the register keeps it (`Registry.append`: its fields, in order)."""
    return {k: x.get(k) for k in FIELDS}


LABEL_FIELDS = ("id", "theorem_id", "theorem", "alias", "selection", "group", "added")


def from_labels(x: Json) -> bool:
    """A register line a selection rebuilt from a campaign's item labels (`campaignreg.lines`, for a replenisher
    trial not yet in its register): no origin and no first seen, which every line a selection writes has."""
    return x.get("origin") is None and x.get("first_seen") is None


def _labels_match(x: Json, line: Json) -> bool:
    """`line` (the register's) is the one the labels in `x` were taken from: every field the labels gave agrees (a
    label over the gateway's size limit was left out)."""
    return all(x[k] is None or x[k] == line.get(k) for k in LABEL_FIELDS)


def _key(x: Json) -> str:
    return json.dumps(x, ensure_ascii=False, sort_keys=True)


def _dump(x: Json) -> str:
    return json.dumps(x, ensure_ascii=False) + "\n"


def _strings(x: object) -> list[str]:
    """Every key and string in a decoded JSON value."""
    if isinstance(x, str):
        return [x]
    if isinstance(x, dict):
        return [s for k, v in cast(Json, x).items() for s in (k, *_strings(v))]
    if isinstance(x, list):
        return [s for v in cast(list[Any], x) for s in _strings(v)]
    return []


def _screen(data: bytes, what: str) -> None:
    """A policy that goes into the records (its approval text into the trial file) through the personal-data screen,
    as written and as JSON decodes it: each string alone, so an escaped `@` or newline hides nothing."""
    parts = [data.decode("utf-8", errors="replace")]
    with contextlib.suppress(ValueError):
        parts += _strings(json.loads(data))
    found = [h for p in parts for h in pii.hits(p)]
    if found:
        kinds = ", ".join(sorted({h.get("kind", "?") for h in found}))
        raise WritebackError(f"{what}: it holds personal data ({kinds}): not written into the records")


def _approval(
    cid: str, copy: bytes, approval: tuple[str, str] | None, policy: bytes | None, date: str
) -> tuple[str, str, bytes | None]:
    """The trial's approval line, the day of its decisions entry, and the approving policy's bytes when it is not the
    bundle's copy (`policy`, the one the campaign's label names)."""
    try:
        if approval is None:
            if policy is not None:
                raise WritebackError(
                    f"--policy: {cid} names no approving policy (no approval label on its campaign, or a local "
                    "bundle without --approval): its bundle's copy approves it"
                )
            return RP.standing_line(copy, f"the bundle's {R.POLICY_COPY}"), date, None
        want, on = approval
        if hashlib.sha256(copy).hexdigest()[:12] == want:
            return RP.standing_line(copy, f"the bundle's {R.POLICY_COPY}"), on, None
        given = hashlib.sha256(policy).hexdigest()[:12] if policy is not None else None
        if policy is None or given != want:
            raise WritebackError(
                f"{cid} was approved under the policy {want} (its campaign's approval label), not its bundle's copy "
                f"({hashlib.sha256(copy).hexdigest()[:12]}; finished under a later policy): give that policy with "
                f"--policy{f' (the one given is {given})' if given else ''}"
            )
        _screen(policy, "--policy")
        return RP.standing_line(policy, "--policy"), on, policy
    except RP.PolicyError as e:
        raise WritebackError(str(e)) from None


def _files(
    root: Path, cid: str, approval: tuple[str, str] | None = None, policy: bytes | None = None
) -> tuple[list[tuple[str, bytes]], list[str]]:
    """The records the root gives (path in the records folder, bytes), and the root's files left out."""
    n = check_trial(cid)
    auto = _json_file(root / AUTO, AUTO)
    if auto.get("trial") != cid:
        raise WritebackError(f"the bundle's {AUTO} is trial {auto.get('trial')!r}, not {cid}")
    trial_rel = f"trials/{cid}.json"
    doc = _json_file(root / trial_rel, trial_rel)
    if doc.get("trial") != n:
        raise WritebackError(f"the bundle's {trial_rel} is trial {doc.get('trial')!r}, not {n}")
    date = str(doc.get("date") or "")
    if not DATE.fullmatch(date):
        raise WritebackError(f"the bundle's {trial_rel} has no date (YYYY-MM-DD)")
    pol = root / R.POLICY_COPY
    if not pol.is_file():
        raise WritebackError(f"the bundle holds no {R.POLICY_COPY}: the approval line cannot be computed")
    pol_bytes = pol.read_bytes()
    _screen(pol_bytes, f"the bundle's {R.POLICY_COPY}")
    line, on, approving = _approval(cid, pol_bytes, approval, policy, date)
    if doc.get("approved") not in (None, line):
        raise WritebackError(f"the bundle's {trial_rel} already has another approval line: {doc.get('approved')!r}")
    # what the poster wrote into its own copy once the post passed (policy.apply): the line and its decisions entry
    doc["approved"] = line
    dec = doc.get("decisions")
    if isinstance(dec, list) and not any(
        isinstance(x, dict) and cast(Json, x).get("text") == line for x in cast(list[Any], dec)
    ):
        cast(list[Any], dec).append({"on": on, "by": RP.STANDING, "text": line})
    plans = sorted(
        p
        for p in (root / "plans").glob(f"{cid}*.json")
        if p.is_file() and (p.name == f"{cid}.json" or p.name.startswith(f"{cid}-"))
    )
    for name in (f"{cid}-mh.json", f"{cid}.json"):  # the selection's plan and the calibration plan (selection.auto)
        if not (root / "plans" / name).is_file():
            raise WritebackError(f"the bundle holds no plans/{name}")
    out: list[tuple[str, bytes]] = [(p.relative_to(root).as_posix(), p.read_bytes()) for p in plans]
    out.append((trial_rel, (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode()))
    raw = root / "raw"
    for d in sorted(raw.iterdir()) if raw.is_dir() else []:
        if not d.is_dir() or not SELECTION.fullmatch(d.name) or not (d / "selection.json").is_file():
            raise WritebackError(f"the bundle's raw/{d.name[:80]} is not a selection (raw/<name>/selection.json)")
        out.extend((p.relative_to(root).as_posix(), p.read_bytes()) for p in sorted(d.rglob("*")) if p.is_file())
    record = f"raw/{date}/{cid}-selection"
    out.append((f"{record}/{AUTO}", (root / AUTO).read_bytes()))
    out.append((f"{record}/{R.POLICY_COPY}", pol_bytes))
    if approving is not None:
        out.append((f"{record}/{APPROVAL_POLICY}", approving))
    taken = {r for r, _ in out}
    used = {AUTO, R.POLICY_COPY, REGISTER, *NOT_RECORDS} | taken
    left = sorted(r for p in root.rglob("*") if p.is_file() and (r := p.relative_to(root).as_posix()) not in used)
    return out, left


def _target(records: Path, rel: str) -> Path:
    """`rel` in the records folder, refused where a folder on its way there (or the file) is a link, or where a
    folder on its way is not a folder."""
    p = records
    parts = rel.split("/")
    for i, part in enumerate(parts):
        p = p / part
        if p.is_symlink():
            raise WritebackError(f"{p.relative_to(records).as_posix()} in the records folder is a link")
        if i < len(parts) - 1 and p.exists() and not p.is_dir():
            raise WritebackError(f"{p.relative_to(records).as_posix()} in the records folder is not a folder")
    return p


def _register(root: Path, records: Path, plan: Plan) -> None:
    """The bundle's register lines the records' register lacks, into `plan` (checked as the register would read them
    with those lines appended)."""
    src = root / REGISTER
    if not src.is_file():
        raise WritebackError(f"the bundle holds no {REGISTER}")
    dest = records / REGISTER
    try:
        reg = Registry(dest)
    except RegistryError as e:
        raise WritebackError(f"the records' {e}") from None
    there = {_key(_norm(x)) for x in reg.lines}
    ids = set(reg.taken)
    by_id: dict[str, list[Json]] = {}
    for x in reg.lines:
        by_id.setdefault(str(x.get("id")), []).append(x)
    seen: set[str] = set()
    for n, text in enumerate(src.read_text(encoding="utf-8").splitlines(), 1):
        if not text.strip():
            continue
        try:
            row: object = json.loads(text)
        except ValueError as e:
            raise WritebackError(f"the bundle's {REGISTER}:{n}: {e}") from None
        if not isinstance(row, dict) or not LEAF_ID_RE.match(str(cast(Json, row).get("id") or "")):
            raise WritebackError(f"the bundle's {REGISTER}:{n}: not a register line with a leaf id")
        line = _norm(cast(Json, row))
        k = _key(line)
        if k in there:
            plan.lines_there += 1
        elif from_labels(line):
            # Another replenisher trial's leaf, as this trial's selection saw it on the gateway: the register's line
            # (written back from that trial's own bundle) is the full one. Not in yet: that trial's writeback adds it.
            if any(_labels_match(line, x) for x in by_id.get(str(line["id"]), [])):
                plan.lines_there += 1
            elif line["id"] in ids:
                raise WritebackError(
                    f"register: {line['id']} is in the records' {REGISTER} with another line than the one the "
                    f"bundle rebuilt from the gateway's labels ({REGISTER}:{n})"
                )
            else:
                plan.from_labels.append(str(line["id"]))
        elif line["id"] in ids:
            raise WritebackError(
                f"register: {line['id']} is in the records' {REGISTER} with another line than the bundle's "
                f"({REGISTER}:{n})"
            )
        elif k not in seen:
            seen.add(k)
            plan.lines.append(line)
    if not plan.lines:
        return
    text = dest.read_text(encoding="utf-8")
    if text and not text.endswith("\n"):
        text += "\n"
    with tempfile.TemporaryDirectory(prefix="p2m-writeback-") as t:
        check = Path(t) / REGISTER
        check.write_text(text + "".join(_dump(x) for x in plan.lines), encoding="utf-8")
        try:
            Registry(check)
        except RegistryError as e:
            raise WritebackError(f"register: with the bundle's lines appended, {e}") from None


def make_plan(
    root: Path, records: Path, cid: str, approval: tuple[str, str] | None = None, policy: bytes | None = None
) -> Plan:
    """What writing the unpacked bundle `root` back into `records` writes; WritebackError when anything conflicts."""
    plan = Plan(trial=cid)
    files, plan.left_out = _files(root, cid, approval, policy)
    seen: dict[str, bytes] = {}
    for rel, data in files:
        if rel in seen:
            if seen[rel] != data:
                raise WritebackError(f"{rel}: the bundle gives it twice, with other bytes")
            continue
        seen[rel] = data
        p = _target(records, rel)
        if p.exists() and not p.is_file():
            raise WritebackError(f"{rel} in the records folder is not a file")
        if p.is_file():
            if p.read_bytes() != data:
                raise WritebackError(f"{rel} is in the records folder with other bytes than the bundle's")
            plan.same.append(rel)
        else:
            plan.writes.append((rel, data))
    _register(root, records, plan)
    return plan


def _replace(p: Path, data: bytes) -> None:
    """`p` with `data`, written beside it and renamed into place."""
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=f".{p.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if p.exists():
            os.chmod(tmp, p.stat().st_mode & 0o777)
        else:
            os.chmod(tmp, 0o644)
        os.replace(tmp, p)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _write(records: Path, plan: Plan) -> None:
    for rel, data in plan.writes:
        p = _target(records, rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        _replace(p, data)
    if plan.lines:
        # The register's lines as they were, and the new ones after them, replaced in one step: a write cut short
        # leaves the register as it was (the lock is held, so nobody appended since it was read).
        dest = _target(records, REGISTER)
        text = dest.read_text(encoding="utf-8")
        if text and not text.endswith("\n"):  # never join a line onto the last one
            text += "\n"
        _replace(dest, (text + "".join(_dump(x) for x in plan.lines)).encode())


def writeback(src: Source, records: Path, cid: str, *, dry_run: bool, policy: bytes | None = None) -> Plan:
    """The trial `cid` from the bundle `src` into the records folder (dry: planned only). The plan is made, and the
    files and the register lines written, under the register's lock. `policy`: the approving policy's bytes, needed
    only when the campaign's approval label names another policy than the bundle's copy."""
    check_trial(cid)
    _target(records, REGISTER)
    _target(records, REGISTER + ".lock")
    if not (records / REGISTER).is_file():
        raise WritebackError(f"{records} holds no {REGISTER}: not a trial records folder")
    with tempfile.TemporaryDirectory(prefix="p2m-writeback-") as t:
        root = Path(t) / "root"
        unpack(src.data, root)
        if src.plan_sha256 is not None and R.plan_sha256(root, R.plans_of(root, cid)) != src.plan_sha256:
            raise WritebackError(f"{cid}: the bundle's plans are not the campaign's (plan_sha256)")
        if dry_run:
            return make_plan(root, records, cid, src.approval, policy)
        with lock(records / REGISTER):
            plan = make_plan(root, records, cid, src.approval, policy)
            _write(records, plan)
            return plan


def summary(plan: Plan, *, dry_run: bool) -> list[str]:
    """The lines a writeback prints: each file it writes (or would), then the counts."""
    verb = "would write" if dry_run else "wrote"
    out = [f"writeback: {verb} {rel}" for rel, _ in plan.writes]
    out += [f"writeback: left out (not a record): {rel}" for rel in plan.left_out]
    if plan.from_labels:
        out.append(
            f"writeback: left to their own trial's writeback (lines rebuilt from the gateway's labels): "
            f"{', '.join(plan.from_labels)}"
        )
    if plan.empty:
        out.append(
            f"writeback: {plan.trial}: nothing to write: the records already hold it "
            f"({len(plan.same)} files, {plan.lines_there} register lines)"
        )
        return out
    out.append(
        f"writeback: {plan.trial}{' (dry run)' if dry_run else ''}: {len(plan.writes)} files "
        f"{'to write' if dry_run else 'written'}, {len(plan.same)} already there; {len(plan.lines)} register lines "
        f"{'to add' if dry_run else 'added'}, {plan.lines_there} already there"
    )
    return out
