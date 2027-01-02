# SPDX-License-Identifier: Apache-2.0
"""p2m-select's commands for an automatic selection (`auto.py` has the steps):

    p2m-select auto --rules RULES.json (--catalog DIR | --catalog-from-store) --tasks TASKS.json.gz --out ROOT
                    [--registry leaves.jsonl] [--selections DIR] [--state DIR] [--taken-seed FILE] [--cache DIR]
                    [--trial N] [--approved LINE] [--dry-run] [--recheck-from RECHECK.json ... [--replay]]
    p2m-select catalog-publish --catalog DIR [--registry leaves.jsonl] [--selections DIR]
                               [--taken-seed FILE | --state DIR] [--source TEXT] [--dry-run]
                                                     the catalog (and the selection's other inputs) as a snapshot
                                                     in the store (catalog_store.py)
    p2m-select writeback --campaign tN --records DIR [--bundle FILE [--approval LABEL]] [--policy FILE] [--dry-run]
                                                     an automatic trial's records from its replenisher bundle
                                                     (replenish/writeback.py)
    p2m-select fetch-tasks OUT [--gateway URL]       the gateway's public task list (no key), to OUT (.json or .json.gz)
    p2m-select export-taken --state DIR OUT          the old state's `taken`, as a seed file for --taken-seed

`auto` writes ROOT (it must be new or empty): the posting root and `auto.json`. With `--dry-run` it writes
`auto.json` only and asks prove2me nothing: the candidates count as rechecked unless `--recheck-from` gives recorded
results. `--recheck-from` alone also writes `auto.json` only (recorded results match a leaf, not its statement now):
a root from recorded results needs `--replay` as well (a replay of an earlier selection). Without either, the live
recheck needs P2M_API_KEY. The root is built beside ROOT and renamed into place with its `auto.json` in it, so a
root without its record is never seen. Only writing the root needs the harness; choosing does not. `--state` is only
read (its history's `taken` and its definitions); `--cache` holds the lookup cache and the definitions this command
fetches (never the state folder).

`--catalog-from-store` reads the catalog from the store instead of a folder (catalog_store.py: the pointer
`catalog/latest.json`, then its tarball, checked and unpacked into a temporary folder) and records the snapshot
(`catalog_store`: sha256, published_at, age_h) in `auto.json`. When the snapshot holds the other inputs, each one
not given (`--registry`, `--selections`, `--taken-seed` unless `--state` or `--taken-seed` is given) comes from it,
and `catalog_store.inputs.used` lists those. `--catalog DIR --catalog-pointer FILE` records the pointer a folder was
fetched by (the replenisher fetches it itself). `catalog-publish` checks the folder as `auto` reads it (a catalog
`auto` refuses is refused) and the other inputs given (the register and the taken seed parse, each selection.json is
an object), packs them, writes the tarballs and their manifests, then the pointer, and prints the pointer; `--state`
packs the state's `taken` as the seed. `--dry-run` packs and prints it without writing. Both use the store that
P2M_S3_BUCKET and P2M_S3_REGION (or P2M_S3_DIR) name, and need the harness.

Exit status: 0 a trial written (or, dry, chosen), a short one included: a new half the candidates cannot fill is
filled with more retries, and the trial is written when it has a new leaf and at least half the rules' size
(`auto.json`: `short`, and `reason` says how short); 1 refused (the message says why; nothing written); 2 a usage
error; EXIT_SHORT (3) no trial can be written (no new leaf, or fewer leaves than half the size): only `auto.json` is
written, with the reason, the supply left and where the new half's candidates went (`new_half`).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from prove2me_agent.common import mem
from prove2me_agent.runtime.leanenv import environment
from prove2me_agent.runtime.post.registry import Registry, RegistryError

from . import api, auto, campaignreg, catalog, failed_pool, retry, tasklist
from . import catalog_store as CS
from . import taken as T
from .autorules import Rules, RulesError
from .autorules import load as load_rules
from .cache import FILE as CACHE_FILE
from .cache import Cache
from .config import Config
from .recheck import Checker, Live, Recorded, Unchecked
from .shapes import Defs, Readings
from .store import read_json, utcnow, write_json

EXIT_SHORT = 3
DEFS_FILE = "definitions.json.gz"  # the definitions, in the state folder and the cache folder
COMMANDS = ("auto", "fetch-tasks", "fetch-campaigns", "export-taken", "catalog-publish", "writeback")
Json = dict[str, Any]


def _say(m: str) -> None:
    print(m, file=sys.stderr, flush=True)


def _mem(phase: str, **extra: int | str | None) -> None:
    """`auto: mem phase=<phase> ...` on stderr (common/mem.py): the process's memory after a phase of the run."""
    mem.log(_say, "auto", phase, extra)


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="p2m-select", description="an automatic selection (see auto.py)")
    sub = ap.add_subparsers(dest="command", required=True)
    a = sub.add_parser("auto")
    a.add_argument("--rules", type=Path, required=True)
    src = a.add_mutually_exclusive_group(required=True)
    src.add_argument("--catalog", type=Path, help="the catalog folder")
    src.add_argument(
        "--catalog-from-store", action="store_true", help="the catalog's current snapshot in the store (P2M_S3_BUCKET)"
    )
    a.add_argument(
        "--catalog-pointer", type=Path, help="with --catalog: the store pointer it came by (auto.json records it)"
    )
    a.add_argument("--tasks", type=Path, required=True, help="the gateway's task list (p2m-select fetch-tasks)")
    a.add_argument("--out", type=Path, required=True, help="the root to write (new or empty)")
    a.add_argument("--registry", type=Path, help="the leaf register, leaves.jsonl (read; the root gets a copy)")
    a.add_argument("--selections", type=Path, help="the earlier selections: a folder of <name>/selection.json")
    a.add_argument(
        "--campaigns", type=Path, help="the gateway's campaigns (fetch-campaigns): register lines the register lacks"
    )
    a.add_argument("--state", type=Path, help="the old selection state, read only: its taken and definitions")
    a.add_argument("--taken-seed", type=Path, help="a frozen export of the old state's taken (export-taken)")
    a.add_argument("--cache", type=Path, help="the lookup cache and definitions folder (read and written)")
    a.add_argument("--trial", type=int, help="the trial's number (default: one above every trial in use)")
    a.add_argument("--approved", help="the approval line to write into the settings file (default: none)")
    a.add_argument("--dry-run", action="store_true", help="choose only: auto.json, no root, no prove2me request")
    a.add_argument("--recheck-from", type=Path, action="append", default=[], help="recorded recheck results")
    a.add_argument("--replay", action="store_true", help="with --recheck-from: write the root from recorded results")
    a.add_argument("--now", help=argparse.SUPPRESS)  # the run's clock (replays)
    f = sub.add_parser("fetch-tasks")
    f.add_argument("out", type=Path)
    f.add_argument("--gateway", default=tasklist.GATEWAY)
    c = sub.add_parser("fetch-campaigns")
    c.add_argument("out", type=Path)
    c.add_argument("--gateway", default=tasklist.GATEWAY)
    e = sub.add_parser("export-taken")
    e.add_argument("--state", type=Path, required=True)
    e.add_argument("out", type=Path)
    p = sub.add_parser("catalog-publish")
    p.add_argument("--catalog", type=Path, required=True, help="the catalog folder to publish")
    p.add_argument("--registry", type=Path, help="the leaf register to publish with it (leaves.jsonl)")
    p.add_argument(
        "--selections", type=Path, help="the earlier selections to publish with it (selection.json, mirror/)"
    )
    seed = p.add_mutually_exclusive_group()
    seed.add_argument("--taken-seed", type=Path, help="the taken seed to publish with it (export-taken)")
    seed.add_argument("--state", type=Path, help="the old selection state, read only: its taken, as the seed")
    p.add_argument("--source", help="free text for the pointer, such as the commit the catalog is at")
    p.add_argument("--dry-run", action="store_true", help="pack and print the pointer; write nothing")
    wb = sub.add_parser("writeback")
    wb.add_argument("--campaign", required=True, help="the trial the replenisher posted, tN")
    wb.add_argument(
        "--records", type=Path, required=True, help="the trial records folder (leaves.jsonl, plans/, trials/, raw/)"
    )
    wb.add_argument(
        "--bundle", type=Path, help="the trial's bundle (root.tar.gz); default: the store's, by the campaign's label"
    )
    wb.add_argument(
        "--approval",
        help="with --bundle: the campaign's approval label ('<policy sha256[:12]> <YYYY-MM-DD>') from the gateway",
    )
    wb.add_argument(
        "--policy",
        type=Path,
        help="the policy that approved the trial, when the campaign's approval label names another than the "
        "bundle's copy (an older campaign finished under a later policy)",
    )
    wb.add_argument("--dry-run", action="store_true", help="list what it would write; write nothing")
    return ap


