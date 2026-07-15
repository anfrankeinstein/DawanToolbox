from __future__ import annotations

import threading
from pathlib import Path

import pytest

import compressor.media_tools as media_tools
from compressor.media_tools import (
    MediaToolError,
    build_audio_extraction_command,
    build_audio_merge_command,
    execute_audio_extraction,
    plan_audio_extraction,
    plan_audio_merge,
)
from compressor.models import (
    AudioExtractionSettings,
    AudioMergeSettings,
    JobStatus,
    MediaFileInfo,
    StreamInfo,
)


def audio_info(path: Path, codec: str = "aac", index: int = 0) -> MediaFileInfo:
    return MediaFileInfo(
        path=path,
        format_name="matroska",
        duration_s=20,
        size_bytes=1000,
        streams=(StreamInfo(index=index, codec_type="audio", codec_name=codec),),
    )


@pytest.mark.parametrize(
    ("output_format", "extension", "codec"),
    [
        ("mp3", ".mp3", "libmp3lame"),
        ("aac", ".m4a", "aac"),
        ("flac", ".flac", "flac"),
        ("wav", ".wav", "pcm_s16le"),
        ("original", ".mka", "copy"),
    ],
)
def test_extraction_format_mapping(
    tmp_path: Path, output_format: str, extension: str, codec: str
) -> None:
    source = tmp_path / "中文 视频.mp4"
    source.write_bytes(b"source")
    settings = AudioExtractionSettings(output_format=output_format, bitrate_kbps=192)
    plan = plan_audio_extraction(source, settings, "token")
    command = build_audio_extraction_command(
        audio_info(source, index=3), settings, plan.temp_path, "ffmpeg.exe"
    )
    assert plan.final_path.name == f"中文 视频_音轨1{extension}"
    assert command[command.index("-c:a") + 1] == codec
    assert command[command.index("-map") + 1] == "0:a:0"
    assert command[-1] == str(plan.temp_path)


def test_extraction_selects_requested_audio_track(tmp_path: Path) -> None:
    source = tmp_path / "video.mp4"
    source.write_bytes(b"source")
    info = MediaFileInfo(
        source,
        "mp4",
        10,
        6,
        (
            StreamInfo(index=1, codec_type="audio", codec_name="aac"),
            StreamInfo(index=4, codec_type="audio", codec_name="aac"),
        ),
    )
    settings = AudioExtractionSettings(track_number=2)
    plan = plan_audio_extraction(source, settings, "track")
    command = build_audio_extraction_command(info, settings, plan.temp_path)
    assert command[command.index("-map") + 1] == "0:a:1"


def test_extraction_rejects_missing_track_and_existing_output(tmp_path: Path) -> None:
    source = tmp_path / "video.mp4"
    source.write_bytes(b"source")
    settings = AudioExtractionSettings(track_number=2)
    plan = plan_audio_extraction(source, settings, "missing")
    with pytest.raises(MediaToolError, match="只有 1 条音轨"):
        build_audio_extraction_command(audio_info(source), settings, plan.temp_path)
    (tmp_path / "video_音轨2.mp3").write_bytes(b"occupied")
    with pytest.raises(MediaToolError, match="拒绝覆盖"):
        plan_audio_extraction(source, settings)


def test_merge_maps_source_and_appends_audio(tmp_path: Path, media_factory) -> None:
    video_path = tmp_path / "source.mp4"
    video_path.write_bytes(b"video")
    first = tmp_path / "解说.wav"
    second = tmp_path / "音乐.m4a"
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    video = media_factory(video_path)
    inputs = [audio_info(first, "pcm_s16le"), audio_info(second, "aac")]
    settings = AudioMergeSettings(container="mkv", title_prefix="外部-")
    plan = plan_audio_merge(video, inputs, settings, "merge")
    command = build_audio_merge_command(video, inputs, settings, plan.temp_path, output_plan=plan)
    maps = [command[index + 1] for index, value in enumerate(command) if value == "-map"]
    assert maps == ["0:0", "0:1", "1:a:0", "2:a:0"]
    assert command.count("-i") == 3
    assert "title=外部-解说" in command
    assert plan.final_path.name == "source_已合并.mkv"


def test_merge_auto_uses_mkv_for_incompatible_audio_and_mp4_converts(
    tmp_path: Path, media_factory
) -> None:
    video_path = tmp_path / "source.mp4"
    audio_path = tmp_path / "audio.flac"
    video_path.write_bytes(b"video")
    audio_path.write_bytes(b"audio")
    video = media_factory(video_path)
    inputs = [audio_info(audio_path, "flac")]
    auto_plan = plan_audio_merge(video, inputs, AudioMergeSettings(), "auto")
    assert auto_plan.container == "mkv"
    explicit = AudioMergeSettings(container="mp4", bitrate_kbps=224)
    mp4_plan = plan_audio_merge(video, inputs, explicit, "mp4")
    command = build_audio_merge_command(video, inputs, explicit, mp4_plan.temp_path, output_plan=mp4_plan)
    assert mp4_plan.container == "mp4"
    assert mp4_plan.transcode_audio
    assert command[command.index("-c:a") + 1] == "aac"
    assert command[command.index("-b:a") + 1] == "224k"


def test_merge_can_drop_original_audio(tmp_path: Path, media_factory) -> None:
    video_path = tmp_path / "source.mp4"
    audio_path = tmp_path / "new.m4a"
    video_path.write_bytes(b"video")
    audio_path.write_bytes(b"audio")
    video = media_factory(video_path)
    inputs = [audio_info(audio_path)]
    settings = AudioMergeSettings(preserve_original_audio=False)
    plan = plan_audio_merge(video, inputs, settings, "drop")
    command = build_audio_merge_command(video, inputs, settings, plan.temp_path, output_plan=plan)
    maps = [command[index + 1] for index, value in enumerate(command) if value == "-map"]
    assert maps == ["0:0", "1:a:0"]


def test_cancelled_extraction_cleans_temp_and_keeps_source(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"unchanged")
    settings = AudioExtractionSettings()
    planned = plan_audio_extraction(source, settings, "fixed")
    monkeypatch.setattr(media_tools, "plan_audio_extraction", lambda *_args: planned)
    monkeypatch.setattr(media_tools, "probe_file", lambda *_args: audio_info(source))

    def fake_run(command, duration, cancel, progress, log):
        planned.temp_path.write_bytes(b"partial")
        return 255, (), True

    monkeypatch.setattr(media_tools, "_run_ffmpeg", fake_run)
    result = execute_audio_extraction(source, settings, cancel_event=threading.Event())
    assert result.status is JobStatus.CANCELLED
    assert source.read_bytes() == b"unchanged"
    assert not planned.temp_path.exists()
    assert not planned.final_path.exists()
