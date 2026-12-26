# SPDX-License-Identifier: Apache-2.0
"""p2m-select's offline tools around a selection, each with its own options:

    p2m-select catalog-summary [--catalog DIR]
    p2m-select catalog-seed [--catalog DIR] [--state DIR]
    p2m-select catalog-mark tried [--catalog DIR] [--registry leaves.jsonl]
    p2m-select catalog-mark live-check --recheck FILE --by LABEL [--catalog DIR]
    p2m-select catalog-mark not-read [--catalog DIR]
    p2m-select catalog-mark computational --name-regex RE --label TEXT [--catalog DIR]
    p2m-select catalog-mark fix-shortened [--catalog DIR]
    p2m-select progress --tasks TASKS.json.gz --leaves LEAVES.json --out PROGRESS.json

`catalog_read.py` and `progress.py` say what each does. The catalog folder is --catalog or P2M_CATALOG_DIR, the state
--state or P2M_STATE_DIR; `catalog-mark tried` reads the leaf register beside the catalog (`<catalog>/../leaves.jsonl`)
unless --registry names one. Nothing here asks prove2me or the gateway anything.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ..config import Config
from . import catalog_read, progress

COMMANDS = ("catalog-summary", "catalog-seed", "catalog-mark", "progress")


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="p2m-select", description="offline tools around a selection")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("catalog-summary").add_argument("--catalog", type=Path)
    seed = sub.add_parser("catalog-seed")
    seed.add_argument("--catalog", type=Path)
    seed.add_argument("--state", type=Path)
    mark = sub.add_parser("catalog-mark").add_subparsers(dest="mark", required=True)
    tried = mark.add_parser("tried")
    tried.add_argument("--registry", type=Path, help="the leaf register (default: <catalog>/../leaves.jsonl)")
    live = mark.add_parser("live-check")
    live.add_argument("--recheck", type=Path, required=True, help="a selection's live recheck file")
    live.add_argument("--by", required=True, help="who made the check, e.g. the trial's selection")
    comp = mark.add_parser("computational")
    comp.add_argument("--name-regex", required=True, help="theorem names to mark (matched at the start)")
    comp.add_argument("--label", required=True, help="what they are, for the not-read reason")
    for p in (tried, live, comp, mark.add_parser("not-read"), mark.add_parser("fix-shortened")):
        p.add_argument("--catalog", type=Path)
    prog = sub.add_parser("progress")
    prog.add_argument("--tasks", type=Path, required=True, help="a saved task list (p2m-select fetch-tasks)")
    prog.add_argument("--leaves", type=Path, required=True, help="a JSON list of leaf ids")
    prog.add_argument("--out", type=Path, required=True)
    return ap


def _catalog(a: argparse.Namespace, cfg: Config) -> Path:
    d: Path | None = a.catalog or cfg.catalog_dir
    if d is None:
        raise SystemExit(f"{a.command}: give --catalog DIR or set P2M_CATALOG_DIR")
    if not (d / "meta.json").exists():
        raise SystemExit(f"{a.command}: {d} is no catalog (no meta.json): run p2m-select catalog first")
    return d


def run(a: argparse.Namespace, cfg: Config) -> str:
    """The command's output (one block of text to print)."""
    if a.command == "progress":
        try:
            return "\n".join(progress.progress_file(a.tasks, a.leaves, a.out))
        except ValueError as e:
            raise SystemExit(f"progress: {e}") from None
    cat = _catalog(a, cfg)
    if a.command == "catalog-summary":
        return catalog_read.summary(cat)
    if a.command == "catalog-seed":
        state: Path | None = a.state or cfg.state_dir
        if state is None:
            raise SystemExit("catalog-seed: give --state DIR or set P2M_STATE_DIR")
        return catalog_read.seed(cat, state)
    if a.command != "catalog-mark":
        raise AssertionError(a.command)
    match a.mark:
        case "tried":
            try:
                return catalog_read.mark_tried(cat, a.registry or cat.parent / "leaves.jsonl")
            except FileNotFoundError as e:
                raise SystemExit(f"catalog-mark tried: {e}") from None
        case "live-check":
            return catalog_read.mark_live_check(cat, a.recheck, a.by)
        case "not-read":
            return catalog_read.mark_not_read(cat)
        case "computational":
            return catalog_read.mark_computational(cat, a.name_regex, a.label)
        case "fix-shortened":
            return catalog_read.fix_shortened(cat)
        case _:
            raise AssertionError(a.mark)


def main(argv: list[str]) -> int:
    a = _parser().parse_args(argv)
    print(run(a, Config.from_env()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