def main(argv: Sequence[str]) -> int:
    a = _parser().parse_args(list(argv))
    cmd = str(a.command)
    if cmd == "fetch-tasks":
        now = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            tl = tasklist.fetch(now, a.gateway)
        except (OSError, ValueError) as err:
            raise SystemExit(f"fetch-tasks: {err}") from None
        write_json(a.out, tl, indent=None)
        print(f"fetch-tasks: {len(tl['tasks'])} tasks as of {tl['fetched']} to {a.out}")
        return 0
    if cmd == "fetch-campaigns":
        try:
            camps = campaignreg.fetch(tasklist._get_json, a.gateway, tasklist.PROJECT)  # pyright: ignore[reportPrivateUsage]
        except (OSError, ValueError) as err:
            raise SystemExit(f"fetch-campaigns: {err}") from None
        write_json(a.out, {"campaigns": camps}, indent=None)
        print(f"fetch-campaigns: {len(camps)} campaigns to {a.out}")
        return 0
    if cmd == "export-taken":
        try:
            n = T.export(a.state, a.out)
        except (OSError, ValueError) as err:
            raise SystemExit(f"export-taken: {err}") from None
        print(f"export-taken: {n} theorem ids to {a.out}")
        return 0
    if cmd == "catalog-publish":
        return cmd_publish(a)
    if cmd == "writeback":
        return cmd_writeback(a)
    return cmd_auto(a)  # dispatch: ok (argparse allows only the COMMANDS)


