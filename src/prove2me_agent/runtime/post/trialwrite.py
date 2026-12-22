# SPDX-License-Identifier: Apache-2.0
"""A trial's posting files, written in the research layout that `p2m-runtime post` reads.

`p2m-runtime trial write FILE --root ROOT` takes a write file (`data/trial-write.schema.json`, `p2m-trial-write/1`):
the new leaves the trial adds (each one's prove2me row, its reading and why), the selection's header (as-of time,
mode, rubric, rules, the lane and the lane caps, the calibration leaf) and the trial's own documents (its settings
file `trials/tN.json` and its plans `plans/tN*.json`, written as given). It writes, into ROOT:

1. `raw/<folder>/selection.json` and its `mirror/` (`Definitions/Def_<slug>.lean` for each module of a leaf's
   definition closure, `Theorems/Thm_<slug>.lean` for its statement): the research runtime's selection record, key for
   key and byte for byte;
2. the documents under `files`, a settings file with two-space indents and a plan with one, as the research tools did;
3. the selection's new leaves at the end of `leaves.jsonl` (registry.sync for this folder), under the registry's lock.

Everything is built and checked before anything is written: each leaf's closure (resolved, no `sorry`, no axiom, at
most the selection's `rules.max_closure` modules, 4 when the rules do not say), the personal-data filter on every text
a task will carry, the leaf ids (registry.leaf_id) and the aliases (`N<k>`, after the registry's largest), the
preregistration (`problems`: every leaf in a lane its reading allows, no lane over its cap, every leaf on the runners'
Mathlib revision), the plans against the plan format and the settings file against its schema, and that each plan
block names leaves the registry will know. A rerun for the same leaves (a dry run before the approval, the approved
write after it) keeps their aliases and adds no registry line.

`p2m-runtime trial sync-ids --root ROOT` is the registry step alone, for every selection under raw/ (the research
layout's `p2m_ids.py sync`).
"""

from __future__ import annotations

import datetime as dt
import functools
import gzip
import json
import os
import re
import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any, cast

from jsonschema import Draft202012Validator

from prove2me_agent.common import pii
from prove2me_agent.runtime.post import approval
from prove2me_agent.runtime.post import plan as P
from prove2me_agent.runtime.post.registry import Registry, RegistryError, leaf_id, lock, selection_meta, sync
from prove2me_agent.selection import lean

Json = dict[str, Any]
SCHEMA = "p2m-trial-write/1"
DEFAULT_CLASSES = ("easy", "moderate")
HARD_CLASSES = ("moderate-hard", "hard")
WHY_MAX = 400  # a leaf's `why`, cut
ALIAS_PREFIX = "N"  # a new leaf's alias: N and the next number after the registry's largest
FILE_RE = re.compile(r"^(trials|plans)/t\d+[a-z0-9-]*\.json$")
NAME_RE = re.compile(r"^[^/\\\x00]+$")  # a mirror file's slug: one path component


class TrialWriteError(ValueError):
    """A write file the writer refuses (nothing is written)."""


@functools.cache
def _validator() -> Draft202012Validator:
    path = resources.files("prove2me_agent.runtime").joinpath("data", "trial-write.schema.json")
    return Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))


def errors(doc: object) -> list[str]:
    """Every way `doc` breaks the write file's format, as `path: message` lines."""
    found: list[Any] = list(_validator().iter_errors(cast(Any, doc)))  # pyright: ignore[reportUnknownMemberType]
    return sorted(f"{'/'.join(str(p) for p in e.absolute_path) or '(file)'}: {e.message}" for e in found)


def _read_json(path: Path) -> object:
    raw = path.read_bytes()
    return json.loads(gzip.decompress(raw) if path.suffix == ".gz" else raw)


