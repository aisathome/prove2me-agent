# SPDX-License-Identifier: Apache-2.0
"""The scaffold oracle's overrun tolerance: a recorded round may end part of a step past its minute cap, so minutes
within `OVERRUN_MIN` of what a proof used still fund it, and a larger shortfall is a loss."""

from __future__ import annotations

import runtime_scaffold_oracle as OR


def test_an_overrun_within_one_step_is_funded_by_the_same_cap() -> None:
    assert OR.OVERRUN_MIN == 0.5
    assert not OR.short(61, 61.2)  # the round ran under a 61-minute cap and used 61.2
    assert not OR.short(61, 61.5)
    assert not OR.short(61, 60.0)


def test_a_shortfall_past_the_tolerance_is_still_a_loss() -> None:
    assert OR.short(61, 61.6)  # 0.6 model-minutes short
    assert OR.short(50, 74.2)