def _defs(a: argparse.Namespace) -> Defs:
    out: Defs = {}
    for d in (a.state, a.cache):
        if d is not None:
            out.update(read_json(d / DEFS_FILE, {}) or {})
    return out


def _trial(a: argparse.Namespace, tasks: list[Json], reg: Registry | None) -> int:
    if a.trial is not None:
        return int(a.trial)
    used = tasklist.trial_numbers(tasks)
    for x in reg.lines if reg is not None else []:
        m = auto.TRIAL_OF_SELECTION.search(str(x.get("selection") or ""))
        if m:
            used.add(int(m[1]))
    if not used:
        raise SystemExit("auto: no trial in the task list or the register: give --trial N")
    return max(used) + 1


def _checker(a: argparse.Namespace, rules: Rules, defs: Defs, by_name: Readings, cache: Cache) -> Checker:
    if a.recheck_from:
        try:
            return Recorded.load(a.recheck_from)
        except (OSError, ValueError) as e:
            raise SystemExit(f"auto: --recheck-from: {e}") from None
    if a.dry_run:
        return Unchecked(defs, by_name, rules.rule, rules.platform_broken, rules.max_closure)
    cfg = Config.from_env()
    if not cfg.api_key:
        raise SystemExit("auto: the live recheck needs P2M_API_KEY (or --recheck-from FILE, or --dry-run)")
    client = api.Prove2meClient(cfg.api_base, cfg.api_key, cap=rules.recheck["request_budget"])
    rev = str(environment()["mathlib_rev"])
    return Live(client, cache, defs, by_name, rev, rules.rule, rules.platform_broken, rules.max_closure)


