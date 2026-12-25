# SPDX-License-Identifier: Apache-2.0
"""The runners' Lean environment, from the package's own Lean project (no harness needed: the selection reads it)."""

from __future__ import annotations

import functools
import json
from importlib import resources
from typing import Any

Json = dict[str, Any]


@functools.cache
def environment() -> Json:
    """The runners' environment, from the package's own Lean project: its toolchain and Mathlib revision."""
    env = resources.files("prove2me_agent.runtime").joinpath("data", "lean-env")
    manifest = json.loads(env.joinpath("lake-manifest.json").read_text(encoding="utf-8"))
    rev = next(p["rev"] for p in manifest["packages"] if p["name"] == "mathlib")
    return {"toolchain": env.joinpath("lean-toolchain").read_text(encoding="utf-8").strip(), "mathlib_rev": rev}
