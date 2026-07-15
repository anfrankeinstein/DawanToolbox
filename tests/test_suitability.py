from __future__ import annotations

from pathlib import Path

import pytest

from compressor.models import SuitabilityLevel, SuitabilityRules
from compressor.suitability import assess_suitability, estimate_target_bitrate


def test_portrait_1080p_uses_orientation_independent_tier(media_factory) -> None:
    media = media_factory(Path("portrait.mp4"), width=1080, height=1920, bitrate=5_250_000)
    result = assess_suitability(media)
    assert result.target_bit_rate_bps == 3_500_000
    assert result.ratio == pytest.approx(1.5)
    assert result.level is SuitabilityLevel.RECOMMENDED


def test_60fps_and_ten_bit_factors(media_factory) -> None:
    media = media_factory(
        Path("10bit.mp4"),
        fps=60,
        bitrate=10_000_000,
        pixel_format="yuv420p10le",
    )
    assert estimate_target_bitrate(media, SuitabilityRules()) == 8_050_000


def test_hevc_requires_efficient_codec_threshold(media_factory) -> None:
    possible = media_factory(Path("hevc.mkv"), codec="hevc", bitrate=6_000_000)
    recommended = media_factory(Path("hevc2.mkv"), codec="hevc", bitrate=6_300_000)
    assert assess_suitability(possible).level is SuitabilityLevel.POSSIBLE
    assert assess_suitability(recommended).level is SuitabilityLevel.RECOMMENDED


def test_missing_bitrate_is_unknown(media_factory) -> None:
    media = media_factory(Path("unknown.mp4"), bitrate=None)
    result = assess_suitability(media)
    assert result.level is SuitabilityLevel.UNKNOWN
    assert result.default_selected is False


def test_over_4k_scales_by_pixel_count(media_factory) -> None:
    media = media_factory(Path("8k.mp4"), width=7680, height=4320, bitrate=100_000_000)
    assert estimate_target_bitrate(media, SuitabilityRules()) == 48_000_000