def check_catalog(
    folder: Path, what: str = "auto", keep: catalog.RowKeep | None = None, readings: list[Json] | None = None
) -> catalog.Catalog:
    """The catalog in `folder` (slim with `keep`, its readings from `readings` when given: `Catalog.load`), when it is
    a finished refresh of the runners' environment; SystemExit otherwise."""
    cat = catalog.Catalog.load(folder, keep, readings)
    env_rev = str(environment()["mathlib_rev"])
    if cat.meta is None or not cat.meta["complete"]:
        raise SystemExit(f"{what}: the catalog in {folder} has no finished refresh")
    if cat.meta["rev"] != env_rev:
        raise SystemExit(f"{what}: the catalog lists environment {cat.meta['rev']}, the runners {env_rev}")
    return cat


def _register_ids(reg: Registry | None) -> frozenset[str]:
    """The theorem ids the register's leaves came from (a retry's row is looked up by them)."""
    if reg is None:
        return frozenset()
    return frozenset(str(x["theorem_id"]) for x in reg.lines if x.get("theorem_id"))


def load_inputs(a: argparse.Namespace, rules: Rules) -> tuple[auto.Inputs, list[str], dict[str, set[str]]]:
    """Everything a run reads, checked: the catalog (a finished refresh of the runners' environment), the task list,
    the register, the old state's taken. Returns the inputs, the old state's taken ids and the task list's leaves."""
    att_dir = a.catalog / "attempted"
    att = catalog.Catalog.load(att_dir) if att_dir.is_dir() else catalog.Catalog(att_dir)
    try:  # the readings read once: the catalog's readings and the entries agree (a reader may write meanwhile)
        lines = catalog.readings_lines(a.catalog)
        entries = auto.read_entries(a.catalog, lines)
        attempted = auto.read_entries(att_dir) if att_dir.is_dir() else {}
    except ValueError as e:
        raise SystemExit(f"auto: {e}") from None
    try:
        tl: object = read_json(a.tasks)
        tasks = failed_pool.tasks_of(tl)
    except (OSError, ValueError) as e:
        raise SystemExit(f"auto: the task list {a.tasks}: {e}") from None
    fetched = cast(Json, tl).get("fetched") if isinstance(tl, dict) else None
    try:
        text = a.registry.read_text(encoding="utf-8") if a.registry is not None else ""
        from_camps: list[str] = []
        if a.campaigns is not None:
            camps: object = read_json(a.campaigns)
            raw = cast(Json, camps).get("campaigns") if isinstance(camps, dict) else camps
            if not isinstance(raw, list):
                raise ValueError(f"{a.campaigns}: no list of campaigns")
            text, from_camps = campaignreg.merge(text, campaignreg.lines(cast(list[Json], raw)))
        reg: Registry | None = None
        if a.registry is not None or from_camps:
            tmp = Path(tempfile.mkdtemp(prefix="p2m-register-")) / "leaves.jsonl"
            tmp.write_text(text, encoding="utf-8")
            reg = Registry(tmp)
    except (OSError, ValueError, RegistryError) as e:
        raise SystemExit(f"auto: the register {a.registry or a.campaigns}: {e}") from None
    # Only the rows a selection can use: the catalog's texts are most of its memory (Catalog.load, RowKeep)
    keep = catalog.RowKeep(
        ids=frozenset(attempted) | frozenset(att.rows) | _register_ids(reg),
        names=frozenset(auto.readings_by_name(entries)),
    )
    cat = check_catalog(a.catalog, keep=keep, readings=lines)
    state_taken: list[str] = []
    try:
        if a.state is not None:
            state_taken += T.from_state(a.state)
        if a.taken_seed is not None:
            state_taken += T.from_seed(a.taken_seed)
    except (OSError, ValueError) as e:
        raise SystemExit(f"auto: {e}") from None
    task_leaves = tasklist.leaves(tasks)
    tk = T.derive(task_leaves, cat.tried, reg.lines if reg is not None else [], state_taken)
    trial = _trial(a, tasks, reg)
    if any(f"t{trial}" in ts for ts in task_leaves.values()):
        raise SystemExit(f"auto: trial t{trial} has tasks on the gateway already")
    inp = auto.Inputs(
        rules=rules,
        cat=cat,
        entries=entries,
        attempted=attempted,
        attempted_rows=att.rows,
        attempted_closed=att.closed(),
        tasks=tasks,
        tasks_fetched=None if fetched is None else str(fetched),
        registry=reg,
        registry_text=text,
        register_from_campaigns=from_camps,
        selections=a.selections,
        taken=tk,
        trial=trial,
        now=a.now or utcnow(),
        open_leaves=tasklist.running_leaves(tasks),
        task_selections=tasklist.selections(tasks),
    )
    return inp, sorted(set(state_taken)), task_leaves


