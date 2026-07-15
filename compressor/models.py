from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


DEFAULT_TARGET_BITRATES_KBPS = {
    "480p": 800,
    "720p": 1800,
    "1080p": 3500,
    "1440p": 6500,
    "2160p": 12000,
}

DEFAULT_QUALITIES = {
    "libx265": 26,
    "libsvtav1": 32,
    "libx264": 23,
    "hevc_nvenc": 28,
    "h264_nvenc": 25,
}

DEFAULT_PRESETS = {
    "libx265": "medium",
    "libsvtav1": "6",
    "libx264": "medium",
    "hevc_nvenc": "p5",
    "h264_nvenc": "p5",
}


class SuitabilityLevel(str, Enum):
    RECOMMENDED = "推荐"
    POSSIBLE = "可尝试"
    NOT_RECOMMENDED = "不建议"
    UNKNOWN = "未知"


class JobStatus(str, Enum):
    PENDING = "等待"
    RUNNING = "压缩中"
    SUCCESS = "成功"
    NOT_REPLACED = "未替换"
    CANCELLED = "已取消"
    FAILED = "失败"
    MANUAL_RECOVERY = "需人工恢复"


@dataclass(frozen=True, slots=True)
class StreamInfo:
    index: int
    codec_type: str
    codec_name: str = "unknown"
    profile: str = ""
    width: int = 0
    height: int = 0
    pixel_format: str = ""
    frame_rate: float = 0.0
    duration_s: float = 0.0
    bit_rate_bps: int | None = None
    color_space: str = ""
    color_transfer: str = ""
    color_primaries: str = ""
    default: bool = False
    attached_picture: bool = False
    language: str = ""
    title: str = ""


@dataclass(frozen=True, slots=True)
class MediaInfo:
    path: Path
    format_name: str
    duration_s: float
    size_bytes: int
    format_bit_rate_bps: int | None
    streams: tuple[StreamInfo, ...]
    primary_video_index: int
    video_bit_rate_bps: int | None
    bit_rate_estimated: bool = False

    @property
    def primary_video(self) -> StreamInfo:
        for stream in self.streams:
            if stream.index == self.primary_video_index:
                return stream
        raise LookupError(f"找不到主视频流：{self.primary_video_index}")

    @property
    def video_streams(self) -> tuple[StreamInfo, ...]:
        return tuple(stream for stream in self.streams if stream.codec_type == "video")

    @property
    def audio_streams(self) -> tuple[StreamInfo, ...]:
        return tuple(stream for stream in self.streams if stream.codec_type == "audio")

    @property
    def subtitle_streams(self) -> tuple[StreamInfo, ...]:
        return tuple(stream for stream in self.streams if stream.codec_type == "subtitle")

    @property
    def other_streams(self) -> tuple[StreamInfo, ...]:
        return tuple(
            stream
            for stream in self.streams
            if stream.codec_type not in {"video", "audio", "subtitle"}
        )


@dataclass(frozen=True, slots=True)
class MediaFileInfo:
    """FFprobe 摘要，允许仅包含音频的媒体文件。"""

    path: Path
    format_name: str
    duration_s: float
    size_bytes: int
    streams: tuple[StreamInfo, ...]

    @property
    def video_streams(self) -> tuple[StreamInfo, ...]:
        return tuple(
            stream
            for stream in self.streams
            if stream.codec_type == "video" and not stream.attached_picture
        )

    @property
    def audio_streams(self) -> tuple[StreamInfo, ...]:
        return tuple(stream for stream in self.streams if stream.codec_type == "audio")


@dataclass(slots=True)
class SuitabilityRules:
    target_bitrates_kbps: dict[str, int] = field(
        default_factory=lambda: dict(DEFAULT_TARGET_BITRATES_KBPS)
    )
    possible_ratio: float = 1.2
    recommend_ratio: float = 1.5
    efficient_codec_ratio: float = 1.8


@dataclass(frozen=True, slots=True)
class SuitabilityResult:
    level: SuitabilityLevel
    target_bit_rate_bps: int | None
    ratio: float | None
    reason: str
    default_selected: bool


@dataclass(slots=True)
class CompressionSettings:
    encoder: str = "libx265"
    quality: int = 26
    preset: str = "medium"
    audio_mode: str = "auto"
    audio_bitrate_kbps: int = 160
    container: str = "auto"
    max_dimension: int = 0
    extreme_size: bool = False
    min_saving_percent: float = 5.0
    profile_id: str = "balanced"
    manual_ffmpeg_args: str = ""


@dataclass(slots=True)
class AudioExtractionSettings:
    track_number: int = 1
    output_format: str = "mp3"
    bitrate_kbps: int = 192
    output_directory: str = ""


@dataclass(slots=True)
class AudioMergeSettings:
    preserve_original_audio: bool = True
    container: str = "auto"
    bitrate_kbps: int = 192
    language: str = "und"
    title_prefix: str = ""
    output_directory: str = ""


@dataclass(slots=True)
class AppSettings:
    version: int = 4
    last_directory: str = ""
    ffmpeg_dir: str = ""
    compression: CompressionSettings = field(default_factory=CompressionSettings)
    extraction: AudioExtractionSettings = field(default_factory=AudioExtractionSettings)
    merge: AudioMergeSettings = field(default_factory=AudioMergeSettings)
    suitability: SuitabilityRules = field(default_factory=SuitabilityRules)
    qualities: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_QUALITIES))
    presets: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_PRESETS))


@dataclass(frozen=True, slots=True)
class Toolchain:
    ffmpeg_path: Path | None
    ffprobe_path: Path | None
    ffmpeg_version: str = ""
    ffprobe_version: str = ""
    available_encoders: tuple[str, ...] = ()
    error: str = ""

    @property
    def ready(self) -> bool:
        return self.ffmpeg_path is not None and self.ffprobe_path is not None and not self.error


@dataclass(frozen=True, slots=True)
class OutputPlan:
    container: str
    extension: str
    final_path: Path
    temp_path: Path
    transcode_audio: bool


@dataclass(frozen=True, slots=True)
class JobResult:
    source_path: Path
    status: JobStatus
    message: str
    output_path: Path | None = None
    backup_path: Path | None = None
    saved_percent: float | None = None
    command: tuple[str, ...] = ()
    log_tail: tuple[str, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)
