# SPDX-License-Identifier: Apache-2.0
"""The recorded tasks decided again under a later scaffold: the oracle that holds v23's decisions where they are, and
shows where v24's differ from them.

The holes' part of the test corpus (`runtime_after_corpus`) holds what followed each recorded task of the research
runtime's v21/v22 runs. Replayed with the package's holes under scaffold v23 (`as_scaffold`), each case gives the
ledger objects the task's end writes, the tasks its decision creates (each one's order and spec) and what it cancels.
`tests/expected/runtime-after-v23.json` holds a digest of each case's result, made when v23 was the newest scaffold
(before any v24 rule was written): a change that moves one of v23's decisions changes its digest. v24's results are
compared with v23's case by case; a difference must come with a rule line of a v24 rule (`tests/regression`).

`python tests/runtime_scaffold_oracle.py` prints the v23 digests (the expected file's content); it is only ever made
again for a change that means to move v23's decisions, and the commit says why.
"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, cast

import recordings
import runtime_after_corpus as RAC

Json = dict[str, Any]
V23 = "runtime-after-v23.json"  # in tests/expected/


def decided(doc: Json, tmp: Path, scaffold: str) -> dict[str, Json]:
    """Each case's result under `scaffold` (steady: wall-clock stamps left out), or {"error"} when it raised."""
    out: dict[str, Json] = {}
    for k, case in enumerate(cast(list[Json], doc["cases"])):
        name = str(case.get("case") or case.get("task"))
        try:
            out[name] = cast(Json, RAC.steady(RAC.replay(case, tmp / f"{scaffold}-c{k}", as_scaffold=scaffold)))
        except Exception as e:  # noqa: BLE001 - one case's error is its result
            out[name] = {"error": f"{type(e).__name__}: {e}"}
    return out


def digest(result: Json) -> str:
    return hashlib.sha256(json.dumps(result, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def digests(results: dict[str, Json]) -> dict[str, str]:
    return {k: digest(v) for k, v in sorted(results.items())}


def expected_v23() -> Json:
    return cast(Json, json.loads((recordings.EXPECTED / V23).read_text(encoding="utf-8")))


def main() -> int:
    doc = RAC.load()
    with tempfile.TemporaryDirectory() as td:
        res = decided(doc, Path(td), "v23")
    errors = sorted(k for k, v in res.items() if "error" in v)
    if errors:
        print(f"{len(errors)} cases raised: {errors[:3]}", file=sys.stderr)
        return 1
    print(json.dumps({"scaffold": "v23", "cases": digests(res)}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
