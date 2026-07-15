from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .models import MediaFileInfo, MediaInfo, StreamInfo
from .tools import CREATE_NO_WINDOW


SUPPORTED_VIDEO_EXTENSIONS = {
    ".mp4",
    ".mkv",
    ".mov",
    ".m4v",
    ".avi",
    ".wmv",
    ".flv",
    ".webm",
    ".ts",
    ".mts",
    ".m2ts",
}


class ProbeError(RuntimeError):
    pass


class ProbeCancelled(ProbeError):
    pass


def _float(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if number >= 0 else default


def _int(value: Any, default: int = 0) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number >= 0 else default


def parse_fraction(value: Any) -> float:
    if not isinstance(value, str) or not value or value in {"0/0", "N/A"}:
        return 0.0
    try:
        if "/" in value:
            numerator, denominator = value.split("/", 1)
            denominator_number = float(denominator)
            return float(numerator) / denominator_number if denominator_number else 0.0
        return float(value)
    except (TypeError, ValueError, ZeroDivisionError):
        return 0.0


def scan_video_files(directory: Path) -> list[Path]:
    directory = Path(directory)
    if not directory.is_dir():
        raise NotADirectoryError(f"目录不存在：{directory}")
    files = [
        path
        for path in directory.iterdir()
        if path.is_file()
        and path.suffix.lower() in SUPPORTED_VIDEO_EXTENSIONS
        and ".compressing-" not in path.name.lower()
    ]
    return sorted(files, key=lambda path: path.name.casefold())


def _stream_from_dict(raw: dict[str, Any]) -> StreamInfo:
    disposition = raw.get("disposition")
    if not isinstance(disposition, dict):
        disposition = {}
    tags = raw.get("tags")
    if not isinstance(tags, dict):
        tags = {}
    bit_rate = _int(raw.get("bit_rate"))
    frame_rate = parse_fraction(raw.get("avg_frame_rate")) or parse_fraction(
        raw.get("r_frame_rate")
    )
    return StreamInfo(
        index=_int(raw.get("index")),
        codec_type=str(raw.get("codec_type") or "unknown"),
        codec_name=str(raw.get("codec_name") or "unknown"),
        profile=str(raw.get("profile") or ""),
        width=_int(raw.get("width")),
        height=_int(raw.get("height")),
        pixel_format=str(raw.get("pix_fmt") or ""),
        frame_rate=frame_rate,
        duration_s=_float(raw.get("duration")),
        bit_rate_bps=bit_rate or None,
        color_space=str(raw.get("color_space") or ""),
        color_transfer=str(raw.get("color_transfer") or ""),
        color_primaries=str(raw.get("color_primaries") or ""),
        default=bool(_int(disposition.get("default"))),
        attached_picture=bool(_int(disposition.get("attached_pic"))),
        language=str(tags.get("language") or ""),
        title=str(tags.get("title") or ""),
    )


def parse_probe_data(data: dict[str, Any], path: Path) -> MediaInfo:
    file_info = parse_file_probe_data(data, path)
    streams = file_info.streams
    video_streams = [
        stream
        for stream in streams
        if stream.codec_type == "video" and not stream.attached_picture
    ]
    if not video_streams:
        raise ProbeError("未找到可压缩的视频流")
    primary = next((stream for stream in video_streams if stream.default), video_streams[0])

    raw_format = data.get("format") if isinstance(data.get("format"), dict) else {}
    duration = file_info.duration_s or primary.duration_s
    size = file_info.size_bytes
    format_bitrate = _int(raw_format.get("bit_rate")) or None

    video_bitrate = primary.bit_rate_bps
    estimated = False
    if video_bitrate is None and duration > 0 and size > 0:
        calculated_total = int(size * 8 / duration)
        known_audio = sum(
            stream.bit_rate_bps or 0
            for stream in streams
            if stream.codec_type == "audio"
        )
        fallback = calculated_total - known_audio
        if fallback > 0:
            video_bitrate = fallback
            estimated = True

    return MediaInfo(
        path=Path(path),
        format_name=str(raw_format.get("format_name") or ""),
        duration_s=duration,
        size_bytes=size,
        format_bit_rate_bps=format_bitrate,
        streams=streams,
        primary_video_index=primary.index,
        video_bit_rate_bps=video_bitrate,
        bit_rate_estimated=estimated,
    )


def parse_file_probe_data(data: dict[str, Any], path: Path) -> MediaFileInfo:
    raw_streams = data.get("streams")
    if not isinstance(raw_streams, list):
        raw_streams = []
    streams = tuple(
        _stream_from_dict(raw) for raw in raw_streams if isinstance(raw, dict)
    )
    raw_format = data.get("format")
    if not isinstance(raw_format, dict):
        raw_format = {}
    duration = _float(raw_format.get("duration")) or max(
        (stream.duration_s for stream in streams), default=0.0
    )
    size = _int(raw_format.get("size"))
    try:
        actual_size = Path(path).stat().st_size
    except OSError:
        actual_size = 0
    return MediaFileInfo(
        path=Path(path),
        format_name=str(raw_format.get("format_name") or ""),
        duration_s=duration,
        size_bytes=size or actual_size,
        streams=streams,
    )


def _communicate_with_cancel(
    process: subprocess.Popen[str],
    cancel_event: threading.Event | None,
    timeout_s: float,
) -> tuple[str, str]:
    deadline = time.monotonic() + timeout_s
    while True:
        if cancel_event is not None and cancel_event.is_set():
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
            raise ProbeCancelled("探测已取消")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            process.kill()
            process.wait()
            raise ProbeError("FFprobe 探测超时")
        try:
            return process.communicate(timeout=min(0.1, remaining))
        except subprocess.TimeoutExpired:
            continue


def probe_file(
    path: Path,
    ffprobe_path: str | Path = "ffprobe",
    cancel_event: threading.Event | None = None,
    timeout_s: float = 60.0,
) -> MediaFileInfo:
    path = Path(path)
    command = [
        str(ffprobe_path),
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        str(path),
    ]
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        stdout, stderr = _communicate_with_cancel(process, cancel_event, timeout_s)
    except ProbeCancelled:
        raise
    except OSError as exc:
        raise ProbeError(f"无法启动 FFprobe：{exc}") from exc
    if process.returncode != 0:
        reason = stderr.strip().splitlines()[-1] if stderr.strip() else "未知错误"
        raise ProbeError(f"FFprobe 失败：{reason}")
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise ProbeError("FFprobe 返回了无效 JSON") from exc
    if not isinstance(data, dict):
        raise ProbeError("FFprobe 返回结构无效")
    return parse_file_probe_data(data, path)


def probe_media(
    path: Path,
    ffprobe_path: str | Path = "ffprobe",
    cancel_event: threading.Event | None = None,
    timeout_s: float = 60.0,
) -> MediaInfo:
    path = Path(path)
    command = [
        str(ffprobe_path),
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        str(path),
    ]
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        stdout, stderr = _communicate_with_cancel(process, cancel_event, timeout_s)
    except ProbeCancelled:
        raise
    except OSError as exc:
        raise ProbeError(f"无法启动 FFprobe：{exc}") from exc
    if process.returncode != 0:
        reason = stderr.strip().splitlines()[-1] if stderr.strip() else "未知错误"
        raise ProbeError(f"FFprobe 失败：{reason}")
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise ProbeError("FFprobe 返回了无效 JSON") from exc
    if not isinstance(data, dict):
        raise ProbeError("FFprobe 返回结构无效")
    return parse_probe_data(data, path)
