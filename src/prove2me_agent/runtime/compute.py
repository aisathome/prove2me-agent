# SPDX-License-Identifier: Apache-2.0
"""A lane's case cap and a trial's compute, in the unit the lane's scaffold counts: the words the selection's proposal,
its plans and the poster's approval check and dry run use for them.

A scaffold without a budget unit (`budget_unit` null, v22 to v27) counts model minutes: its case cap is GPU-h of the
model's own time, worded as before ("2.0 GPU-h"). A scaffold with one (v28 on) counts completion tokens: the case cap
stays written in GPU-h and is read as `gpu_h` x 60 budget-minutes of `tokens_per_min` tokens (2.0 GPU-h at 3,000 a
minute: 360,000 tokens), its extension likewise, and the model's own time on a leaf has a backstop of
`time_backstop` x the cap (`meter.leaf_ceiling_h`). Nothing here changes a budget: the runtime enforces the caps
(`meter.py`, `holes/budget.py`); this module only states them.

A trial's compute is its leaves at their caps: about every leaf at its case cap expected (a leaf that does not prove
runs to its cap, one that proves stops sooner), at most every leaf at its extension. The bench budget is
BENCH_TOKENS completion tokens, the same as BENCH_GPU_H GPU-h at BENCH_TOKENS_PER_MIN a model-minute: a trial with a
token-capped lane is compared with it in tokens (a minute-capped leaf's GPU-h counted at that rate), one with minute
caps only in GPU-h.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from prove2me_agent.runtime import scaffold
from prove2me_agent.runtime.scaffold import BudgetUnit

BENCH_TOKENS = 2_700_000  # the bench budget in completion tokens
BENCH_TOKENS_PER_MIN = 3_000  # its rate: a model-minute is this many completion tokens
BENCH_GPU_H = BENCH_TOKENS / BENCH_TOKENS_PER_MIN / 60  # the same budget in GPU-h (15)


@dataclass(frozen=True, kw_only=True)
class LeafCap:
    """A leaf's case cap under a scaffold: `gpu_h` as written, the scaffold's budget unit (None: model minutes) and
    its extension's total when it reaches past the cap (None: none)."""

    scaffold: str
    gpu_h: float
    unit: BudgetUnit | None = None
    ext_gpu_h: float | None = None

    @property
    def most_gpu_h(self) -> float:
        """The cap with the extension."""
        return self.ext_gpu_h if self.ext_gpu_h is not None else self.gpu_h

    def tokens(self, gpu_h: float | None = None) -> int | None:
        """`gpu_h` (the cap by default) in completion tokens; None under a minute scaffold."""
        u = self.unit
        return None if u is None else round((self.gpu_h if gpu_h is None else gpu_h) * 60 * u.tokens_per_min)

    def backstop_h(self, gpu_h: float | None = None) -> float | None:
        """The model's own time a leaf may use at `gpu_h` (the cap by default) under a token scaffold; None under a
        minute scaffold, whose cap is that time."""
        u = self.unit
        return None if u is None else u.time_backstop * (self.gpu_h if gpu_h is None else gpu_h)

    def bench_tokens(self, gpu_h: float) -> int:
        """`gpu_h` against the bench budget: its tokens under a token scaffold, else its model minutes at the bench's
        rate."""
        t = self.tokens(gpu_h)
        return t if t is not None else round(gpu_h * 60 * BENCH_TOKENS_PER_MIN)

    def time_h(self, gpu_h: float) -> float:
        """The most model time a leaf at `gpu_h` may use: the time backstop, or the cap itself."""
        b = self.backstop_h(gpu_h)
        return b if b is not None else gpu_h


def gpu_h_text(x: float) -> str:
    """GPU-h as the texts write them: one decimal at least ("2.0", "2.5", "0.25")."""
    s = f"{x:g}"
    return s if "." in s or "e" in s else s + ".0"


