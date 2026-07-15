"""Windows 视频压缩工具的核心包。"""

from .command_builder import build_ffmpeg_command
from .models import (
    AppSettings,
    AudioExtractionSettings,
    AudioMergeSettings,
    CompressionSettings,
    JobResult,
    JobStatus,
    MediaInfo,
    StreamInfo,
    SuitabilityLevel,
    SuitabilityResult,
    SuitabilityRules,
    Toolchain,
)
from .media_tools import execute_audio_extraction, execute_audio_merge
from .probe import probe_file, probe_media, scan_video_files
from .suitability import assess_suitability
from .worker import execute_and_replace

__all__ = [
    "AppSettings",
    "AudioExtractionSettings",
    "AudioMergeSettings",
    "CompressionSettings",
    "JobResult",
    "JobStatus",
    "MediaInfo",
    "StreamInfo",
    "SuitabilityLevel",
    "SuitabilityResult",
    "SuitabilityRules",
    "Toolchain",
    "assess_suitability",
    "build_ffmpeg_command",
    "execute_and_replace",
    "execute_audio_extraction",
    "execute_audio_merge",
    "probe_file",
    "probe_media",
    "scan_video_files",
]
