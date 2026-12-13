# SPDX-License-Identifier: Apache-2.0
"""The step pre-check: one short model call on an accepted outline, judging each open step fine, doubtful or false as
written (`step_precheck`). Its answer only orders the outline's first tasks (the flagged steps first, the riskiest
alone while the slots are full: `state.riskiest`); no step is dropped on it.

The prompt is the scaffold's text `precheck` (`data/prompts/precheck.md`), filled with the theorem, its informal
statement, the outline and the steps. The call goes to the task's model endpoint, without tools, with the scaffold's
token, thinking and time limits; a failed call orders nothing.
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


def prompt(sc: Scaffold, lf: Mapping[str, Any], m: Mapping[str, Any], rows: list[Json]) -> str:
    nl = str(lf.get("natural_language_statement") or "").strip()
    outline = str(m.get("outline") or "")
    if len(outline) > OUTLINE_MAX:
        outline = outline[:OUTLINE_MAX].rsplit("\n", 1)[0] + "\n-- [... cut]"
    body = "\n\n".join(
        f"STEP {int(r['index']) + 1}:\n```lean\nexample {str(r['sig'])[:SIG_MAX]} := sorry\n```" for r in rows
    )
    return sc.texts.render(
        "precheck",
        theorem=str(lf.get("theorem_name") or "?"),
        nl=("Informal statement: " + nl[:PRECHECK_NL_MAX]) if nl else "",
        outline=outline.strip(),
        steps=body,
    )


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


def precheck(sc: Scaffold, lf: Mapping[str, Any], m: Mapping[str, Any], ask: Ask) -> tuple[Json, Json] | None:
    """(the pre-check's record, the model's answer) of an accepted outline, or None when it has fewer than two open
    steps (nothing to order). The record: {"steps": {index: {"verdict", "why"}}, "judged", "asked", "model_s",
    "usage", "prompt_sha256", "error"?, "order": the flagged steps, false first}. Never raises on the answer."""
    rows = steps(m, sc.step_precheck.max_steps)
    if len(rows) < 2:
        return None
    p = prompt(sc, lf, m, rows)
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
