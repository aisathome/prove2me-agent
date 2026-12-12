# SPDX-License-Identifier: Apache-2.0
"""p2m-runtime: run prove2me tasks from the queue (the commands that run tasks are not in this package yet).

p2m-runtime scaffold show                 the scaffold declaration, as loaded and checked
p2m-runtime spec check FILE...            check task specs against the contract (exit 1 on any error)
p2m-runtime render prompt LEAF.json       a task's first prompt (--steps, --minutes: its round-1 caps)
p2m-runtime render fix FIX.json           a fix-round message
p2m-runtime render nudge KIND [--slug S]  a nudge or the resume text, with sample values
p2m-runtime env                           which configuration variables are set (never their values)

worker, run-task, cleanup-task, checkpoint-task, release: to come; they exit 2.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Literal, assert_never, get_args

from prove2me_agent.runtime import config, prompts, scaffold, spec

Nudge = Literal[
    "first-edit",
    "resume",
    "resume-gateway",
    "loop",
    "progress-nudge",
    "outline-first-edit",
    "plan-nudge",
    "drop-switch",
    "reread-nudge",
    "write-again",
    "churn-nudge",
    "go-on",
]
NUDGES: tuple[Nudge, ...] = get_args(Nudge)
TO_COME = ("worker", "run-task", "cleanup-task", "checkpoint-task", "release")
SAMPLE_SIGNATURE = "read Definitions/Def_Example.lean"


def nudge(sc: scaffold.Scaffold, kind: Nudge, slug: str) -> prompts.Message:
    """A nudge with sample values (the count and step numbers a session would fill in)."""
    match kind:
        case "first-edit":
            return prompts.first_edit(sc, slug)
        case "resume":
            return prompts.resume(sc, "machine_stop")
        case "resume-gateway":
            return prompts.resume(sc, "gateway_error")
        case "loop":
            return prompts.loop(sc, SAMPLE_SIGNATURE, 3)
        case "progress-nudge":
            return prompts.progress_nudge(sc, slug, sc.session.progress_steps, 2)
        case "outline-first-edit":
            return prompts.outline_first_edit(sc, slug)
        case "plan-nudge":
            return prompts.plan_nudge(sc, slug)
        case "drop-switch":
            return prompts.drop_switch(sc, slug)
        case "reread-nudge":
            return prompts.reread(sc, SAMPLE_SIGNATURE, sc.reread_repeats)
        case "write-again":
            return prompts.write_again(sc, slug, sc.write_nudge.every * 4)
        case "churn-nudge":
            return prompts.churn(sc, slug, sc.write_nudge.churn.turns)
        case "go-on":
            return prompts.go_on(sc, slug)
        case _:
            assert_never(kind)


def _read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def cmd_scaffold(a: argparse.Namespace) -> int:
    scaffold.load(a.name)  # loads and checks it
    print(json.dumps(scaffold.declaration(a.name), indent=2, ensure_ascii=False))
    return 0


def cmd_spec(a: argparse.Namespace) -> int:
    bad = 0
    for f in a.files:
        try:
            s = spec.check(_read_json(f))
        except (spec.SpecError, json.JSONDecodeError) as e:
            bad += 1
            print(f"{f}: {e}", file=sys.stderr)
            continue
        print(f"{f}: ok ({s.role}, {s.trial}, {s.leaf_id})")
    return 1 if bad else 0


def cmd_render(a: argparse.Namespace) -> int:
    sc = scaffold.load("v22")
    match a.what:
        case "prompt":
            m = prompts.first_prompt(sc, prompts.leaf_from_json(_read_json(Path(a.arg))), a.steps, a.minutes)
        case "fix":
            m = prompts.fix_message(sc, prompts.fix_from_json(_read_json(Path(a.arg))))
        case "nudge":
            if a.arg not in NUDGES:
                raise SystemExit(f"render nudge: one of {', '.join(NUDGES)}; not {a.arg!r}")
            m = nudge(sc, a.arg, a.slug)
        case other:
            raise SystemExit(f"render: prompt, fix or nudge; not {other!r}")
    print(f"# {m.kind} ({m.template})", file=sys.stderr)
    print(m.text)
    return 0


def cmd_env(_a: argparse.Namespace) -> int:
    for part, vars_ in config.status(os.environ).items():
        for var, ok in vars_.items():
            default = " (default)" if ok and var in config.DEFAULTS and not os.environ.get(var) else ""
            print(f"{part:8} {var:22} {'set' if ok else 'NOT SET'}{default}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="p2m-runtime",
        description=(__doc__ or "").split("\n\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("scaffold", help="the scaffold declaration")
    p.add_argument("action", choices=("show",))
    p.add_argument("name", nargs="?", choices=scaffold.SCAFFOLDS, default="v22")
    p.set_defaults(fn=cmd_scaffold)
    p = sub.add_parser("spec", help="check task specs")
    p.add_argument("action", choices=("check",))
    p.add_argument("files", nargs="+", type=Path)
    p.set_defaults(fn=cmd_spec)
    p = sub.add_parser("render", help="render a message")
    p.add_argument("what", choices=("prompt", "fix", "nudge"))
    p.add_argument("arg", help="the input file (prompt, fix) or the nudge kind")
    p.add_argument("--steps", type=int, default=110, help="prompt: round 1's steps")
    p.add_argument("--minutes", type=int, default=110, help="prompt: round 1's minutes")
    p.add_argument("--slug", default="Example_lemma", help="nudge: the leaf's file slug")
    p.set_defaults(fn=cmd_render)
    p = sub.add_parser("env", help="which configuration variables are set")
    p.set_defaults(fn=cmd_env)
    for name in TO_COME:
        p = sub.add_parser(name, help="not in this package yet")
        p.set_defaults(fn=None)
    a, extra = ap.parse_known_args(argv)
    if a.fn is not None and extra:
        ap.error(f"unrecognized arguments: {' '.join(extra)}")
    if a.fn is None:
        print(
            f"p2m-runtime {a.command}: not in this package yet (the research runtime still runs tasks)", file=sys.stderr
        )
        return 2
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
