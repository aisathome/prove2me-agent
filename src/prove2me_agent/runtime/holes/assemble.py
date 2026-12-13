# SPDX-License-Identifier: Apache-2.0
"""The assembly: an outline's base text (its dry assembly, or the in-place task's file) with every block's proof,
and our full check of it. The outline gate uses it for an outline whose every step the pre-pass closed (that outline
and those proofs are a whole proof); the assembly task (`assemble_leaf`) checks it once per attempt and records the
result in the ledger, and the assembly repair starts from it (`repair_seed`).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from prove2me_agent.runtime import index as PI
from prove2me_agent.runtime import records as R
from prove2me_agent.runtime.holes import text as H
from prove2me_agent.runtime.holes.ledger import Ledger

Json = dict[str, Any]


class Checks(Protocol):
    def __call__(self, lf: Json, text: str, out: Path, timeout: int | None = None, cpu_s: int | None = None) -> Json:
        """Our full check of `text` as the leaf's solution, written to `out`."""
        ...


def rest_key(m: Json) -> str:
    """The ledger key of an outline's in-place steps (its base text in its environment)."""
    return hashlib.sha256(("rest-v1\0" + str(m["env"]) + "\0" + H.normalise(str(m["base"]))).encode()).hexdigest()


def blocks_intact(base: str, text: str, blocks: tuple[str, ...] | list[str]) -> bool:
    """The in-place task left every lemma block as it was (their proofs come from the hole tasks)."""
    for b in blocks:
        a, c = H.block_spans(base, b), H.block_spans(text, b)
        if not a or not c or H.normalise(base[a[0] : a[1]]) != H.normalise(text[c[0] : c[1]]):
            return False
    return True


def holes_outside_blocks(text: str, blocks: tuple[str, ...] | list[str]) -> int:
    spans = [sp for b in blocks if (sp := H.block_spans(text, b))]
    return sum(1 for o in H.sorry_offsets(text) if not any(a <= o < c for a, c in spans))


def without_context_imports(text: str, hl: Json) -> str:
    """A hole's proof file without the imports of the hole leaf's own context modules (`extra_defs`): the outline has
    those definitions itself, and the modules exist only in the hole's workspace."""
    mods = {f"Definitions.Def_{k}" for k in (R.obj(hl, "extra_defs"))}
    if not mods:
        return text
    code = H.blank(text)
    return "".join(
        raw
        for raw, c in zip(text.splitlines(True), code.splitlines(True), strict=False)
        if not ((im := H.IMPORT.match(c.rstrip("\n"))) and im.group(1) in mods)
    )


def pinned_modules(x: Json | None) -> set[str]:
    """The pinned platform imports of a leaf or a manifest (`platform_imports`: the statement's own proved imports)."""
    return {str(p["module"]) for p in R.arr(x, "platform_imports")}


def drop_unlisted_imports(
    text: str, fp: Json | None, pinned: set[str] | frozenset[str] = frozenset()
) -> tuple[str, list[str]]:
    """(the text without its `import Theorems.*` lines that no Formalpedia list of the outline or its holes allows,
    those modules): our check refuses such a file before Lean runs, so dropping them can only help. A pinned import
    (the statement's own) always stays."""
    allowed = PI.modules(fp) | set(pinned)
    code = H.blank(text)
    keep: list[str] = []
    dropped: list[str] = []
    for raw, c in zip(text.splitlines(True), code.splitlines(True), strict=False):
        im = H.IMPORT.match(c.rstrip("\n"))
        if im and im.group(1).startswith("Theorems.") and im.group(1) not in allowed:
            dropped.append(im.group(1))
            continue
        keep.append(raw)
    return "".join(keep), dropped


def assembly_fp(m: Json, text: str | None = None) -> Json | None:
    """The Formalpedia imports an assembly may have: the outline's and its holes', restricted to what `text`
    imports; None without any."""
    fps: list[Json | None] = [m.get("fp")] + [
        (R.obj(r, "leaf")).get("fp") for r in m["holes"] if r.get("kind") == "lemma"
    ]
    if not any(f and f.get("imports") for f in fps):
        return None
    return PI.union_fp(fps, text)