def load(path: Path) -> Json:
    """A write file, validated, with its `definition_files` (relative to the file; JSON, or gzip'd JSON) merged in
    order under its inline `definitions`: TrialWriteError naming every error."""
    try:
        doc = _read_json(path)
    except (OSError, ValueError) as e:
        raise TrialWriteError(f"{path.name}: {e}") from None
    errs = errors(doc)
    if errs:
        raise TrialWriteError(f"{path.name} is not a write file:\n" + "\n".join(errs))
    d = cast(Json, doc)
    defs: Json = {}
    for f in cast(list[str], d.get("definition_files") or []):
        try:
            more = _read_json(path.parent / f)
        except (OSError, ValueError) as e:
            raise TrialWriteError(f"definition file {f}: {e}") from None
        if not isinstance(more, dict):
            raise TrialWriteError(f"definition file {f}: not an object")
        defs.update(cast(Json, more))
    defs.update(cast(Json, d.get("definitions") or {}))
    return {**d, "definitions": defs}


@functools.cache
def environment() -> Json:
    """The runners' environment, from the package's own Lean project: its toolchain and Mathlib revision."""
    env = resources.files("prove2me_agent.runtime").joinpath("data", "lean-env")
    manifest = json.loads(env.joinpath("lake-manifest.json").read_text(encoding="utf-8"))
    rev = next(p["rev"] for p in manifest["packages"] if p["name"] == "mathlib")
    return {"toolchain": env.joinpath("lean-toolchain").read_text(encoding="utf-8").strip(), "mathlib_rev": rev}


def lane_ok(lane: str, cls: object) -> bool:
    """A pre-registered leaf's lane against its reading: default needs easy/moderate, hard needs moderate-hard/hard;
    continuation and calibration leaves carry a reading for the record but are not chosen by it."""
    if lane in ("continuation", "calibration"):
        return True
    if lane == "default":
        return cls in DEFAULT_CLASSES
    if lane == "hard":
        return cls in HARD_CLASSES
    return False


def problems(sel: Json, caps: Mapping[str, int], rev: str) -> list[str]:
    """What keeps a selection from being posted: a leaf without a lane or reading, a lane its reading does not allow,
    a lane over its cap (one calibration leaf at most), a leaf off the runners' Mathlib revision `rev`."""
    p: list[str] = []
    by: dict[object, list[Json]] = {}
    for x in cast(list[Json], sel.get("preregistered") or []):
        lane = x.get("lane")
        by.setdefault(lane, []).append(x)
        if lane not in P.LANES:
            p.append(f"{x.get('leaf_id')}: lane {lane!r}")
        elif not lane_ok(str(lane), x.get("class")):
            p.append(f"{x['leaf_id']}: class {x.get('class')!r} is not allowed in the {lane} lane")
    for lf in cast(list[Json], sel.get("leaves") or []):
        if not lf.get("lane") or not lf.get("reading"):
            p.append(f"{lf.get('id')}: no lane or reading")
        if lf.get("mathlib_rev") != rev:
            p.append(f"{lf.get('id')}: environment {str(lf.get('mathlib_rev'))[:7]}, not the runners' {rev[:7]}")
    if (
        any(len(by.get(k, [])) > caps[k] for k in ("default", "hard", "continuation"))
        or len(by.get("calibration", [])) > 1
    ):
        p.append("a lane over its size: " + str({k: len(v) for k, v in by.items()}))
    return p


def _slug_ok(s: str) -> bool:
    return bool(NAME_RE.match(s)) and s not in (".", "..")


def leaf_record(
    row: Json,
    defs: Mapping[str, Any],
    alias: str,
    lane: str,
    reading: Json,
    reuse: bool,
    taken: dict[str, str],
    *,
    max_closure: int,
) -> tuple[Json, dict[str, str]]:
    """A selection.json leaf (the research layout's fields, in its order) and its mirror files (path -> text). Its
    closure may have at most `max_closure` definition modules, the selection's limit."""
    name = str(row["theorem_name"])
    if row.get("visibility", "public") != "public":
        raise TrialWriteError(
            f"{name}: not public (visibility {row.get('visibility')!r}); a selection goes to every runner"
        )
    order, probs = lean.closure(row, defs, max_closure=max_closure)
    if probs:
        raise TrialWriteError(f"{name}: closure problems {probs}")
    texts = [row["preamble"], row["formal_statement"], row.get("natural_language_statement") or ""]
    texts += [defs[s]["definition"] for s in order]
    if any(pii.hits(t) for t in texts):
        raise TrialWriteError(f"{name}: the personal-data filter would refuse it")
    slug = lean.slug(name)
    if not _slug_ok(slug) or not all(_slug_ok(s) for s in order):
        raise TrialWriteError(f"{name}: a file name with a path in it ({slug}, {order})")
    mirror = {f"Definitions/Def_{s}.lean": str(defs[s]["definition"]) for s in order}
    mirror[f"Theorems/Thm_{slug}.lean"] = f"{row['preamble']}\n\n{row['formal_statement']}"
    rec: Json = {
        "id": alias,
        "group": "open",
        "lane": lane,
        "leaf_id": leaf_id(row["theorem_id"], taken),
        "theorem_id": row["theorem_id"],
        "theorem_name": name,
        "slug": slug,
        "title": row.get("theorem_title"),
        "created_at": row["created_at"],
        "created_by": row.get("created_by_username"),
        "mathlib_rev": row.get("mathlib_rev"),
        "preamble": row["preamble"],
        "formal_statement": row["formal_statement"],
        "natural_language_statement": row.get("natural_language_statement") or "",
        "closure": order,
        "reading": reading,
        "reuse_likely": reuse,
        "why": "",
    }
    return rec, mirror