def _now(a: argparse.Namespace) -> dt.datetime:
    t = CS.parse_time(a.now) if a.now else None
    return t or dt.datetime.now(dt.UTC)


def _open_store() -> CS.Writer:
    """The runtime's store (P2M_S3_BUCKET and P2M_S3_REGION, or P2M_S3_DIR): the harness's, imported here only."""
    import os

    from prove2me_agent.runtime import store as S

    return S.open_store(os.environ)


def _store_errors() -> tuple[type[BaseException], ...]:
    from prove2me_agent.runtime.config import ConfigError
    from prove2me_agent.runtime.store import StoreError

    return (OSError, ValueError, ConfigError, StoreError, CS.CatalogStoreError)


def packed_inputs(a: argparse.Namespace) -> CS.Packed | None:
    """`catalog-publish`: the other inputs given, checked as `auto` reads them (the register's bytes read once: the
    ones checked are the ones packed; each selection.json UTF-8 text holding an object), screened for personal data
    (`common.pii`, as the replenisher screens a root: the snapshot goes into the store), and packed; None when none
    is given."""
    from prove2me_agent.common import pii

    if a.registry is None and a.selections is None and a.taken_seed is None and a.state is None:
        return None
    registry: bytes | None = None
    try:
        if a.registry is not None:
            registry = raw = a.registry.read_bytes()
            with tempfile.TemporaryDirectory(prefix="p2m-register-") as t:
                (Path(t) / "leaves.jsonl").write_bytes(raw)
                Registry(Path(t) / "leaves.jsonl")
        taken = T.from_seed(a.taken_seed) if a.taken_seed else T.from_state(a.state) if a.state else None
        p = CS.packed_inputs(registry, a.selections, taken)
        for name, data in p.files:
            if name.endswith("/selection.json") and not isinstance(json.loads(data.decode("utf-8")), dict):
                raise ValueError(f"{name}: not an object")
    except (OSError, ValueError, RegistryError, CS.CatalogStoreError) as e:
        raise SystemExit(f"catalog-publish: the inputs: {e}") from None
    found = [
        f"{name}: {' '.join(str(v) for v in h.values())}"
        for name, data in p.files
        for h in pii.hits(data.decode("utf-8", errors="replace"))
    ]
    if found:
        more = f" (and {len(found) - 3} more)" if len(found) > 3 else ""
        raise SystemExit(
            f"catalog-publish: the inputs hold what looks like personal data: {'; '.join(found[:3])}{more}"
        )
    return p


def cmd_publish(a: argparse.Namespace) -> int:
    """`catalog-publish`: check, pack, then (unless --dry-run) the tarballs, their manifests and the pointer, last."""
    folder: Path = a.catalog
    if not folder.is_dir():
        raise SystemExit(f"catalog-publish: {folder} is not a folder")
    try:
        cat = check_catalog(folder, "catalog-publish")
        auto.read_entries(folder)
        att = folder / "attempted"
        if att.is_dir():
            catalog.Catalog.load(att)
            auto.read_entries(att)
        source = CS.clean_source(a.source)
        p = CS.packed(folder)
    except (OSError, ValueError, CS.CatalogStoreError) as e:
        raise SystemExit(f"catalog-publish: {folder}: {e}") from None
    inputs = packed_inputs(a)
    at = dt.datetime.now(dt.UTC).strftime(CS.TIME)
    meta = cast(Json, dict(cat.meta)) if cat.meta else None
    if a.dry_run:
        ptr = CS.pointer(p, at, source, inputs)
        _say(f"catalog-publish: dry run: {len(p.files)} files, {len(p.data)} bytes; nothing written")
        if inputs is not None:
            parts = ", ".join(ptr["inputs"]["parts"])
            _say(f"catalog-publish: dry run: inputs ({parts}): {len(inputs.files)} files, {len(inputs.data)} bytes")
    else:
        try:
            ptr = CS.publish(_open_store(), p, meta, at, source, _say, inputs)
        except _store_errors() as e:
            raise SystemExit(f"catalog-publish: {type(e).__name__}: {e}") from None
    print(json.dumps(ptr, indent=1, sort_keys=True))
    return 0


