# SPDX-License-Identifier: Apache-2.0
"""`tools/corpus.py`: an account id that only a runtime trace holds is scrubbed and checked like the trials' ids."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("corpus_tool", ROOT / "tools" / "corpus.py")
assert _spec and _spec.loader
corpus = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(corpus)

USER = "0f0e0d0c-0b0a-4908-8706-050403020100"
CREATOR = "11111111-2222-4333-8444-555555555555"


def test_an_account_id_only_in_a_runtime_trace_is_scrubbed(tmp_path: Path):
    trace = {
        "cases": [{"case": "hole-01", "files": {"run.json": {"user_id": USER, "meta": [{"creator_id": CREATOR}]}}}]
    }
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "sessions.json").write_text(json.dumps(trace))

    names, ids = corpus.originals(tmp_path)
    assert {USER, CREATOR} <= set(ids)
    assert corpus.check_objects({"sessions": trace}, names, ids)  # the raw trace fails the check

    out = corpus.scrub(trace, {}, ids)
    assert USER not in json.dumps(out) and CREATOR not in json.dumps(out)
    assert not corpus.check_objects({"sessions": out}, names, ids)