def cal_leaf(root: Path, alias: str, folder: str) -> Json:
    """The calibration leaf's record in its own selection."""
    f = root / "raw" / folder / "selection.json"
    try:
        sel = cast(Json, json.loads(f.read_text(encoding="utf-8")))
    except (OSError, ValueError) as e:
        raise TrialWriteError(f"calibration selection {folder}: {e}") from None
    hit = next((x for x in cast(list[Json], sel.get("leaves") or []) if x.get("id") == alias), None)
    if hit is None:
        raise TrialWriteError(f"calibration leaf {alias} is not in raw/{folder}/selection.json")
    return hit


@dataclass
class Prepared:
    """What a write file makes, checked, nothing written yet."""

    folder: str
    selection: Json
    mirror: dict[str, str] = field(default_factory=dict[str, str])
    files: dict[str, Json] = field(default_factory=dict[str, Json])

    @property
    def leaves(self) -> list[Json]:
        return cast(list[Json], self.selection["leaves"])


def _dump(path: str, doc: Json) -> str:
    """A document in the layout's text: a settings file with two-space indents, a plan or a selection with one."""
    return json.dumps(doc, ensure_ascii=False, indent=2 if path.startswith("trials/") else 1) + "\n"


def prepare(root: Path, wf: Json, reg: Registry) -> Prepared:
    """The selection, its mirror and the documents of a loaded write file, checked against the registry `reg`."""
    s = cast(Json, wf["selection"])
    folder = str(s["folder"])
    if not P.SELECTION_RE.match(folder):
        raise TrialWriteError(f"selection folder {folder!r}: a date, then [a-z0-9-]")
    approved = wf.get("approved")
    lane = str(s["lane"])
    env = cast(Json, s.get("environment") or environment())
    defs = cast(Json, wf["definitions"])
    max_closure = int(cast(Json, s["rules"]).get("max_closure", lean.MAX_CLOSURE))  # the selection's own limit
    firsts = reg.first_lines()
    others = [y for y in firsts.values() if y.get("selection") != folder]
    mine = {str(y["id"]): str(y["alias"]) for y in firsts.values() if y.get("selection") == folder}
    nums = [
        int(str(y["alias"])[1:])
        for y in others
        if str(y.get("alias", "")).startswith(ALIAS_PREFIX) and str(y["alias"])[1:].isdigit()
    ]
    taken = {str(y["id"]): str(y["theorem_id"]).replace("-", "") for y in others}
    nxt = max(nums, default=0) + 1
    leaves: list[Json] = []
    mirror: dict[str, str] = {}
    for x in cast(list[Json], s["leaves"]):
        row = cast(Json, x["row"])
        lid = leaf_id(row["theorem_id"], taken)
        alias = mine.get(lid) or f"{ALIAS_PREFIX}{nxt}"
        nxt += 1
        rec, files = leaf_record(
            row,
            defs,
            alias,
            lane,
            cast(Json, x["reading"]),
            bool(x.get("reuse_likely")),
            taken,
            max_closure=max_closure,
        )
        for k, want in (("leaf_id", x.get("leaf_id")), ("closure", x.get("closure"))):
            if want is not None and rec[k] != want:
                raise TrialWriteError(f"{row['theorem_name']}: {k} {rec[k]!r}, the write file expects {want!r}")
        rec["why"] = str(x["why"])[:WHY_MAX]
        orphan = bool(x.get("orphan"))
        rec.update(
            created_by=row.get("created_by_username"),
            orphan=orphan,
            orphan_parents=list(cast(list[Any], x.get("orphan_parents") or [])) if orphan else [],
            **({"notes": list(cast(list[str], x["notes"]))} if x.get("notes") else {}),
        )
        taken[lid] = str(row["theorem_id"]).replace("-", "")
        if any(y["leaf_id"] == lid for y in leaves):
            raise TrialWriteError(f"{lid}: twice in the write file")
        leaves.append(rec)
        mirror.update(files)
    cal = cast(Json, s["calibration"])
    crec = cal_leaf(root, str(cal["id"]), str(cal["selection"]))
    if reg.id_of(crec["theorem_id"]) not in (None, cal["leaf"]):
        raise TrialWriteError(f"calibration {cal['id']} is {reg.id_of(crec['theorem_id'])}, not {cal['leaf']}")
    sel: Json = {
        "snapshot": folder,
        "asof": s["asof"],
        "mode": s["mode"],
        "environment": {"toolchain": env["toolchain"], "mathlib_rev": env["mathlib_rev"]},
        "environment_unchanged": True,
        "rubric": s["rubric"],
        "rules": s["rules"],
        "approved": approved,
        "leaves": leaves,
        "reserves": [],
        "continuation": [],
        "calibration": {
            "id": cal["id"],
            "leaf": cal["leaf"],
            "selection": cal["selection"],
            "theorem_id": crec["theorem_id"],
        },
        "preregistered": [
            {
                "leaf_id": lf["leaf_id"],
                "alias": lf["id"],
                "lane": lane,
                "selection": folder,
                "class": lf["reading"].get("class"),
                "signals": lf["reading"].get("signals"),
                "orphan": lf["orphan"],
            }
            for lf in leaves
        ],
    }
    caps = cast(Mapping[str, int], s["caps"])
    bad = problems(sel, caps, str(env["mathlib_rev"]))
    if bad:
        raise TrialWriteError("the preregistration does not hold: " + "; ".join(bad))
    files = cast(dict[str, Json], wf.get("files") or {})
    new_ids = {str(lf["leaf_id"]) for lf in leaves}
    for path, doc in files.items():
        _check_file(path, doc, approved, folder, new_ids, reg)
    return Prepared(folder, sel, mirror, dict(files))