def leaf_cap(name: str, gpu_h: float, probe: bool = False) -> LeafCap:
    """A case cap of `gpu_h` under scaffold `name` (one this runtime does not run: model minutes, no extension). A
    probe gets no extension (`holes.budget.extension`)."""
    if name not in scaffold.SCAFFOLDS:
        return LeafCap(scaffold=name, gpu_h=float(gpu_h))
    sc = scaffold.load(name)
    x = sc.extension
    ext = x.total_gpu_h if x is not None and x.total_gpu_h > gpu_h and not probe else None
    return LeafCap(scaffold=name, gpu_h=float(gpu_h), unit=sc.budget_unit, ext_gpu_h=ext)


def token_note(name: object, gpu_h: object) -> str:
    """What a cap of `gpu_h` GPU-h is under scaffold `name` when it counts tokens, " (360,000 completion tokens under
    v28)"; "" under a minute scaffold or for a cap that is not a number, so the minute wording stays as it was."""
    if not isinstance(name, str) or isinstance(gpu_h, bool) or not isinstance(gpu_h, int | float):
        return ""
    t = leaf_cap(name, float(gpu_h)).tokens()
    return "" if t is None else f" ({t:,} completion tokens under {name})"


def cap_text(name: object, gpu_h: object) -> str:
    """A case cap as a text says it: "2.0 GPU-h", and under a token scaffold its tokens after it."""
    return f"{gpu_h} GPU-h{token_note(name, gpu_h)}"


def leaf_text(c: LeafCap) -> str:
    """A leaf's caps in one phrase: the case cap, its extension and, under a token scaffold, its tokens and the time
    backstop."""
    h = gpu_h_text
    ext = c.ext_gpu_h
    t = c.tokens()
    if t is None:
        return f"case cap {h(c.gpu_h)} GPU-h of model time" + (f" ({h(ext)} with the extension)" if ext else "")
    with_ext = f" ({c.tokens(ext):,} with the extension to {h(ext)} GPU-h)" if ext else ""
    back = f" ({h(c.time_h(ext))} with the extension)" if ext else ""
    return (
        f"case cap {h(c.gpu_h)} GPU-h read as {t:,} completion tokens{with_ext}; time backstop "
        f"{h(c.time_h(c.gpu_h))} GPU-h of model time{back}"
    )


@dataclass(frozen=True, kw_only=True)
class Part:
    """Leaves of a trial that run under one cap: `caps` holds one LeafCap, or an A/B's two (each leaf on one of
    them, counted at the dearer)."""

    label: str
    leaves: int
    caps: tuple[LeafCap, ...]


def _cost(c: LeafCap, gpu_h: float, tokens: bool) -> float:
    return float(c.bench_tokens(gpu_h)) if tokens else gpu_h


@dataclass(frozen=True, kw_only=True)
class Totals:
    """A trial's compute: in tokens against the bench budget when any part counts tokens (`tokens`), else in GPU-h;
    `expected` every leaf at its case cap, `most` at its extension, `time_h` the most model time."""

    tokens: bool
    leaves: int
    expected: float
    most: float
    time_h: float
    uncapped: int

    @property
    def budget(self) -> float:
        return float(BENCH_TOKENS) if self.tokens else BENCH_GPU_H


def totals(parts: Sequence[Part]) -> Totals:
    """The parts' compute summed, an A/B's leaf at its dearer arm; a part with no cap is counted apart."""
    capped = [p for p in parts if p.caps]
    tok = any(c.unit is not None for p in capped for c in p.caps)
    return Totals(
        tokens=tok,
        leaves=sum(p.leaves for p in capped),
        expected=sum(p.leaves * max(_cost(c, c.gpu_h, tok) for c in p.caps) for p in capped),
        most=sum(p.leaves * max(_cost(c, c.most_gpu_h, tok) for c in p.caps) for p in capped),
        time_h=sum(p.leaves * max(c.time_h(c.most_gpu_h) for c in p.caps) for p in capped),
        uncapped=sum(p.leaves for p in parts if not p.caps),
    )


