from __future__ import annotations

import json
from pathlib import Path

from compressor.models import AppSettings
from compressor.settings import load_settings, save_settings


def test_corrupt_settings_fall_back_to_defaults(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("{broken", encoding="utf-8")
    settings = load_settings(path)
    assert settings.compression.encoder == "libx265"
    assert settings.compression.quality == 26


def test_invalid_values_are_sanitized(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "compression": {"encoder": "bad", "quality": 99, "audio_mode": "bad"},
                "suitability": {"recommend_ratio": -1},
            }
        ),
        encoding="utf-8",
    )
    settings = load_settings(path)
    assert settings.compression.encoder == "libx265"
    assert settings.compression.quality == 26
    assert settings.suitability.recommend_ratio == 1.5


def test_rule_relationships_remain_ordered_after_loading(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "suitability": {
                    "possible_ratio": 2.5,
                    "recommend_ratio": 1.1,
                    "efficient_codec_ratio": 1.2,
                }
            }
        ),
        encoding="utf-8",
    )
    rules = load_settings(path).suitability
    assert rules.possible_ratio <= rules.recommend_ratio <= rules.efficient_codec_ratio


def test_settings_round_trip_and_atomic_temp_cleanup(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    settings = AppSettings(last_directory="C:/中文/视频", ffmpeg_dir="C:/ffmpeg/bin")
    settings.compression.min_saving_percent = 9.5
    settings.compression.encoder = "libsvtav1"
    settings.compression.quality = 32
    settings.compression.preset = "6"
    settings.compression.extreme_size = True
    settings.compression.profile_id = "custom"
    settings.compression.manual_ffmpeg_args = '-g 240 -metadata "comment=测试"'
    settings.extraction.output_format = "flac"
    settings.merge.title_prefix = "旁白-"
    save_settings(settings, path)
    loaded = load_settings(path)
    assert loaded.last_directory == "C:/中文/视频"
    assert loaded.compression.min_saving_percent == 9.5
    assert loaded.compression.encoder == "libsvtav1"
    assert loaded.compression.quality == 32
    assert loaded.compression.preset == "6"
    assert loaded.compression.extreme_size is True
    assert loaded.compression.profile_id == "custom"
    assert loaded.compression.manual_ffmpeg_args == '-g 240 -metadata "comment=测试"'
    assert loaded.version == 4
    assert loaded.extraction.output_format == "flac"
    assert loaded.merge.title_prefix == "旁白-"
    assert not (tmp_path / "settings.json.tmp").exists()


def test_legacy_compression_settings_migrate_to_custom_profile(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"version": 3, "compression": {"encoder": "libx264"}}),
        encoding="utf-8",
    )
    loaded = load_settings(path)
    assert loaded.version == 4
    assert loaded.compression.profile_id == "custom"