def _check_file(path: str, doc: Json, approved: object, folder: str, new_ids: set[str], reg: Registry) -> None:
    if not FILE_RE.match(path):
        raise TrialWriteError(f"files: {path!r} is not trials/tN*.json or plans/tN*.json")
    if path.startswith("trials/"):
        v = approval._validator("prove2me_agent.runtime", "trial-settings.schema.json")  # pyright: ignore[reportPrivateUsage]
        found: list[Any] = list(v.iter_errors(cast(Any, doc)))  # pyright: ignore[reportUnknownMemberType]
        if found:
            raise TrialWriteError(f"{path}: " + "; ".join(sorted(str(e.message) for e in found)))
        if doc.get("approved") != approved:
            raise TrialWriteError(f"{path}: its approval line is not the write file's `approved`")
        return
    errs = P.errors(doc)
    if errs:
        raise TrialWriteError(f"{path} is not a plan: " + "; ".join(errs))
    for b in cast(list[Json], doc["blocks"]):
        sel = str(b["selection"])
        for lid in cast(list[str], b["leaves"]):
            if sel == folder:
                if lid not in new_ids:
                    raise TrialWriteError(f"{path}: {lid} is not one of selection {folder}'s new leaves")
                continue
            try:
                reg.alias_in(lid, sel)
            except RegistryError as e:
                raise TrialWriteError(f"{path}: {e}") from None


