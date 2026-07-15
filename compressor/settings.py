from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .models import (
    AppSettings,
    AudioExtractionSettings,
    AudioMergeSettings,
    CompressionSettings,
    DEFAULT_PRESETS,
    DEFAULT_QUALITIES,
    DEFAULT_TARGET_BITRATES_KBPS,
    SuitabilityRules,
)
from .presets import CUSTOM_PROFILE_ID, load_preset_catalog


SETTINGS_PATH = Path(__file__).resolve().parents[1] / "settings.json"
SETTINGS_VERSION = 4
SUPPORTED_ENCODERS = tuple(DEFAULT_QUALITIES)
SUPPORTED_AUDIO_MODES = {"auto", "copy", "aac"}
SUPPORTED_CONTAINERS = {"auto", "keep", "mp4", "mkv"}
SUPPORTED_EXTRACTION_FORMATS = {"mp3", "aac", "flac", "wav", "original"}
SUPPORTED_MERGE_CONTAINERS = {"auto", "mp4", "mkv"}


def _bounded_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if low <= number <= high else default


def _bounded_float(value: Any, default: float, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if low <= number <= high else default


def _safe_string(value: Any, default: str = "") -> str:
    return value if isinstance(value, str) else default


def app_settings_from_dict(data: dict[str, Any]) -> AppSettings:
    defaults = AppSettings()
    compression_data = data.get("compression")
    if not isinstance(compression_data, dict):
        compression_data = {}

    encoder = _safe_string(compression_data.get("encoder"), defaults.compression.encoder)
    if encoder not in SUPPORTED_ENCODERS:
        encoder = defaults.compression.encoder
    audio_mode = _safe_string(
        compression_data.get("audio_mode"), defaults.compression.audio_mode
    )
    if audio_mode not in SUPPORTED_AUDIO_MODES:
        audio_mode = defaults.compression.audio_mode
    container = _safe_string(
        compression_data.get("container"), defaults.compression.container
    )
    if container not in SUPPORTED_CONTAINERS:
        container = defaults.compression.container
    profile_default = CUSTOM_PROFILE_ID if compression_data else defaults.compression.profile_id
    profile_id = _safe_string(compression_data.get("profile_id"), profile_default)
    if load_preset_catalog().combination(profile_id) is None:
        profile_id = profile_default
    manual_ffmpeg_args = _safe_string(
        compression_data.get("manual_ffmpeg_args")
    )[:2000]
    if manual_ffmpeg_args.strip():
        profile_id = CUSTOM_PROFILE_ID

    compression = CompressionSettings(
        encoder=encoder,
        quality=_bounded_int(
            compression_data.get("quality"), DEFAULT_QUALITIES[encoder], 18, 35
        ),
        preset=_safe_string(
            compression_data.get("preset"), DEFAULT_PRESETS[encoder]
        ),
        audio_mode=audio_mode,
        audio_bitrate_kbps=_bounded_int(
            compression_data.get("audio_bitrate_kbps"), 160, 64, 512
        ),
        container=container,
        max_dimension=_bounded_int(compression_data.get("max_dimension"), 0, 0, 8192),
        extreme_size=bool(compression_data.get("extreme_size", False)),
        min_saving_percent=_bounded_float(
            compression_data.get("min_saving_percent"), 5.0, 0.0, 95.0
        ),
        profile_id=profile_id,
        manual_ffmpeg_args=manual_ffmpeg_args,
    )

    suitability_data = data.get("suitability")
    if not isinstance(suitability_data, dict):
        suitability_data = {}
    raw_targets = suitability_data.get("target_bitrates_kbps")
    if not isinstance(raw_targets, dict):
        raw_targets = {}
    targets = {
        key: _bounded_int(raw_targets.get(key), value, 100, 200_000)
        for key, value in DEFAULT_TARGET_BITRATES_KBPS.items()
    }
    possible = _bounded_float(suitability_data.get("possible_ratio"), 1.2, 1.0, 5.0)
    recommend = max(
        possible,
        _bounded_float(suitability_data.get("recommend_ratio"), 1.5, 1.0, 8.0),
    )
    efficient = max(
        recommend,
        _bounded_float(
            suitability_data.get("efficient_codec_ratio"), 1.8, 1.0, 10.0
        ),
    )
    suitability = SuitabilityRules(
        target_bitrates_kbps=targets,
        possible_ratio=possible,
        recommend_ratio=recommend,
        efficient_codec_ratio=efficient,
    )

    extraction_data = data.get("extraction")
    if not isinstance(extraction_data, dict):
        extraction_data = {}
    extraction_format = _safe_string(extraction_data.get("output_format"), "mp3")
    if extraction_format not in SUPPORTED_EXTRACTION_FORMATS:
        extraction_format = "mp3"
    extraction = AudioExtractionSettings(
        track_number=_bounded_int(extraction_data.get("track_number"), 1, 1, 99),
        output_format=extraction_format,
        bitrate_kbps=_bounded_int(extraction_data.get("bitrate_kbps"), 192, 64, 512),
        output_directory=_safe_string(extraction_data.get("output_directory")),
    )

    merge_data = data.get("merge")
    if not isinstance(merge_data, dict):
        merge_data = {}
    merge_container = _safe_string(merge_data.get("container"), "auto")
    if merge_container not in SUPPORTED_MERGE_CONTAINERS:
        merge_container = "auto"
    merge = AudioMergeSettings(
        preserve_original_audio=bool(merge_data.get("preserve_original_audio", True)),
        container=merge_container,
        bitrate_kbps=_bounded_int(merge_data.get("bitrate_kbps"), 192, 64, 512),
        language=_safe_string(merge_data.get("language"), "und") or "und",
        title_prefix=_safe_string(merge_data.get("title_prefix")),
        output_directory=_safe_string(merge_data.get("output_directory")),
    )

    raw_qualities = data.get("qualities")
    if not isinstance(raw_qualities, dict):
        raw_qualities = {}
    qualities = {
        encoder_name: _bounded_int(
            raw_qualities.get(encoder_name), default, 18, 35
        )
        for encoder_name, default in DEFAULT_QUALITIES.items()
    }
    raw_presets = data.get("presets")
    if not isinstance(raw_presets, dict):
        raw_presets = {}
    presets = {
        encoder_name: _safe_string(raw_presets.get(encoder_name), default)
        for encoder_name, default in DEFAULT_PRESETS.items()
    }

    return AppSettings(
        version=SETTINGS_VERSION,
        last_directory=_safe_string(data.get("last_directory")),
        ffmpeg_dir=_safe_string(data.get("ffmpeg_dir")),
        compression=compression,
        extraction=extraction,
        merge=merge,
        suitability=suitability,
        qualities=qualities,
        presets=presets,
    )


def app_settings_to_dict(settings: AppSettings) -> dict[str, Any]:
    return {
        "version": SETTINGS_VERSION,
        "last_directory": settings.last_directory,
        "ffmpeg_dir": settings.ffmpeg_dir,
        "compression": {
            "encoder": settings.compression.encoder,
            "quality": settings.compression.quality,
            "preset": settings.compression.preset,
            "audio_mode": settings.compression.audio_mode,
            "audio_bitrate_kbps": settings.compression.audio_bitrate_kbps,
            "container": settings.compression.container,
            "max_dimension": settings.compression.max_dimension,
            "extreme_size": settings.compression.extreme_size,
            "min_saving_percent": settings.compression.min_saving_percent,
            "profile_id": settings.compression.profile_id,
            "manual_ffmpeg_args": settings.compression.manual_ffmpeg_args,
        },
        "extraction": {
            "track_number": settings.extraction.track_number,
            "output_format": settings.extraction.output_format,
            "bitrate_kbps": settings.extraction.bitrate_kbps,
            "output_directory": settings.extraction.output_directory,
        },
        "merge": {
            "preserve_original_audio": settings.merge.preserve_original_audio,
            "container": settings.merge.container,
            "bitrate_kbps": settings.merge.bitrate_kbps,
            "language": settings.merge.language,
            "title_prefix": settings.merge.title_prefix,
            "output_directory": settings.merge.output_directory,
        },
        "suitability": {
            "target_bitrates_kbps": settings.suitability.target_bitrates_kbps,
            "possible_ratio": settings.suitability.possible_ratio,
            "recommend_ratio": settings.suitability.recommend_ratio,
            "efficient_codec_ratio": settings.suitability.efficient_codec_ratio,
        },
        "qualities": settings.qualities,
        "presets": settings.presets,
    }


def load_settings(path: Path = SETTINGS_PATH) -> AppSettings:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return AppSettings()
        return app_settings_from_dict(raw)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return AppSettings()


def save_settings(settings: AppSettings, path: Path = SETTINGS_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f"{path.name}.tmp")
    payload = json.dumps(
        app_settings_to_dict(settings), ensure_ascii=False, indent=2, sort_keys=True
    )
    try:
        temp_path.write_text(payload + "\n", encoding="utf-8")
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink(missing_ok=True)
