# SPDX-License-Identifier: Apache-2.0
"""The recorded rounds decided again under each running scaffold: the oracle that holds their verdicts and fix
messages where they are.

The corpus's rounds trace (`runtime_replay.ROUNDS`: each recorded round's run record, events, round files and the host's
answers) is replayed with the package's `rounds.verdict` and `rounds.feedback` under a scaffold (`decided`). The host
answers from the recorded calls by method (`LooseRoundHost`: a later scaffold may ask in another order, or less).
`tests/expected/runtime-rounds.json` holds a digest of each round's result under each running scaffold: a change that
moves a verdict or a fix message changes its digest (tests/regression/test_runtime_rounds_oracle.py). A new scaffold
adds its digests; a retired one's go with it.

`python tests/runtime_rounds_oracle.py` prints the digests (the expected file's content); it is only ever made again for
a change that means to move a running scaffold's rounds, or for a new scaffold, and the commit says why.
"""

from __future__ import annotations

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
EXPECTED = "runtime-rounds.json"  # in tests/expected/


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


def decided(doc: Json, tmp: Path, name: str) -> dict[str, Json]:
    """Each round's verdict record and fix message (or the error it raised) under scaffold `name`, by case and
    round."""
    sc = scaffold.load(cast(Any, name))
    out: dict[str, Json] = {}
    for k, c in enumerate(cast(list[Json], doc["cases"])):
        rp = RR.round_plan(c)  # the round plan the case ran with
        for rnd in cast(list[Json], c["rounds"]):
            n = int(rnd["round"])
            key = f"{c['case']} round {n}"
            raw = RR.round_dir(tmp / f"{name}-c{k}", rnd)
            res: Json = {"role": c["role"], "round": n}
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
    """Each round's digest: its role, round, verdict and fix message."""
    return {k: digest({x: v[x] for x in ("role", "round", "verdict", "fix")}) for k, v in sorted(results.items())}


def expected() -> Json:
    """{"scaffolds": {name: {round: digest}}}, the committed digests."""
    return cast(Json, json.loads((recordings.EXPECTED / EXPECTED).read_text(encoding="utf-8")))


def main() -> int:
    doc = RR.load(RR.ROUNDS)
    out: dict[str, dict[str, str]] = {}
    with tempfile.TemporaryDirectory() as td:
        for name in scaffold.SCAFFOLDS:
            res = decided(doc, Path(td) / name, name)
            errors = sorted(k for k, v in res.items() if "error" in v["verdict"] or "error" in (v["fix"] or {}))
            if errors:
                print(f"{name}: {len(errors)} rounds raised: {errors[:3]}", file=sys.stderr)
                return 1
            out[name] = digests(res)
    print(json.dumps({"scaffolds": out}, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
