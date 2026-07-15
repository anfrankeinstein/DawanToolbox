from __future__ import annotations

from pathlib import Path

import pytest

from compressor.probe import ProbeError, parse_probe_data, scan_video_files


def test_scan_video_files_is_non_recursive_and_case_insensitive(tmp_path: Path) -> None:
    (tmp_path / "A.MP4").write_bytes(b"video")
    (tmp_path / "b.mkv").write_bytes(b"video")
    (tmp_path / "note.txt").write_text("x", encoding="utf-8")
    (tmp_path / ".skip.compressing-abc.mp4").write_bytes(b"temp")
    child = tmp_path / "child"
    child.mkdir()
    (child / "hidden.mp4").write_bytes(b"video")

    assert [path.name for path in scan_video_files(tmp_path)] == ["A.MP4", "b.mkv"]


def test_parse_probe_selects_default_non_cover_video_and_stream_bitrate(tmp_path: Path) -> None:
    path = tmp_path / "中文 视频.mp4"
    path.write_bytes(b"x" * 100)
    data = {
        "format": {"duration": "10", "size": "100", "bit_rate": "80"},
        "streams": [
            {
                "index": 0,
                "codec_type": "video",
                "codec_name": "mjpeg",
                "disposition": {"attached_pic": 1},
            },
            {
                "index": 2,
                "codec_type": "video",
                "codec_name": "h264",
                "width": 1920,
                "height": 1080,
                "avg_frame_rate": "30000/1001",
                "bit_rate": "5000000",
                "disposition": {"default": 1},
            },
        ],
    }
    media = parse_probe_data(data, path)
    assert media.primary_video_index == 2
    assert media.primary_video.frame_rate == pytest.approx(29.970, rel=1e-3)
    assert media.video_bit_rate_bps == 5_000_000
    assert media.bit_rate_estimated is False


def test_parse_probe_falls_back_to_size_minus_audio(tmp_path: Path) -> None:
    path = tmp_path / "fallback.mp4"
    path.write_bytes(b"x" * 1_000_000)
    data = {
        "format": {"duration": "10", "size": "1000000"},
        "streams": [
            {
                "index": 0,
                "codec_type": "video",
                "codec_name": "h264",
                "width": 1280,
                "height": 720,
                "avg_frame_rate": "30/1",
            },
            {
                "index": 1,
                "codec_type": "audio",
                "codec_name": "aac",
                "bit_rate": "128000",
            },
        ],
    }
    media = parse_probe_data(data, path)
    assert media.video_bit_rate_bps == 672_000
    assert media.bit_rate_estimated is True


def test_parse_probe_rejects_audio_only(tmp_path: Path) -> None:
    with pytest.raises(ProbeError, match="视频流"):
        parse_probe_data(
            {"streams": [{"index": 0, "codec_type": "audio", "codec_name": "aac"}]},
            tmp_path / "audio.mp4",
        )
