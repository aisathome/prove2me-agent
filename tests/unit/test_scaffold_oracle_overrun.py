# SPDX-License-Identifier: Apache-2.0
"""The scaffold oracle's overrun tolerance: a recorded round may end part of a step past its minute cap, so the same
cap still funds a proof that used up to `OVERRUN_MIN` more; a smaller cap, or a larger overrun, is a loss."""

from __future__ import annotations

import runtime_scaffold_oracle as OR


def test_an_overrun_within_one_step_is_funded_by_the_same_cap() -> None:
    assert OR.OVERRUN_MIN == 0.5
    assert not OR.short(61, 61.2, 61)  # the round ran under a 61-minute cap and used 61.2
    assert not OR.short(61, 61.5, 61)
    assert not OR.short(70, 61.2, 61)
    assert not OR.short(61, 60.0, 61)


def test_a_shortfall_past_the_tolerance_is_still_a_loss() -> None:
    assert OR.short(61, 61.6, 61)  # 0.6 model-minutes past the cap it ran under
    assert OR.short(50, 74.2, 75)


def test_a_cap_cut_below_what_the_proof_used_is_a_loss() -> None:
    assert OR.short(60, 60.4, 61)  # it used 60.4 under 61: 60 is short, however small the cut
    assert OR.short(61, 61.2, 62)
