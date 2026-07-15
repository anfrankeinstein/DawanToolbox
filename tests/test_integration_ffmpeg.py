from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from compressor.media_tools import execute_audio_extraction, execute_audio_merge
from compressor.models import (
    AudioExtractionSettings,
    AudioMergeSettings,
    CompressionSettings,
    JobStatus,
)
from compressor.probe import probe_media, scan_video_files
from compressor.tools import find_toolchain
from compressor.worker import execute_and_replace


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_PATH = PROJECT_ROOT / "test" / "胶片写真.mp4"
RUN_INTEGRATION = os.environ.get("RUN_FFMPEG_INTEGRATION") == "1"


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file_handle:
        for block in iter(lambda: file_handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not RUN_INTEGRATION,
        reason="设置 RUN_FFMPEG_INTEGRATION=1 才运行真实转码测试",
    ),
]


def _copy_sample(tmp_path: Path, name: str) -> Path:
    if not SAMPLE_PATH.is_file():
        pytest.skip("测试样片不存在")
    target = tmp_path / name
    shutil.copy2(SAMPLE_PATH, target)
    return target


def test_real_libx265_compression_uses_backup_and_preserves_sample(tmp_path: Path) -> None:
    original_hash = file_hash(SAMPLE_PATH)
    source = _copy_sample(tmp_path, "CPU 中文样片.mp4")
    toolchain = find_toolchain()
    if not toolchain.ready or "libx265" not in toolchain.available_encoders:
        pytest.skip("libx265 不可用")
    media = probe_media(source, toolchain.ffprobe_path or "ffprobe")
    result = execute_and_replace(
        media,
        CompressionSettings(
            encoder="libx265",
            quality=26,
            preset="medium",
            max_dimension=720,
            min_saving_percent=5,
        ),
        ffmpeg_path=toolchain.ffmpeg_path or "ffmpeg",
        ffprobe_path=toolchain.ffprobe_path or "ffprobe",
    )
    assert result.status is JobStatus.SUCCESS, result.message
    assert result.output_path and result.output_path.is_file()
    assert result.backup_path and result.backup_path.is_file()
    assert result.backup_path.parent.name == "待删除"
    assert result.saved_percent is not None and result.saved_percent >= 5
    output_media = probe_media(result.output_path, toolchain.ffprobe_path or "ffprobe")
    assert abs(output_media.duration_s - media.duration_s) <= max(2, media.duration_s * 0.01)
    assert file_hash(result.backup_path) == original_hash
    assert file_hash(SAMPLE_PATH) == original_hash


def test_real_hevc_nvenc_compression_when_available(tmp_path: Path) -> None:
    original_hash = file_hash(SAMPLE_PATH)
    source = _copy_sample(tmp_path, "NVENC 中文样片.mp4")
    toolchain = find_toolchain()
    if not toolchain.ready or "hevc_nvenc" not in toolchain.available_encoders:
        pytest.skip("HEVC NVENC 运行测试未通过")
    media = probe_media(source, toolchain.ffprobe_path or "ffprobe")
    result = execute_and_replace(
        media,
        CompressionSettings(
            encoder="hevc_nvenc",
            quality=28,
            preset="p5",
            min_saving_percent=5,
        ),
        ffmpeg_path=toolchain.ffmpeg_path or "ffmpeg",
        ffprobe_path=toolchain.ffprobe_path or "ffprobe",
    )
    assert result.status is JobStatus.SUCCESS, result.message
    assert result.output_path and result.output_path.is_file()
    assert result.backup_path and result.backup_path.is_file()
    assert result.saved_percent is not None and result.saved_percent >= 5
    assert file_hash(result.backup_path) == original_hash
    assert file_hash(SAMPLE_PATH) == original_hash


