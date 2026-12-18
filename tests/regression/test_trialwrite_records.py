# SPDX-License-Identifier: Apache-2.0
"""`p2m-runtime trial write` against a real trial's records, byte for byte: local only (the records are private).

`P2M_RESEARCH_ROOT` names a research-layout folder (raw/, plans/, trials/, leaves.jsonl) and `P2M_TRIAL_WRITE` one or
more write files (separated by the path separator), each made for a trial that folder already holds. For each, the
test rebuilds the folder as it was before the trial's write (the registry up to the selection's first line, the
calibration leaf's selection), runs the write, and compares the selection, its mirror, the documents and the registry
lines with the folder's own. Without both variables the test skips."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any, cast

import pytest

from prove2me_agent.runtime.post import trialwrite as TW

Json = dict[str, Any]
ROOT_ENV = "P2M_RESEARCH_ROOT"
WRITE_ENV = "P2M_TRIAL_WRITE"
WRITES = [Path(p) for p in (os.environ.get(WRITE_ENV) or "").split(os.pathsep) if p]


def _tree(d: Path) -> dict[str, bytes]:
    return {str(f.relative_to(d)): f.read_bytes() for f in sorted(d.rglob("*")) if f.is_file()}


@pytest.mark.skipif(not (os.environ.get(ROOT_ENV) and WRITES), reason=f"{ROOT_ENV} and {WRITE_ENV} not set")
@pytest.mark.parametrize("write", WRITES, ids=[p.name for p in WRITES])
def test_a_trials_records_are_written_again_byte_for_byte(write: Path, tmp_path: Path) -> None:
    root = Path(os.environ[ROOT_ENV])
    spec = TW.load(write)
    sel = cast(Json, spec["selection"])
    folder = str(sel["folder"])
    lines = (root / "leaves.jsonl").read_text(encoding="utf-8").splitlines(keepends=True)
    mine = [i for i, x in enumerate(lines) if x.strip() and json.loads(x).get("selection") == folder]
    assert mine and mine == list(range(mine[0], mine[-1] + 1)), f"{folder}: its registry lines are not one run"
    work = tmp_path / "root"
    (work / "raw").mkdir(parents=True)
    (work / "leaves.jsonl").write_text("".join(lines[: mine[0]]), encoding="utf-8")
    cal = str(cast(Json, sel["calibration"])["selection"])
    (work / "raw" / cal).mkdir()
    shutil.copy(root / "raw" / cal / "selection.json", work / "raw" / cal / "selection.json")
    today = str(json.loads(lines[mine[0]])["added"])

    TW.write(work, spec, today)

    assert _tree(work / "raw" / folder) == _tree(root / "raw" / folder)
    for rel in cast(Json, spec.get("files") or {}):
        assert (work / rel).read_bytes() == (root / rel).read_bytes(), rel
    assert (work / "leaves.jsonl").read_text(encoding="utf-8") == "".join(lines[: mine[-1] + 1])