def _num(x: float, tokens: bool) -> str:
    return f"{round(x):,} completion tokens" if tokens else f"{gpu_h_text(x)} GPU-h"


def _leaves(n: int) -> str:
    return f"{n} leaf" if n == 1 else f"{n} leaves"


def part_line(p: Part) -> str:
    leaves = _leaves(p.leaves)
    if not p.caps:
        return f"- {p.label}: {leaves}, no case cap (not in the totals)"
    if len(p.caps) == 1:
        c = p.caps[0]
        return f"- {p.label}: {leaves} on {c.scaffold}, {leaf_text(c)}"
    arms = "; ".join(f"{c.scaffold}: {leaf_text(c)}" for c in p.caps)
    return f"- {p.label}: {leaves} split between {' and '.join(c.scaffold for c in p.caps)} (A/B): {arms}"


def lines(parts: Iterable[Part]) -> list[str]:
    """A trial's compute as the proposal and the dry run state it: each part's caps, the totals, the bench budget."""
    ps = [p for p in parts if p.leaves]
    if not ps:
        return ["- no leaves"]
    t = totals(ps)
    out = [part_line(p) for p in ps]
    if not t.leaves:
        return out
    mixed = t.tokens and any(c.unit is None for p in ps for c in p.caps)
    rate = f"; a minute-capped leaf's GPU-h counted at {BENCH_TOKENS_PER_MIN:,} tokens a model-minute" if mixed else ""
    out.append(
        f"- total, {_leaves(t.leaves)}: about {_num(t.expected, t.tokens)} expected (every leaf at its case cap), at "
        f"most {_num(t.most, t.tokens)} (every leaf at its extension"
        + ("; a round may end a step past its token cap" if t.tokens else "")
        + f"){rate}"
        + (f"; model time at most {gpu_h_text(t.time_h)} GPU-h (the time backstop)" if t.tokens else "")
    )
    budget = (
        f"{BENCH_TOKENS:,} completion tokens ({BENCH_GPU_H:g} GPU-h at {BENCH_TOKENS_PER_MIN:,} a model-minute)"
        if t.tokens
        else f"{BENCH_GPU_H:g} GPU-h ({BENCH_TOKENS:,} completion tokens at {BENCH_TOKENS_PER_MIN:,} a model-minute)"
    )
    where = (
        f"{_leaves(t.uncapped)} with no case cap not counted: no bound"
        if t.uncapped
        else "within it"
        if t.most <= t.budget
        else "within it as expected, above it at most"
        if t.expected <= t.budget
        else "above it"
    )
    out.append(
        f"- the bench budget, {budget}: {t.expected / t.budget:.2f}x expected, {t.most / t.budget:.2f}x at most "
        f"({where})"
    )
    return out


def plan_parts(tasks: Iterable[Mapping[str, Any]]) -> list[Part]:
    """A plan's parts from the tasks the poster makes (one first outline a leaf): by block group, scaffold and the
    leaf's case cap, in the tasks' order."""
    n: Counter[tuple[str, str, float | None, bool]] = Counter()
    for t in tasks:
        sp = cast(Mapping[str, Any], t["spec"])
        cap = sp.get("case_cap")
        g = cast(Mapping[str, Any], cap).get("gpu_h") if isinstance(cap, dict) else None
        gpu_h = float(g) if isinstance(g, int | float) and not isinstance(g, bool) and g else None
        n[(str(sp.get("group") or "-"), str(sp["scaffold"]), gpu_h, bool(sp.get("probe")))] += 1
    return [
        Part(label=group, leaves=k, caps=(leaf_cap(sc, gpu_h, probe),) if gpu_h is not None else ())
        for (group, sc, gpu_h, probe), k in n.items()
    ]