def test_lavfi_generated_video_full_scan_and_compression(tmp_path: Path) -> None:
    toolchain = find_toolchain()
    if not toolchain.ready or "libx265" not in toolchain.available_encoders:
        pytest.skip("FFmpeg/libx265 不可用")
    source = tmp_path / "lavfi 测试源.mp4"
    completed = subprocess.run(
        [
            str(toolchain.ffmpeg_path),
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=30",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=1000:sample_rate=48000",
            "-t",
            "2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-qp",
            "0",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            str(source),
        ],
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr.decode(errors="replace")
    assert scan_video_files(tmp_path) == [source]
    media = probe_media(source, toolchain.ffprobe_path or "ffprobe")
    result = execute_and_replace(
        media,
        CompressionSettings(
            encoder="libx265",
            quality=28,
            preset="ultrafast",
            min_saving_percent=5,
        ),
        ffmpeg_path=toolchain.ffmpeg_path or "ffmpeg",
        ffprobe_path=toolchain.ffprobe_path or "ffprobe",
    )
    assert result.status is JobStatus.SUCCESS, result.message
    assert result.output_path and result.output_path.is_file()
    assert result.backup_path and result.backup_path.is_file()
    assert result.saved_percent is not None and result.saved_percent >= 5


def test_real_svt_av1_ten_bit_extreme_mode(tmp_path: Path) -> None:
    toolchain = find_toolchain()
    if not toolchain.ready or "libsvtav1" not in toolchain.available_encoders:
        pytest.skip("FFmpeg/libsvtav1 不可用")
    source = tmp_path / "AV1 极致模式源.mp4"
    completed = subprocess.run(
        [
            str(toolchain.ffmpeg_path),
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1280x800:rate=60",
            "-t",
            "1",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-qp",
            "0",
            str(source),
        ],
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr.decode(errors="replace")
    media = probe_media(source, toolchain.ffprobe_path or "ffprobe")
    result = execute_and_replace(
        media,
        CompressionSettings(
            encoder="libsvtav1",
            quality=32,
            preset="12",
            extreme_size=True,
            min_saving_percent=0,
        ),
        ffmpeg_path=toolchain.ffmpeg_path or "ffmpeg",
        ffprobe_path=toolchain.ffprobe_path or "ffprobe",
    )
    assert result.status is JobStatus.SUCCESS, result.message
    assert result.output_path and result.output_path.is_file()
    output = probe_media(result.output_path, toolchain.ffprobe_path or "ffprobe")
    assert output.primary_video.pixel_format == "yuv420p10le"
    assert output.primary_video.frame_rate <= 30.01
    assert min(output.primary_video.width, output.primary_video.height) <= 720


def test_real_audio_extraction_and_track_merge_preserve_sources(tmp_path: Path) -> None:
    original_hash = file_hash(SAMPLE_PATH)
    source = _copy_sample(tmp_path, "音频工具 中文样片.mp4")
    source_hash = file_hash(source)
    toolchain = find_toolchain()
    if not toolchain.ready:
        pytest.skip("FFmpeg/FFprobe 不可用")
    source_media = probe_media(source, toolchain.ffprobe_path or "ffprobe")
    if not source_media.audio_streams:
        pytest.skip("测试样片没有音轨")

    extracted = execute_audio_extraction(
        source,
        AudioExtractionSettings(output_format="mp3", bitrate_kbps=128),
        ffmpeg_path=toolchain.ffmpeg_path or "ffmpeg",
        ffprobe_path=toolchain.ffprobe_path or "ffprobe",
    )
    assert extracted.status is JobStatus.SUCCESS, extracted.message
    assert extracted.output_path and extracted.output_path.is_file()
    assert file_hash(source) == source_hash

    merged = execute_audio_merge(
        source,
        [extracted.output_path],
        AudioMergeSettings(preserve_original_audio=True, container="auto"),
        ffmpeg_path=toolchain.ffmpeg_path or "ffmpeg",
        ffprobe_path=toolchain.ffprobe_path or "ffprobe",
    )
    assert merged.status is JobStatus.SUCCESS, merged.message
    assert merged.output_path and merged.output_path.is_file()
    output_media = probe_media(merged.output_path, toolchain.ffprobe_path or "ffprobe")
    assert len(output_media.audio_streams) == len(source_media.audio_streams) + 1
    assert abs(output_media.duration_s - source_media.duration_s) <= max(
        2.0, source_media.duration_s * 0.01
    )
    assert file_hash(source) == source_hash
    assert file_hash(SAMPLE_PATH) == original_hash
