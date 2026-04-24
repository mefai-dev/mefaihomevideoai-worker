"""Prompt construction - every preset must produce a non-empty positive."""

from __future__ import annotations

import pytest

from mefai_worker.prompts import MotionPreset, build_prompts


@pytest.mark.parametrize("preset", list(MotionPreset))
def test_every_preset_has_non_empty_positive(preset: MotionPreset) -> None:
    positive, negative = build_prompts(preset)
    assert positive.strip()
    assert negative.strip()
    # Baseline stylistic string must be present so outputs stay coherent.
    assert "cinematic photorealistic" in positive


def test_style_hint_is_appended_when_given() -> None:
    positive, _ = build_prompts(MotionPreset.BULL_RUN, style_hint="neon noir")
    assert positive.endswith("neon noir")


def test_empty_style_hint_is_ignored() -> None:
    with_empty, _ = build_prompts(MotionPreset.BULL_RUN, style_hint="   ")
    without, _ = build_prompts(MotionPreset.BULL_RUN)
    assert with_empty == without


def test_preset_count_is_sixteen() -> None:
    assert len(list(MotionPreset)) == 16
