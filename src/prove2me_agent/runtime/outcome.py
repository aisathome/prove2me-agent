# SPDX-License-Identifier: Apache-2.0
"""The outcome model the scaffold simulator samples from (`simulate.py`): how often a moderate-hard leaf's tasks
prove, fail and in which way, and how many minutes they use, as counts from the recorded trials.

The model is `data/outcome-model.json`, written by `tools/fit_outcome_model.py` from the gateway's public task list,
the tasks' round records and the test corpus. It holds counts only (aggregates of tasks, no leaf, statement or person
named), so it can be refitted when the records grow and the diff shows what moved. Each rate is kept with its
uncertainty: a posterior draw (`Draw`) samples every rate from its Beta (or Dirichlet) posterior once, and the
simulator runs all its leaves under that draw; many draws give the intervals.

The rates, each with its cells' counts `[proved, of]`:

- `step_r1`: a step's first try proves in round 1, by round 1's minutes (`buckets`), the leaf's first step of the
  trial or a later one, and the leaf new to the lane or retried. A cell is partly pooled with the one above it (all
  classes, then all positions): its prior is a Beta of `kappa` pseudo-observations at the parent's draw.
- `second_try`: a step's second or later try (a plain retry, arm B, a disproof attempt) proves.
- `repair_step`: a step of a repair outline proves, the repair made after a step shown or said false, or not.
- `fail_type`: what a first try that did not prove in round 1 ended as (Dirichlet): a compile error, `sorry`s left in
  a file that compiles, `sorry`s left beside Lean errors, a disproof, a note that the step is false.
- `fix_rescue`: a fix round proves the step, by the round before's failure type; `fix_falling`: a failed fix round
  left fewer errors and `sorry`s than the round before (the extra fix rounds run only then). The fitted model also
  holds two parameters of the retired v24 that no running scaffold reads (`UNREAD`): they are drawn and dropped, so
  that the posterior draws after them stay what they were, until the model is fitted again without them.
- `outline`: an outline is accepted at all (first and repair outlines apart), the minutes the accepted ones took
  (`minutes`: an outline is accepted when its time to accept fits in the minutes its rounds have), and the minutes
  the others used (`fail_minutes`).
- `steps`: how many lemma steps an accepted outline has (repairs: how many new steps).
- `minutes`: the minutes a round 1 proof used (by bucket), and the share of its round a failed round used.
- `recorded`: each scaffold's recorded moderate-hard leaf-runs, for the calibration: leaves, proved, GPU-h.
"""

from __future__ import annotations

import bisect
import itertools
import json
import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib import resources
from typing import Any, Literal, cast, get_args

Json = dict[str, Any]

Pos = Literal["first", "later"]
Cls = Literal["new", "retried"]
Fail = Literal["compile_error", "sorry_only", "sorry_errors", "disproved", "said_false"]
FAILS: tuple[Fail, ...] = get_args(Fail)
POS: tuple[Pos, ...] = get_args(Pos)
CLS: tuple[Cls, ...] = get_args(Cls)
# the failure types a fix round may follow (a disproof and a note that the step is false end the task)
FIXED: tuple[Fail, ...] = ("compile_error", "sorry_only", "sorry_errors")
UNREAD = ("continuation_rescue", "box_extend")  # the retired v24's, in the fitted model: drawn, never read
OutlineKind = Literal["first", "repair"]
MODEL_V = 1
FIX_REF_MIN = 20.0  # the minutes the recorded fix rounds had (the trials' fix rounds: 20 minutes each)


class ModelError(ValueError):
    """An outcome model that does not load: a missing cell, a count that is not one, a quantile list out of order."""


def _pair(x: object, at: str) -> tuple[int, int]:
    if not (isinstance(x, list) and len(cast(list[Any], x)) == 2):
        raise ModelError(f"{at}: not [proved, of]")
    k, n = cast(list[Any], x)
    if not (isinstance(k, int) and isinstance(n, int) and 0 <= k <= n):
        raise ModelError(f"{at}: {x!r} is no count pair")
    return k, n


