from __future__ import annotations

from pathlib import Path

import pytest

from compressor.command_builder import (
    CommandBuildError,
    build_ffmpeg_command,
    plan_output,
)
from compressor.models import CompressionSettings, StreamInfo


def test_libx265_mp4_command_maps_all_streams_and_uses_crf(media_factory, tmp_path: Path) -> None:
    source = tmp_path / "中文 视频.mp4"
    source.write_bytes(b"source")
    media = media_factory(source)
    settings = CompressionSettings()
    plan = plan_output(media, settings, "fixed")
    command = build_ffmpeg_command(media, settings, plan.temp_path, output_plan=plan)
    assert command[0] == "ffmpeg"
    assert ["-map", "0:0"] == command[command.index("-map") : command.index("-map") + 2]
    assert "0:1" in command
    assert command[command.index("-c:v:0") + 1] == "libx265"
    assert command[command.index("-crf") + 1] == "26"
    assert "+faststart" in command
    assert "hvc1" in command
    assert str(source) in command


def test_nvenc_command_uses_cq_and_scaling(media_factory, tmp_path: Path) -> None:
    source = tmp_path / "source.mkv"
    source.write_bytes(b"source")
    media = media_factory(source, width=1920, height=1080)
    settings = CompressionSettings(
        encoder="hevc_nvenc", quality=28, preset="p5", max_dimension=1280
    )
    plan = plan_output(media, settings, "fixed")
    command = build_ffmpeg_command(media, settings, plan.temp_path, output_plan=plan)
    assert "-cq" in command and command[command.index("-cq") + 1] == "28"
    assert "-crf" not in command
    assert command[command.index("-filter:v:0") + 1] == "scale=1280:720"
    assert "-spatial_aq" in command and "-temporal_aq" in command


def test_svt_av1_preset_forces_ten_bit_output(media_factory, tmp_path: Path) -> None:
    source = tmp_path / "av1 source.mp4"
    source.write_bytes(b"source")
    media = media_factory(source)
    settings = CompressionSettings(encoder="libsvtav1", quality=32, preset="6")
    plan = plan_output(media, settings, "fixed")
    command = build_ffmpeg_command(media, settings, plan.temp_path, output_plan=plan)
    assert command[command.index("-c:v:0") + 1] == "libsvtav1"
    assert command[command.index("-crf") + 1] == "32"
    assert command[command.index("-preset") + 1] == "6"
    assert command[command.index("-pix_fmt") + 1] == "yuv420p10le"
    assert "-cq" not in command


@pytest.mark.parametrize(
    ("width", "height", "expected_scale"),
    ((1920, 1080, "scale=1280:720,fps=30"), (1080, 1920, "scale=720:1280,fps=30")),
)
def test_extreme_size_caps_short_edge_and_frame_rate(
    media_factory,
    tmp_path: Path,
    width: int,
    height: int,
    expected_scale: str,
) -> None:
    source = tmp_path / f"extreme-{width}x{height}.mkv"
    source.write_bytes(b"source")
    media = media_factory(source, width=width, height=height, fps=60)
    settings = CompressionSettings(extreme_size=True)
    plan = plan_output(media, settings, "fixed")
    command = build_ffmpeg_command(media, settings, plan.temp_path, output_plan=plan)
    assert command[command.index("-filter:v:0") + 1] == expected_scale


def test_extreme_size_never_upscales_or_adds_frames(media_factory, tmp_path: Path) -> None:
    source = tmp_path / "already-small.mp4"
    source.write_bytes(b"source")
    media = media_factory(source, width=1280, height=720, fps=24)
    settings = CompressionSettings(extreme_size=True)
    plan = plan_output(media, settings, "fixed")
    command = build_ffmpeg_command(media, settings, plan.temp_path, output_plan=plan)
    assert "-filter:v:0" not in command


def test_auto_switches_to_mkv_for_incompatible_subtitle(media_factory, tmp_path: Path) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")
    subtitle = StreamInfo(index=2, codec_type="subtitle", codec_name="subrip")
    media = media_factory(source, extra_streams=(subtitle,))
    plan = plan_output(media, CompressionSettings(), "fixed")
    assert plan.container == "mkv"
    assert plan.final_path.suffix == ".mkv"


def test_forced_mp4_blocks_incompatible_subtitle(media_factory, tmp_path: Path) -> None:
    source = tmp_path / "source.mkv"
    source.write_bytes(b"source")
    subtitle = StreamInfo(index=2, codec_type="subtitle", codec_name="ass")
    media = media_factory(source, extra_streams=(subtitle,))
    with pytest.raises(CommandBuildError, match="无法无损保留"):
        plan_output(media, CompressionSettings(container="mp4"))


def test_audio_auto_transcodes_incompatible_mp4_audio(media_factory, tmp_path: Path) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")
    opus = StreamInfo(index=2, codec_type="audio", codec_name="opus", bit_rate_bps=128000)
    media = media_factory(source, extra_streams=(opus,))
    plan = plan_output(media, CompressionSettings(), "fixed")
    command = build_ffmpeg_command(
        media, CompressionSettings(), plan.temp_path, output_plan=plan
    )
    assert plan.transcode_audio is True
    assert command[command.index("-c:a") + 1] == "aac"


def test_changed_container_never_overwrites_existing_target(media_factory, tmp_path: Path) -> None:
    source = tmp_path / "source.avi"
    source.write_bytes(b"source")
    (tmp_path / "source.mkv").write_bytes(b"existing")
    media = media_factory(source)
    with pytest.raises(CommandBuildError, match="拒绝覆盖"):
        plan_output(media, CompressionSettings())


def test_safe_manual_arguments_are_inserted_before_progress_and_output(
    media_factory, tmp_path: Path
) -> None:
    source = tmp_path / "manual args.mp4"
    source.write_bytes(b"source")
    media = media_factory(source)
    settings = CompressionSettings(manual_ffmpeg_args="-g 240 -tune film")
    plan = plan_output(media, settings, "fixed")
    command = build_ffmpeg_command(media, settings, plan.temp_path, output_plan=plan)
    assert command[command.index("-g") + 1] == "240"
    assert command[command.index("-tune") + 1] == "film"
    assert command.index("-g") < command.index("-progress")
    assert command[-1] == str(plan.temp_path)


@pytest.mark.parametrize("manual", ("-i evil.mp4", "-map 0", "-y", "out.mp4"))
def test_structural_manual_arguments_are_rejected(
    media_factory, tmp_path: Path, manual: str
) -> None:
    source = tmp_path / "blocked.mp4"
    source.write_bytes(b"source")
    media = media_factory(source)
    settings = CompressionSettings(manual_ffmpeg_args=manual)
    plan = plan_output(media, settings, "fixed")
    with pytest.raises(CommandBuildError, match="附加 FFmpeg 参数无效"):
        build_ffmpeg_command(media, settings, plan.temp_path, output_plan=plan)
