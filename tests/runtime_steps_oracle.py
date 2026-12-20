# SPDX-License-Identifier: Apache-2.0
"""The recorded rounds decided again under scaffolds v23 and v24: the oracle that holds v23's verdicts and fix
messages where they are, and shows where v24's step execution changes them.

The corpus's rounds trace (`runtime_replay.ROUNDS`: each recorded round's run record, events, round files and the host's
answers) is replayed with the package's `rounds.verdict` and `rounds.feedback` under a scaffold (`decided`). The host
answers from the recorded calls by method (`LooseRoundHost`: a later scaffold may ask in another order, or less).
`tests/expected/runtime-rounds-v23.json` holds a digest of each round's result under v23, made before any of v24's step
execution was written: a change that moves one of v23's verdicts or fix messages changes its digest. v24's results are
compared with v23's round by round (tests/regression/test_runtime_steps_oracle.py): its verdicts only add the step
records, and its fix messages differ only for hole and in-place tasks, where the continuation replaces the fix rounds.

`python tests/runtime_steps_oracle.py` prints the v23 digests (the expected file's content); it is only ever made
again for a change that means to move v23's rounds, and the commit says why.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, cast

import recordings
import runtime_replay as RR

from prove2me_agent.runtime import rounds, scaffold

Json = dict[str, Any]
V23 = "runtime-rounds-v23.json"  # in tests/expected/
CONTINUE_MAX_MIN = 45  # v24's continuation round at most (steps.CONTINUE_MAX_MIN; this file predates the module)


class LooseRoundHost(RR.ScriptRoundHost):
    """The recorded host answers, taken by method and argument (the first unused one that matches, else the first
    unused one of the method)."""

    def __init__(self, name: str, calls: list[RR.Op]):
        super().__init__(name, calls)
        self.used: set[int] = set()

    def _call(self, method: str, arg: object) -> Any:
        free = [i for i in range(len(self.calls)) if i not in self.used and self.calls[i][0] == method]
        exact = [i for i in free if self.calls[i][1] == arg]
        pick = (exact or free or [None])[0]
        if pick is None:
            raise RR.Mismatch(f"{self.name}: a {method} call the trace does not hold")
        self.used.add(pick)
        return self.calls[pick][2]


def plan_for(c: Json, sc: scaffold.Scaffold) -> rounds.RoundPlan:
    """The round plan the case ran with; under v24 (`step_continuation`), a hole or in-place task with fix rounds
    has the one continuation round instead (as `rounds.round_plan` makes it)."""
    rp = RR.round_plan(c)
    if sc.step_continuation and c["role"] in ("hole", "rest") and rp.fix_rounds >= 1:
        return dataclasses.replace(rp, fix_rounds=1, base=None, fix_minutes=CONTINUE_MAX_MIN, continuation=True)
    return rp


def decided(doc: Json, tmp: Path, name: str) -> dict[str, Json]:
    """Each round's verdict record and fix message (or the error it raised) under scaffold `name`, by case and
    round."""
    sc = scaffold.load(cast(Any, name))
    out: dict[str, Json] = {}
    for k, c in enumerate(cast(list[Json], doc["cases"])):
        rp = plan_for(c, sc)
        for rnd in cast(list[Json], c["rounds"]):
            n = int(rnd["round"])
            key = f"{c['case']} round {n}"
            raw = RR.round_dir(tmp / f"{name}-c{k}", rnd)
            res: Json = {"role": c["role"], "round": n, "continuation": rp.continuation}
            try:
                vh = LooseRoundHost(key, rnd["verdict"]["calls"])
                v = rounds.verdict(raw, rnd["rm"], rnd["files"][f"check.round{n}.json"], n, sc, vh)
                res["verdict"] = RR.steady(RR.unadded(v.record()))  # without the token counts research lacks
            except rounds.Pause as e:
                res["verdict"] = {"pause": str(e)}
            except Exception as e:  # noqa: BLE001 - one round's error is its result
                res["verdict"] = {"error": f"{type(e).__name__}: {e}"}
            try:
                fh = LooseRoundHost(key, rnd["feedback"]["calls"])
                msg = rounds.feedback(raw, rnd["feedback"]["record"], n, sc, rp, RR.facts(c), fh)
                res["fix"] = None if msg is None else {"kind": msg.kind, "text": msg.text}
            except Exception as e:  # noqa: BLE001
                res["fix"] = {"error": f"{type(e).__name__}: {e}"}
            out[key] = res
    return out


def digest(result: Json) -> str:
    return hashlib.sha256(json.dumps(result, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def digests(results: dict[str, Json]) -> dict[str, str]:
    """Each round's digest: its role, round, verdict and fix message (not the plan it ran with)."""
    return {k: digest({x: v[x] for x in ("role", "round", "verdict", "fix")}) for k, v in sorted(results.items())}


def expected_v23() -> Json:
    return cast(Json, json.loads((recordings.EXPECTED / V23).read_text(encoding="utf-8")))


def main() -> int:
    doc = RR.load(RR.ROUNDS)
    with tempfile.TemporaryDirectory() as td:
        res = decided(doc, Path(td), "v23")
    errors = sorted(k for k, v in res.items() if "error" in v["verdict"] or "error" in (v["fix"] or {}))
    if errors:
        print(f"{len(errors)} rounds raised: {errors[:3]}", file=sys.stderr)
        return 1
    print(json.dumps({"scaffold": "v23", "rounds": digests(res)}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