def write(root: Path, wf: Json, today: str, dry_run: bool = False) -> tuple[Prepared, list[Json]]:
    """Prepare under the registry's lock, then write the selection, its mirror and the documents, then append the
    selection's new registry lines. A dry run writes nothing and returns the lines it would add."""
    path = root / "leaves.jsonl"
    with lock(path):
        reg = Registry(path)
        prep = prepare(root, wf, reg)
        raw = root / "raw" / prep.folder
        old_sel = raw / "selection.json"
        if raw.exists():
            try:
                old = [x["leaf_id"] for x in json.loads(old_sel.read_text(encoding="utf-8"))["leaves"]]
            except (OSError, ValueError, KeyError, TypeError) as e:
                raise TrialWriteError(f"raw/{prep.folder} is there and its selection.json does not read: {e}") from None
            ids = [lf["leaf_id"] for lf in prep.leaves]
            registered = {str(y["id"]) for y in reg.lines if y.get("selection") == prep.folder}
            if old != ids or not registered <= set(ids):
                raise TrialWriteError(f"raw/{prep.folder} holds other leaves ({old}); choose another folder")
        if dry_run:
            return prep, _lines_for(prep, reg, today)
        tree = {f"mirror/{rel}": text for rel, text in prep.mirror.items()}
        tree["selection.json"] = _dump("raw/selection.json", prep.selection)
        _replace_dir(raw, tree)
        for rel, doc in prep.files.items():
            _replace_file(root / rel, _dump(rel, doc))
        new = sync(root / "raw", reg, today, only=prep.folder)
        Registry(path).append(new)
        return prep, new


def _replace_file(path: Path, text: str) -> None:
    """`path` holds `text` or its old content, never a part: a new file in its folder, renamed over it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _replace_dir(d: Path, files: Mapping[str, str]) -> None:
    """`d` holding exactly `files` (relative path -> text): built in a new folder beside it, then renamed into its
    place; the old folder is removed only after. A failure leaves the old folder as it was."""
    d.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{d.name}.", dir=d.parent))
    old = tmp.with_name(tmp.name + ".old")
    try:
        for rel, text in files.items():
            f = tmp / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text, encoding="utf-8")
        if d.exists():
            d.rename(old)
        tmp.rename(d)
    except BaseException:
        if old.exists() and not d.exists():
            old.rename(d)
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    shutil.rmtree(old, ignore_errors=True)


def _lines_for(prep: Prepared, reg: Registry, today: str) -> list[Json]:
    """The registry lines the write would add (from the prepared selection, not the files on disk)."""
    origin, first = selection_meta(prep.selection, prep.folder)
    out: list[Json] = []
    for lf in prep.leaves:
        line = reg.add(lf, prep.folder, origin, first, today)
        if line:
            out.append(line)
    return out


def sync_ids(root: Path, today: str, dry_run: bool = False) -> list[Json]:
    """Every selection's leaves under raw/ not yet in leaves.jsonl, appended (the research layout's sync)."""
    path = root / "leaves.jsonl"
    with lock(path):
        reg = Registry(path)
        new = sync(root / "raw", reg, today)
        if not dry_run:
            Registry(path).append(new)
    return new


def today() -> str:
    """The local date (a registry line's `added`)."""
    return dt.datetime.now().astimezone().date().isoformat()


def main(action: str, file: Path | None, root: Path, day: str | None, dry_run: bool) -> int:
    """`p2m-runtime trial write FILE` or `trial sync-ids`: what was (or would be) written, one line each."""
    day = day or today()
    verb = "would add" if dry_run else "added"
    try:
        if action == "sync-ids":
            new = sync_ids(root, day, dry_run)
        else:
            if file is None:
                print("trial write FILE --root ROOT: the write file is missing")
                return 2
            prep, new = write(root, load(file), day, dry_run)
            for lf in prep.leaves:
                print(f"{lf['id']} {lf['leaf_id']} {lf['theorem_name']} (closure {len(lf['closure'])})")
            wrote = "would write" if dry_run else "wrote"
            print(f"{wrote} raw/{prep.folder}/selection.json, {len(prep.mirror)} mirror files")
            for rel in prep.files:
                print(f"{wrote} {rel}")
    except (TrialWriteError, RegistryError) as e:
        print(f"trial {action}: {e}")
        return 1
    for line in new:
        print(f"{verb} {line['id']} {line['alias']} ({line['selection']})")
    print(f"{len(new)} new registry line(s)")
    return 0