def cmd_writeback(a: argparse.Namespace) -> int:
    """`writeback`: the bundle (the file given, or the store's by the campaign's label), then the records."""
    from prove2me_agent.replenish import gw
    from prove2me_agent.replenish import writeback as WB

    cid = str(a.campaign)
    try:
        if a.bundle is not None:
            src = WB.from_file(a.bundle, a.approval)
        elif a.approval is not None:
            raise SystemExit("writeback: --approval goes with --bundle (the gateway's campaign has its own label)")
        else:
            src = WB.from_gateway(gw.Client.from_env(), _open_store, cid)
        pol = a.policy.read_bytes() if a.policy is not None else None
        plan = WB.writeback(src, a.records, cid, dry_run=a.dry_run, policy=pol)
    except (OSError, ValueError) as e:  # a WritebackError is a ValueError; a local bundle needs no harness
        raise SystemExit(f"writeback: {e}") from None
    except _store_errors() as e:  # only the store's path loads them
        raise SystemExit(f"writeback: {type(e).__name__}: {e}") from None
    _say(f"writeback: {cid} from {src.where}")
    print("\n".join(WB.summary(plan, dry_run=a.dry_run)))
    if not plan.empty and not a.dry_run:
        _say("writeback: next: p2m-select catalog-mark tried, then p2m-select catalog-publish (docs/replenisher.md)")
    return 0


def cmd_auto(a: argparse.Namespace) -> int:
    if a.catalog_pointer is not None and a.catalog is None:
        raise SystemExit("auto: --catalog-pointer records the pointer a --catalog folder was fetched by")
    if not a.catalog_from_store:
        rec = None
        if a.catalog_pointer is not None:
            try:
                rec = CS.read_pointer_file(a.catalog_pointer, _now(a))
            except CS.CatalogStoreError as e:
                raise SystemExit(f"auto: --catalog-pointer: {e}") from None
        return _auto(a, rec)
    with tempfile.TemporaryDirectory(prefix="p2m-catalog-") as t:
        try:
            got = CS.fetch(_open_store(), Path(t) / "catalog", _now(a), Path(t) / "inputs")
        except _store_errors() as e:
            raise SystemExit(f"auto: the catalog from the store: {type(e).__name__}: {e}") from None
        _mem("catalog-fetch")
        when = got.pointer["published_at"]
        _say(f"auto: catalog sha256-{got.label} from the store, published {when} ({got.age_h:g} h ago)")
        a.catalog = got.folder
        rec = got.record()
        use = got.take(
            registry=a.registry, selections=a.selections, taken=a.taken_seed is not None or a.state is not None
        )
        a.registry = use.get("registry", a.registry)
        a.selections = use.get("selections", a.selections)
        a.taken_seed = use.get("taken_seed", a.taken_seed)
        if "inputs" in rec:
            rec["inputs"]["used"] = sorted(use)
            _say(f"auto: from the snapshot: {', '.join(sorted(use)) or 'nothing (every input was given)'}")
        return _auto(a, rec)