def _quantiles(x: object, at: str) -> tuple[float, ...]:
    if not isinstance(x, list) or len(cast(list[Any], x)) < 2:
        raise ModelError(f"{at}: not a quantile list")
    q = tuple(float(v) for v in cast(list[Any], x))
    if any(b < a for a, b in itertools.pairwise(q)) or q[0] < 0:
        raise ModelError(f"{at}: quantiles out of order")
    return q


def _obj(x: object, at: str) -> Json:
    if not isinstance(x, dict):
        raise ModelError(f"{at}: not an object")
    return cast(Json, x)


@dataclass(frozen=True, kw_only=True)
class Recorded:
    """A scaffold's recorded moderate-hard leaf-runs (finished ones): how many, how many proved, their GPU-h (sum and
    sum of squares, for its interval)."""

    leaves: int
    proved: int
    gpu_h: float
    gpu_h_sq: float


@dataclass(frozen=True, kw_only=True)
class Model:
    """The fitted counts (`data/outcome-model.json`), checked when loaded."""

    doc: Json
    kappa: float
    buckets: tuple[int, ...]  # round 1's minutes: the upper bound of each bucket but the last (open)

    def bucket(self, minutes: float) -> str:
        """The bucket of round 1's minutes: `<=40`, `41-60`, ..., `>90`."""
        i = bisect.bisect_left(self.buckets, math.ceil(minutes))
        return bucket_name(self.buckets, i)

    def cells(self, *path: str) -> Json:
        x: object = self.doc
        for p in path:
            x = _obj(x, "/".join(path)).get(p)
            if x is None:
                raise ModelError(f"{'/'.join(path)}: missing")
        return _obj(x, "/".join(path))

    def pair(self, *path: str) -> tuple[int, int]:
        x: object = self.doc
        for p in path:
            x = _obj(x, "/".join(path)).get(p)
        return _pair(x, "/".join(path))

    def quantiles(self, *path: str) -> tuple[float, ...]:
        x: object = self.doc
        for p in path:
            x = _obj(x, "/".join(path)).get(p)
        return _quantiles(x, "/".join(path))

    def recorded(self) -> dict[str, Recorded]:
        out: dict[str, Recorded] = {}
        for sc, r in self.cells("recorded").items():
            d = _obj(r, f"recorded/{sc}")
            out[str(sc)] = Recorded(
                leaves=int(d["leaves"]), proved=int(d["proved"]), gpu_h=float(d["gpu_h"]), gpu_h_sq=float(d["gpu_h_sq"])
            )
        return out


def bucket_name(bounds: Sequence[int], i: int) -> str:
    if i == 0:
        return f"<={bounds[0]}"
    if i >= len(bounds):
        return f">{bounds[-1]}"
    return f"{bounds[i - 1] + 1}-{bounds[i]}"


def bucket_names(bounds: Sequence[int]) -> list[str]:
    return [bucket_name(bounds, i) for i in range(len(bounds) + 1)]


def check(m: Model) -> Model:
    """Every cell the simulator reads is there and well formed (a missing one fails at load, not mid-run)."""
    for b in bucket_names(m.buckets):
        m.pair("step_r1", b, "all")
        for p in POS:
            m.pair("step_r1", b, p, "all")
            for c in CLS:
                m.pair("step_r1", b, p, c)
        m.quantiles("minutes", "proof_r1", b)
    m.pair("second_try")
    for f in ("falsity", "plain"):
        m.pair("repair_step", f)
    for p in POS:
        for f in FAILS:
            if not isinstance(m.cells("fail_type", p).get(f), int):
                raise ModelError(f"fail_type/{p}/{f}: not a count")
    for f in FIXED:
        m.pair("fix_rescue", f)
    for f in FAILS:
        m.quantiles("minutes", "fail_frac", f)
    m.quantiles("minutes", "fix_proof")
    m.quantiles("minutes", "fix_fail_frac")
    m.pair("fix_falling")
    for name in UNREAD:
        m.pair(name)
    for k in get_args(OutlineKind):
        m.pair("outline", k, "accepted")
        m.quantiles("outline", k, "minutes")
        m.quantiles("outline", k, "fail_minutes")
        hist = m.cells("steps", k)
        if not hist or any(not (str(s).isdigit() and isinstance(c, int) and c >= 0) for s, c in hist.items()):
            raise ModelError(f"steps/{k}: not a histogram")
    m.recorded()
    return m


