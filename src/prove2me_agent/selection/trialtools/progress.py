# SPDX-License-Identifier: Apache-2.0
"""`p2m-select progress`: how far each earlier run of some leaves got, per outline, from a saved task list (offline).

    p2m-select progress --tasks TASKS.json.gz --leaves LEAVES.json --out PROGRESS.json

LEAVES.json is a JSON list of leaf ids (`p2m-xxxxxx`). The records are `retry.progress`'s (the ones `auto.json`
carries): per leaf the best outline's closed steps over its steps, the trials that ran it, its GPU-hours and every
outline generation. OUT gets them as JSON; stdout gets one line a leaf, best closed fraction first:
`<leaf> <best> <trials> <GPU-h>`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from .. import failed_pool, retry
from ..store import read_json, write_text


def progress_file(tasks: Path, leaves: Path, out: Path) -> list[str]:
    """Write OUT and return the lines to print."""
    raw: object = json.loads(leaves.read_text())
    items = cast(list[object], raw) if isinstance(raw, list) else None
    if items is None or not all(isinstance(x, str) for x in items):
        raise ValueError(f"{leaves}: not a JSON list of leaf ids")
    res = retry.progress(failed_pool.tasks_of(read_json(tasks)), [str(x) for x in items])
    write_text(out, json.dumps(res, indent=1) + "\n")
    return [
        f"{leaf} {r['best']} {r['runs']} {r['gpu_h']}"
        for leaf, r in sorted(res.items(), key=lambda kv: (-kv[1]["frac"], -kv[1]["closed"]))
    ]