def _auto(a: argparse.Namespace, from_store: Json | None) -> int:
    try:
        rules = load_rules(a.rules)
    except RulesError as e:
        raise SystemExit(f"auto: {e}") from None
    if a.replay and not a.recheck_from:
        raise SystemExit("auto: --replay writes a root from recorded results: give --recheck-from")
    if a.replay and a.dry_run:
        raise SystemExit("auto: --replay writes a root; --dry-run writes none: give one of them")
    if a.out.exists() and any(a.out.iterdir()):
        raise SystemExit(f"auto: {a.out} is not empty: a root is written once")
    if a.cache is not None and a.state is not None and a.cache.resolve() == a.state.resolve():
        raise SystemExit("auto: --cache is the state folder; the state is only read: give another cache folder")
    writes = not a.dry_run and (a.replay or not a.recheck_from)
    if writes and a.selections is None:
        raise SystemExit("auto: give --selections (the earlier selections the retries and the calibration leaf use)")
    if writes and a.registry is None:
        raise SystemExit(
            "auto: give --registry (leaves.jsonl): the plans name the retries and the calibration leaf by it"
        )
    inp, _state_taken, task_leaves = load_inputs(a, rules)
    _mem("inputs")
    defs = _defs(a)
    cache = Cache.load(a.cache, rules.rule) if a.cache is not None else Cache(rules.rule)
    _mem(
        "caches",
        lookup_cache_bytes=mem.size(a.cache / CACHE_FILE) if a.cache is not None else None,
        definitions_bytes=mem.size(a.cache / DEFS_FILE) if a.cache is not None else None,
    )
    checker = _checker(a, rules, defs, auto.readings_by_name(inp.entries), cache)
    trials = auto.counted_trials(task_leaves, rules.retry["first_trial"])
    runs = failed_pool.leaf_runs(inp.tasks, trials) if trials else []
    pool = auto.new_pool(inp)
    order, out = auto.retry_order(inp, runs)
    prog = retry.progress(inp.tasks, [o["leaf"] for o in order])
    ch = auto.Choice()
    auto.choose_new(inp, pool, checker, ch)
    _mem("new-half")
    auto.choose_retries(inp, order, prog, checker, ch)
    _mem("retries")
    mode = "recorded" if a.recheck_from else "dry run (not rechecked)" if a.dry_run else "live"
    rep = auto.report(inp, pool, ch, order, out, checker.requests, mode)
    if from_store is not None:
        rep["catalog_store"] = from_store
    rep["plans"] = auto.plans(inp, ch)
    a.out.mkdir(parents=True, exist_ok=True)
    sh = auto.short(rules, ch)
    if sh is not None and not sh["posts"]:
        rep["decision"] = "short"
        rep["reason"] = sh["text"]
        write_json(a.out / "auto.json", rep)
        _say(f"auto: short: {rep['reason']}; nothing to post ({a.out / 'auto.json'})")
        return EXIT_SHORT
    if sh is not None:
        rep["reason"] = sh["text"]
        _say(f"auto: short, written all the same: {sh['text']}")
    if not writes:
        what = "dry run" if a.dry_run else "recorded rechecks, no root: give --replay to write one"
        rep["decision"] = f"chosen ({what})"
        write_json(a.out / "auto.json", rep)
        print(f"auto: trial t{inp.trial} chosen ({what}): {a.out / 'auto.json'}")
        return 0
    from prove2me_agent.runtime.post import trialwrite as TW  # the harness: only writing the root needs it

    registry_text = inp.registry_text

    def seal(tmp: Path, files: list[str]) -> None:
        """Before the root is renamed into place: the caches, then its record (`auto.json`), inside it."""
        if a.cache is not None and not a.recheck_from:
            # pruned at the earlier of the run's clock and the wall clock (the lookups stamp and age by the wall
            # clock; a replay's --now may be either side of it): an entry dropped here is expired by both
            cache.save(prune_at=min(inp.now[:19], utcnow()))
            write_json(a.cache / DEFS_FILE, {k: v for k, v in defs.items() if v}, indent=None)
        write_json(tmp / "auto.json", {**rep, "decision": "written", "files": files})

    try:
        files = auto.write_root(inp, ch, a.out, a.approved, defs, registry_text, seal=seal)
    except (TW.TrialWriteError, RegistryError, OSError, auto.Short, auto.SelectionLinkError) as e:
        rep["decision"] = "error"
        rep["reason"] = str(e)
        write_json(a.out / "auto.json", rep)
        raise SystemExit(f"auto: the root could not be written: {e}") from None
    _mem("root-written")
    note = f" (short: {sh['text']})" if sh is not None else ""
    print(
        f"auto: trial t{inp.trial}: {len(ch.new)} new + {len(ch.retries)} retries{note}; {len(files)} files in {a.out}"
    )
    return 0
