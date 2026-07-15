from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from compressor.models import MediaInfo, StreamInfo


@pytest.fixture
def media_factory():
    def factory(
        path: Path,
        *,
        width: int = 1920,
        height: int = 1080,
        fps: float = 30.0,
        codec: str = "h264",
        bitrate: int | None = 7_000_000,
        size: int = 20_000_000,
        duration: float = 20.0,
        pixel_format: str = "yuv420p",
        color_transfer: str = "bt709",
        extra_streams: tuple[StreamInfo, ...] = (),
    ) -> MediaInfo:
        video = StreamInfo(
            index=0,
            codec_type="video",
            codec_name=codec,
            width=width,
            height=height,
            frame_rate=fps,
            duration_s=duration,
            bit_rate_bps=bitrate,
            pixel_format=pixel_format,
            color_transfer=color_transfer,
            default=True,
        )
        audio = StreamInfo(
            index=1,
            codec_type="audio",
            codec_name="aac",
            duration_s=duration,
            bit_rate_bps=128_000,
        )
        return MediaInfo(
            path=path,
            format_name="mov,mp4,m4a,3gp,3g2,mj2",
            duration_s=duration,
            size_bytes=size,
            format_bit_rate_bps=(bitrate or 0) + 128_000,
            streams=(video, audio, *extra_streams),
            primary_video_index=0,
            video_bit_rate_bps=bitrate,
            bit_rate_estimated=False,
        )

    return factory