def from_doc(doc: Mapping[str, Any]) -> Model:
    d = dict(doc)
    if d.get("v") != MODEL_V:
        raise ModelError(f"outcome model version {d.get('v')!r}, not {MODEL_V}")
    b = d.get("buckets")
    if not isinstance(b, list) or not b or any(not isinstance(x, int) for x in cast(list[Any], b)):
        raise ModelError("buckets: not a list of minutes")
    return check(Model(doc=d, kappa=float(d["kappa"]), buckets=tuple(cast(list[int], b))))


def load() -> Model:
    """The packaged model (data/outcome-model.json)."""
    raw = resources.files("prove2me_agent.runtime").joinpath("data", "outcome-model.json").read_text("utf-8")
    return from_doc(json.loads(raw))


# ----------------------------------------------------------------------------- one posterior draw


def _beta(rng: random.Random, a: float, b: float) -> float:
    return rng.betavariate(max(a, 1e-6), max(b, 1e-6))


def _dirichlet(rng: random.Random, counts: Mapping[Fail, float]) -> dict[Fail, float]:
    g: dict[Fail, float] = {k: rng.gammavariate(v + 1.0, 1.0) for k, v in counts.items()}  # a uniform prior
    s = sum(g.values())
    return {k: v / s for k, v in g.items()}


@dataclass(frozen=True, kw_only=True)
class Draw:
    """Every rate of the model drawn once from its posterior (`draw`), and the minutes tables (fixed: their spread is
    the leaves', not the model's uncertainty)."""

    m: Model
    step_r1: dict[tuple[str, Pos, Cls], float]
    second_try: float
    repair_step: dict[bool, float]  # by falsity
    fail_type: dict[Pos, dict[Fail, float]]
    fix_rescue: dict[Fail, float]
    fix_falling: float
    outline_accepted: dict[OutlineKind, float]

    def p_step(self, minutes: float, pos: Pos, cls: Cls) -> float:
        """A first try's chance to prove the step in round 1 at `minutes`: its bucket's rate, times `fits_r1`."""
        return self.step_r1[(self.m.bucket(minutes), pos, cls)] * self.fits_r1(minutes)

    def fits_r1(self, minutes: float) -> float:
        """The share of the bucket's proofs that fit in `minutes`, against those that fit in the bucket's top (a cap
        cut within a bucket loses the proofs that took longer)."""
        i = bisect.bisect_left(self.m.buckets, math.ceil(minutes))
        q = self.m.quantiles("minutes", "proof_r1", bucket_name(self.m.buckets, i))
        top = cdf(q, float(self.m.buckets[i])) if i < len(self.m.buckets) else 1.0
        return min(1.0, cdf(q, minutes) / top) if top > 0 else 1.0

    def fits_fix(self, minutes: float) -> float:
        """The share of the fix rounds' proofs that fit in `minutes`, against the minutes the recorded fix rounds had
        (`FIX_REF_MIN`): a shorter fix round rescues less, a longer one no more than the record shows."""
        q = self.m.quantiles("minutes", "fix_proof")
        ref = cdf(q, FIX_REF_MIN)
        return min(1.0, cdf(q, minutes) / ref) if ref > 0 else 1.0