def assembly_text(m: Json, led: Ledger, base: str | None = None) -> str:
    """The base (the in-place task's file if there was one, else the dry assembly) with every block's proof. Raises
    ValueError when a step has no proof."""
    if base is None:
        base = str(m["base"])
        if m.get("inplace"):
            p = led.proof(rest_key(m))
            if not p:
                raise ValueError("the in-place holes are not proved")
            base = str(p["text"])
    proofs: dict[str, H.BlockProof] = {}
    for r in m["holes"]:
        if r.get("kind") != "lemma":
            continue
        p = led.proof(r["key"])
        if not p:
            raise ValueError(f"hole {r['index'] + 1} is not proved")
        proofs[r["block"]] = {
            "text": without_context_imports(str(p["text"]), r["leaf"]),
            "drop": list(r["leaf"]["hole"]["drop"]),
        }
    text = H.assemble(base, proofs)
    fp = assembly_fp(m)
    keep = pinned_modules(m)  # the statement's own pinned imports: never pruned, never dropped
    if fp:  # unused Formalpedia imports would be citations on prove2me
        text = PI.prune_imports(text, {**fp, "imports": [i for i in R.arr(fp, "imports") if i["module"] not in keep]})
    return drop_unlisted_imports(text, fp, keep)[0]


def assembly_check(lf: Json, m: Json, led: Ledger, check: Checks, out: Path) -> tuple[str, Json | None, Json]:
    """(the assembled text, its Formalpedia imports, our full check of it), the text kept as out/assembled.lean.
    Raises ValueError when a step has no proof."""
    text = assembly_text(m, led)
    out.mkdir(parents=True, exist_ok=True)
    (out / "assembled.lean").write_text(text)
    fp = assembly_fp(m, text)
    return text, fp, check({**lf, "fp": fp} if fp else lf, text, out)


ERRORS_MAX = 6000  # Lean's error lines kept with a failed assembly or in-place try, in characters


def lean_error_text(log_text: str, cap: int = ERRORS_MAX) -> str:
    """Lean's messages from the first error on (our wrapper's lines, traces and successful builds left out), capped,
    for the assembly repair's prompt."""
    out: list[str] = []
    started = False
    for line in log_text.splitlines():
        if line.startswith(("$ ", "trace:", "✔", "[exit ")):
            continue
        if not started and re.match(r"^error\b", line):
            started = True
        if started:
            out.append(line)
    return "\n".join(out)[:cap]


def assemble_leaf(
    lf: Json, m: Json, led: Ledger, check: Checks, out: Path, attempt: int, stamp: Callable[[], str]
) -> Json:
    """The assembly and our full check, recorded in the ledger once per attempt (with the text, and Lean's errors of
    a failed one for its repair). {"outcome": proved / assembly_failed / not_ready (a step has no proof), ...}."""
    try:
        text, _, r = assembly_check(lf, m, led, check, out)
    except ValueError as e:
        return {"outcome": "not_ready", "detail": str(e)}
    rec: Json = {
        "outcome": "proved" if r.get("outcome") == "proved" else "assembly_failed",
        "check_outcome": r.get("outcome"),
        "detail": r.get("detail"),
        "axioms": r.get("axioms"),
        "gen": m["gen"],
        "at": stamp(),
        "text_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "attempt": attempt,
    }
    if rec["outcome"] == "assembly_failed" and (out / "check.log").exists():
        rec["errors"] = lean_error_text((out / "check.log").read_text(errors="replace"))
    if led.put_assembly(str(m["trial"]), str(m["leaf"]), int(m["gen"]), {**rec, "text": text}, attempt):
        return rec
    # another task assembled this attempt first, and the leaf's decisions follow its record: so does this task
    held = led.assembly_at(str(m["trial"]), str(m["leaf"]), int(m["gen"]), attempt)
    return rec if held is None else {k: held.get(k) for k in rec}


def repair_seed(m: Json, led: Ledger, frm: str) -> tuple[str, str]:
    """(the file the assembly repair starts from, Lean's errors it is shown): the assembly's text and errors (`from`
    assembly), or the in-place task's last file with every lemma's proof put in, and its errors (`from` rest).
    Raises ValueError when a proof or the file is missing."""
    if frm == "assembly":
        asm = led.assembly(str(m["trial"]), str(m["leaf"]), int(m["gen"])) or {}
        text = str(asm.get("text") or assembly_text(m, led))
        return text, str(asm.get("errors") or asm.get("detail") or "")
    tries = [a for a in led.attempts(rest_key(m)) if not a.get("free_retry")]
    last = next(
        (a for a in sorted(tries, key=lambda a: str(a.get("at") or ""), reverse=True) if a.get("last_text")), None
    )
    if not last:
        raise ValueError("the in-place task left no file")
    return assembly_text(m, led, base=str(last["last_text"])), str(last.get("errors") or "")
