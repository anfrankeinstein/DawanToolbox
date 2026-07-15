from __future__ import annotations

from pathlib import Path

import pytest

from compressor.presets import (
    CUSTOM_PROFILE_ID,
    PRESET_CATALOG_PATH,
    PresetCatalogError,
    load_preset_catalog,
    parse_manual_arguments,
)


def test_catalog_contains_documented_combinations_and_encoder_presets() -> None:
    catalog = load_preset_catalog(PRESET_CATALOG_PATH)
    assert catalog.warning == ""
    assert [item.identifier for item in catalog.combinations] == [
        "balanced",
        "extreme",
        "compatible",
        CUSTOM_PROFILE_ID,
    ]
    assert all(item.description for item in catalog.combinations)
    for encoder in ("libx264", "libx265", "libsvtav1", "hevc_nvenc", "h264_nvenc"):
        items = catalog.presets_for_encoder(encoder)
        assert items
        assert all(item.value and item.description for item in items)


def test_extreme_combination_uses_av1_ten_bit_size_strategy() -> None:
    profile = load_preset_catalog().combination("extreme")
    assert profile is not None and profile.settings is not None
    assert profile.settings.encoder == "libsvtav1"
    assert profile.settings.quality == 32
    assert profile.settings.preset == "6"
    assert profile.settings.audio_mode == "aac"
    assert profile.settings.audio_bitrate_kbps == 128
    assert profile.settings.extreme_size is True
    assert profile.settings.min_saving_percent == 10.0


def test_manual_arguments_support_quoted_values() -> None:
    assert parse_manual_arguments(
        '-g 240 -tune film -metadata "comment=hello world"'
    ) == (
        "-g",
        "240",
        "-tune",
        "film",
        "-metadata",
        "comment=hello world",
    )


@pytest.mark.parametrize(
    "value",
    (
        "-i evil.mp4",
        "-map 0",
        "-y",
        "output.mp4",
        "ffmpeg -g 240",
    ),
)
def test_manual_arguments_reject_structural_or_unknown_tokens(value: str) -> None:
    with pytest.raises(PresetCatalogError, match="不允许"):
        parse_manual_arguments(value)


@pytest.mark.parametrize("value", ("-g", '-metadata "unfinished'))
def test_manual_arguments_reject_missing_values_and_bad_quotes(value: str) -> None:
    with pytest.raises(PresetCatalogError):
        parse_manual_arguments(value)


def test_corrupt_catalog_falls_back_without_crashing(tmp_path: Path) -> None:
    path = tmp_path / "broken-presets.json"
    path.write_text("{broken", encoding="utf-8")
    catalog = load_preset_catalog(path)
    assert catalog.warning.startswith("预设文件加载失败")
    assert catalog.combination("balanced") is not None
    assert catalog.combination(CUSTOM_PROFILE_ID) is not None
    assert catalog.manual_arguments == {}