def draw(m: Model, rng: random.Random, mean: bool = False) -> Draw:
    """One draw of every rate from its posterior; `mean`: each rate at its posterior mean instead (no sampling)."""

    def beta(a: float, b: float) -> float:
        return a / (a + b) if mean else _beta(rng, a, b)

    def post(k: int, n: int, prior: float = 0.5, kappa: float = 2.0) -> float:
        return beta(kappa * prior + k, kappa * (1 - prior) + n - k)

    step: dict[tuple[str, Pos, Cls], float] = {}
    for b in bucket_names(m.buckets):
        top = post(*m.pair("step_r1", b, "all"))
        for p in POS:
            mid = post(*m.pair("step_r1", b, p, "all"), prior=top, kappa=m.kappa)
            for c in CLS:
                step[(b, p, c)] = post(*m.pair("step_r1", b, p, c), prior=mid, kappa=m.kappa)
    fails: dict[Pos, dict[Fail, float]] = {}
    for p in POS:
        counts: dict[Fail, float] = {f: float(m.cells("fail_type", p)[f]) for f in FAILS}
        if mean:
            s = sum(counts.values()) + len(FAILS)
            fails[p] = {f: (v + 1) / s for f, v in counts.items()}
        else:
            fails[p] = _dirichlet(rng, counts)
    second_try = post(*m.pair("second_try"))
    repair_step = {True: post(*m.pair("repair_step", "falsity")), False: post(*m.pair("repair_step", "plain"))}
    fix_rescue: dict[Fail, float] = {f: post(*m.pair("fix_rescue", f)) for f in FIXED}
    fix_falling = post(*m.pair("fix_falling"))
    for name in UNREAD:  # drawn and dropped, so that the draws after them stay what they were
        post(*m.pair(name))
    return Draw(
        m=m,
        step_r1=step,
        second_try=second_try,
        repair_step=repair_step,
        fail_type=fails,
        fix_rescue=fix_rescue,
        fix_falling=fix_falling,
        outline_accepted={k: post(*m.pair("outline", k, "accepted")) for k in get_args(OutlineKind)},
    )


# ----------------------------------------------------------------------------- the minutes tables


def quantile(q: Sequence[float], u: float) -> float:
    """The quantile function of a table of evenly spaced quantiles (0 % .. 100 %), at u in [0, 1]."""
    x = u * (len(q) - 1)
    i = min(int(x), len(q) - 2)
    return q[i] + (q[i + 1] - q[i]) * (x - i)


def cdf(q: Sequence[float], v: float) -> float:
    """The share of the table at or below v (the inverse of `quantile`)."""
    if v <= q[0]:
        return 0.0
    if v >= q[-1]:
        return 1.0
    i = bisect.bisect_right(q, v) - 1
    lo, hi = q[i], q[i + 1]
    return (i + ((v - lo) / (hi - lo) if hi > lo else 1.0)) / (len(q) - 1)


def below(q: Sequence[float], cap: float, u: float) -> float:
    """A value of the table drawn below `cap` (u in [0, 1] spread over the table's share under the cap)."""
    f = cdf(q, cap)
    return min(cap, quantile(q, u * f)) if f > 0 else cap * u


def steps_of(m: Model, kind: OutlineKind, u: float) -> int:
    """An outline's lemma steps, drawn from its histogram (u in [0, 1])."""
    hist = sorted((int(k), int(v)) for k, v in m.cells("steps", kind).items())
    total = sum(v for _, v in hist)
    if total <= 0:
        raise ModelError(f"steps/{kind}: empty")
    acc = 0.0
    for k, v in hist:
        acc += v / total
        if u < acc:
            return k
    return hist[-1][0]


def fail_of(probs: Mapping[Fail, float], u: float) -> Fail:
    acc = 0.0
    for f in FAILS:
        acc += probs[f]
        if u < acc:
            return f
    return FAILS[-1]
