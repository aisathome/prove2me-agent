# SPDX-License-Identifier: Apache-2.0
"""The step pre-check: one short model call on an accepted outline, judging each open step fine, doubtful or false as
written (`step_precheck`). Its answer orders the outline's first tasks (the flagged steps first, the riskiest alone
while the slots are full: `state.riskiest`); from v23 a flagged step may also send the outline back for one patch round
(`decide.precheck_patch`, by the leaf's rubric class from v27).

The prompt is the scaffold's text `precheck` (`data/prompts/precheck.md`; v27's `precheck.v27.md`), filled with the
theorem, its informal statement, the outline and the steps; from v27 (`precheck_defs`) also the leaf's definitions
(the text `precheck-defs`: the statement preamble's own definitions, then its definition modules, at most the declared
characters). The call goes to the task's model endpoint, without tools, with the scaffold's token, thinking and time
limits; a failed call orders nothing.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import IO, Any

from prove2me_agent.runtime import lean_text
from prove2me_agent.runtime.holes import state as ST
from prove2me_agent.runtime.scaffold import Scaffold, StepPrecheck

Json = dict[str, Any]
# the model's answer to one prompt: {"text", "usage", "seconds"}, or {"error", "seconds"}
Ask = Callable[[str], Json]
Opener = Callable[..., IO[bytes]]

OUTLINE_MAX = 12000  # characters of the outline in the prompt
PRECHECK_NL_MAX = 1500  # characters of the informal statement
SIG_MAX = 1200  # characters of each step's statement
WHY_MAX = 400  # characters of each verdict's reason kept
CUT = "-- [... cut]"  # the line that ends a text cut to its limit
TEMPERATURE = 0.6  # the pre-check's sampling (a judgement, not a proof search)
TOP_P = 0.95
# one answer line per step; every `\s` a space or tab, so a verdict without a reason never takes the next line
STEP_LINE = re.compile(
    r"^[ \t]*(?:[*#>-][ \t]*)*(?:\*\*)?STEP[ \t]+(\d+)(?:\*\*)?[ \t]*:[ \t]*(?:\*\*)?(FINE|DOUBTFUL|FALSE)(?:\*\*)?"
    r"[ \t]*(?:[-–—:][ \t]*)?(.*)$",
    re.I | re.M,
)


def steps(m: Mapping[str, Any], max_steps: int) -> list[Json]:
    """The steps the pre-check judges: the outline's open lemma steps (not closed by the pre-pass or the ledger, not
    shown false), in outline order, at most `max_steps`."""
    rows = [r for r in ST.rows_of(m) if r.get("kind") == "lemma" and r.get("status") == "open" and r.get("sig")]
    return rows[:max_steps]


def defs_part(sc: Scaffold, lf: Mapping[str, Any], defs: Mapping[str, str]) -> str:
    """v27 (`precheck_defs`): the prompt's part with the leaf's definitions, or "" when the leaf has none to show: the
    statement preamble when it declares anything itself (whatever it imports), then each definition module (`defs`,
    name -> Lean text, as the task's workspace has them), at most `chars` characters in all, the cut line included,
    cut at a line."""
    cfg = sc.precheck_defs
    if cfg is None:
        return ""
    pre = str(lf.get("preamble") or "").strip()
    blocks = [f"-- the statement's preamble\n{pre}"] if pre and lean_text.declares(pre) else []
    blocks += [f"-- Definitions/Def_{name}.lean\n{text.strip()}" for name, text in defs.items() if text.strip()]
    if not blocks:
        return ""
    body = "\n\n".join(blocks)
    if len(body) > cfg.chars:
        body = body[: max(0, cfg.chars - len(CUT) - 1)].rsplit("\n", 1)[0] + "\n" + CUT
    return sc.texts.render("precheck-defs", defs=body)


def prompt(
    sc: Scaffold, lf: Mapping[str, Any], m: Mapping[str, Any], rows: list[Json], defs: Mapping[str, str] | None = None
) -> str:
    nl = str(lf.get("natural_language_statement") or "").strip()
    outline = str(m.get("outline") or "")
    if len(outline) > OUTLINE_MAX:
        outline = outline[:OUTLINE_MAX].rsplit("\n", 1)[0] + "\n" + CUT
    body = "\n\n".join(
        f"STEP {int(r['index']) + 1}:\n```lean\nexample {str(r['sig'])[:SIG_MAX]} := sorry\n```" for r in rows
    )
    values: dict[str, str | int] = {
        "theorem": str(lf.get("theorem_name") or "?"),
        "nl": ("Informal statement: " + nl[:PRECHECK_NL_MAX]) if nl else "",
        "outline": outline.strip(),
        "steps": body,
    }
    if sc.precheck_defs is not None:  # v27: the text has the definitions' place
        values["defs"] = defs_part(sc, lf, defs or {})
    return sc.texts.render("precheck", **values)


def parse(text: str | None, indexes: list[int]) -> Json:
    """{hole index: {"verdict", "why"}} from the answer's STEP lines (step n is index n-1); the last line for a step
    wins; a step the answer leaves out gets no entry (it keeps its place)."""
    out: Json = {}
    want = set(indexes)
    for mt in STEP_LINE.finditer(text or ""):
        i = int(mt.group(1)) - 1
        if i in want:
            out[str(i)] = {"verdict": mt.group(2).lower(), "why": mt.group(3).strip()[:WHY_MAX]}
    return out


def precheck(
    sc: Scaffold, lf: Mapping[str, Any], m: Mapping[str, Any], ask: Ask, defs: Mapping[str, str] | None = None
) -> tuple[Json, Json] | None:
    """(the pre-check's record, the model's answer) of an accepted outline, or None when it has fewer than two open
    steps (nothing to order). `defs`: the leaf's definition modules (v27's prompt shows them). The record: {"steps":
    {index: {"verdict", "why"}}, "judged", "asked", "model_s", "usage", "prompt_sha256", "error"?, "order": the
    flagged steps, false first}. Never raises on the answer."""
    rows = steps(m, sc.step_precheck.max_steps)
    if len(rows) < 2:
        return None
    p = prompt(sc, lf, m, rows, defs)
    a = ask(p) or {}
    found = parse(a.get("text"), [int(r["index"]) for r in rows])
    rec: Json = {
        "steps": {k: found[k] for k in sorted(found, key=int)},
        "judged": len(found),
        "asked": len(rows),
        "model_s": float(a.get("seconds") or 0),
        "usage": a.get("usage") or {},
        "prompt_sha256": hashlib.sha256(p.encode()).hexdigest()[:16],
    }
    if a.get("error"):
        rec["error"] = a["error"]
    rec["order"] = ST.flagged({"precheck": rec, "holes": rows})
    return rec, a


def ask_gateway(
    base_url: str,
    key_file: Path | None,
    model: str,
    cfg: StepPrecheck,
    headers: Mapping[str, str],
    opener: Opener = urllib.request.urlopen,
    clock: Callable[[], float] = time.monotonic,
) -> Ask:
    """The model call through the task's endpoint: one chat request, no tools. The key goes in a header that is never
    sent on a redirect, and is never printed."""

    def ask(text: str) -> Json:
        body = {
            "model": model,
            "messages": [{"role": "user", "content": text}],
            "max_tokens": cfg.max_tokens,
            "temperature": TEMPERATURE,
            "top_p": TOP_P,
            "thinking_budget_tokens": cfg.thinking,
        }
        req = urllib.request.Request(
            base_url.rstrip("/") + "/chat/completions",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", **headers},
            method="POST",
        )
        if key_file is not None:
            req.add_unredirected_header("Authorization", "Bearer " + key_file.read_text().strip())
        t0 = clock()
        try:
            with opener(req, timeout=float(cfg.timeout_s)) as r:
                d = ST.obj(json.loads(r.read()))
        except (urllib.error.URLError, OSError, ValueError) as e:
            return {"error": type(e).__name__, "seconds": round(clock() - t0, 1)}
        choices = ST.items(d.get("choices")) or [{}]
        msg = ST.obj(ST.obj(choices[0]).get("message"))
        return {"text": str(msg.get("content") or ""), "usage": d.get("usage") or {}, "seconds": round(clock() - t0, 1)}

    return ask
