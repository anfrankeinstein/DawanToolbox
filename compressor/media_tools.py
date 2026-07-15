from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from .command_builder import (
    MP4_AUDIO_CODECS,
    MP4_SUBTITLE_CODECS,
    MP4_VIDEO_CODECS,
    command_for_display,
)
from .models import (
    AudioExtractionSettings,
    AudioMergeSettings,
    JobResult,
    JobStatus,
    MediaFileInfo,
    MediaInfo,
)
from .probe import ProbeCancelled, ProbeError, probe_file, probe_media
from .worker import _run_ffmpeg, _safe_unlink


ProgressCallback = Callable[[int], None]
LogCallback = Callable[[str], None]


class MediaToolError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class MediaToolOutputPlan:
    final_path: Path
    temp_path: Path
    container: str
    transcode_audio: bool = False


EXTRACTION_FORMATS = {
    "mp3": (".mp3", "libmp3lame"),
    "aac": (".m4a", "aac"),
    "flac": (".flac", "flac"),
    "wav": (".wav", "pcm_s16le"),
    "original": (".mka", "copy"),
}


def _output_directory(source: Path, configured: str) -> Path:
    directory = Path(configured) if configured.strip() else source.parent
    if not directory.is_dir():
        raise MediaToolError(f"输出目录不存在：{directory}")
    return directory


def _temporary_path(final_path: Path, token: str | None = None) -> Path:
    unique = token or uuid.uuid4().hex
    return final_path.parent / f".{final_path.stem}.processing-{unique}{final_path.suffix}"


def plan_audio_extraction(
    source: Path,
    settings: AudioExtractionSettings,
    token: str | None = None,
) -> MediaToolOutputPlan:
    if settings.output_format not in EXTRACTION_FORMATS:
        raise MediaToolError(f"不支持的音频格式：{settings.output_format}")
    if not 1 <= settings.track_number <= 99:
        raise MediaToolError("音轨编号必须在 1 到 99 之间。")
    if not 64 <= settings.bitrate_kbps <= 512:
        raise MediaToolError("音频码率必须在 64 到 512 kbps 之间。")
    source = Path(source)
    extension, _codec = EXTRACTION_FORMATS[settings.output_format]
    directory = _output_directory(source, settings.output_directory)
    final_path = directory / f"{source.stem}_音轨{settings.track_number}{extension}"
    if final_path.exists():
        raise MediaToolError(f"输出文件已存在，拒绝覆盖：{final_path}")
    temp_path = _temporary_path(final_path, token)
    if temp_path.exists():
        raise MediaToolError(f"临时输出路径已存在：{temp_path}")
    return MediaToolOutputPlan(final_path, temp_path, settings.output_format)


def build_audio_extraction_command(
    source: MediaFileInfo,
    settings: AudioExtractionSettings,
    temp_path: Path,
    ffmpeg_path: str | Path = "ffmpeg",
) -> list[str]:
    if len(source.audio_streams) < settings.track_number:
        raise MediaToolError(
            f"{source.path.name} 只有 {len(source.audio_streams)} 条音轨，"
            f"无法提取第 {settings.track_number} 条。"
        )
    if settings.output_format not in EXTRACTION_FORMATS:
        raise MediaToolError(f"不支持的音频格式：{settings.output_format}")
    extension, codec = EXTRACTION_FORMATS[settings.output_format]
    if Path(temp_path).suffix.lower() != extension:
        raise MediaToolError("临时文件扩展名与音频格式不一致。")
    command = [
        str(ffmpeg_path),
        "-hide_banner",
        "-loglevel",
        "warning",
        "-nostdin",
        "-n",
        "-i",
        str(source.path),
        "-map",
        f"0:a:{settings.track_number - 1}",
        "-map_metadata",
        "0",
        "-vn",
        "-c:a",
        codec,
    ]
    if settings.output_format in {"mp3", "aac"}:
        command.extend(["-b:a", f"{settings.bitrate_kbps}k"])
    command.extend(["-progress", "pipe:1", "-nostats", str(temp_path)])
    return command


def _source_mp4_issues(media: MediaInfo, preserve_original_audio: bool) -> list[str]:
    issues: list[str] = []
    for stream in media.streams:
        codec = stream.codec_name.lower()
        if stream.codec_type == "audio":
            if preserve_original_audio and codec not in MP4_AUDIO_CODECS:
                issues.append(f"音频流 {stream.index} ({codec})")
        elif stream.codec_type == "video":
            if not stream.attached_picture and codec not in MP4_VIDEO_CODECS:
                issues.append(f"视频流 {stream.index} ({codec})")
            elif stream.attached_picture and codec not in MP4_VIDEO_CODECS:
                issues.append(f"封面流 {stream.index} ({codec})")
        elif stream.codec_type == "subtitle":
            if codec not in MP4_SUBTITLE_CODECS:
                issues.append(f"字幕流 {stream.index} ({codec})")
        else:
            issues.append(f"{stream.codec_type} 流 {stream.index} ({codec})")
    return issues


def _choose_merge_container(
    video: MediaInfo,
    audio_inputs: Sequence[MediaFileInfo],
    settings: AudioMergeSettings,
) -> tuple[str, bool]:
    if settings.container not in {"auto", "mp4", "mkv"}:
        raise MediaToolError(f"不支持的输出容器：{settings.container}")
    source_issues = _source_mp4_issues(video, settings.preserve_original_audio)
    blocking_issues = [issue for issue in source_issues if not issue.startswith("音频流 ")]
    added_incompatible = any(
        info.audio_streams[0].codec_name.lower() not in MP4_AUDIO_CODECS
        for info in audio_inputs
        if info.audio_streams
    )
    source_audio_incompatible = any(
        issue.startswith("音频流 ") for issue in source_issues
    )
    if settings.container == "mkv":
        return "mkv", False
    if settings.container == "mp4":
        if blocking_issues:
            raise MediaToolError(
                "MP4 无法保留以下源流：" + "、".join(blocking_issues) + "。请选择 MKV。"
            )
        return "mp4", source_audio_incompatible or added_incompatible
    if source_issues or added_incompatible:
        return "mkv", False
    return "mp4", False


def plan_audio_merge(
    video: MediaInfo,
    audio_inputs: Sequence[MediaFileInfo],
    settings: AudioMergeSettings,
    token: str | None = None,
) -> MediaToolOutputPlan:
    if not audio_inputs:
        raise MediaToolError("请至少添加一个外部音频文件。")
    for info in audio_inputs:
        if not info.audio_streams:
            raise MediaToolError(f"未在文件中找到音轨：{info.path}")
    if not 64 <= settings.bitrate_kbps <= 512:
        raise MediaToolError("AAC 码率必须在 64 到 512 kbps 之间。")
    container, transcode = _choose_merge_container(video, audio_inputs, settings)
    directory = _output_directory(video.path, settings.output_directory)
    final_path = directory / f"{video.path.stem}_已合并.{container}"
    if final_path.exists():
        raise MediaToolError(f"输出文件已存在，拒绝覆盖：{final_path}")
    temp_path = _temporary_path(final_path, token)
    if temp_path.exists():
        raise MediaToolError(f"临时输出路径已存在：{temp_path}")
    return MediaToolOutputPlan(final_path, temp_path, container, transcode)


def build_audio_merge_command(
    video: MediaInfo,
    audio_inputs: Sequence[MediaFileInfo],
    settings: AudioMergeSettings,
    temp_path: Path,
    ffmpeg_path: str | Path = "ffmpeg",
    output_plan: MediaToolOutputPlan | None = None,
) -> list[str]:
    plan = output_plan or plan_audio_merge(video, audio_inputs, settings)
    if Path(temp_path).suffix.lower() != f".{plan.container}":
        raise MediaToolError("临时文件扩展名与输出容器不一致。")
    command = [
        str(ffmpeg_path),
        "-hide_banner",
        "-loglevel",
        "warning",
        "-nostdin",
        "-n",
        "-i",
        str(video.path),
    ]
    for info in audio_inputs:
        command.extend(["-i", str(info.path)])

    original_audio_count = 0
    for stream in video.streams:
        if stream.codec_type == "audio":
            if settings.preserve_original_audio:
                command.extend(["-map", f"0:{stream.index}"])
                original_audio_count += 1
        else:
            command.extend(["-map", f"0:{stream.index}"])
    for input_number in range(1, len(audio_inputs) + 1):
        command.extend(["-map", f"{input_number}:a:0"])

    command.extend(["-map_metadata", "0", "-map_chapters", "0", "-c", "copy"])
    if plan.transcode_audio:
        command.extend(["-c:a", "aac", "-b:a", f"{settings.bitrate_kbps}k"])
    language = settings.language.strip() or "und"
    for offset, info in enumerate(audio_inputs):
        output_index = original_audio_count + offset
        title = f"{settings.title_prefix}{info.path.stem}"
        command.extend(
            [
                f"-metadata:s:a:{output_index}",
                f"language={language}",
                f"-metadata:s:a:{output_index}",
                f"title={title}",
            ]
        )
    if plan.container == "mp4":
        command.extend(["-movflags", "+faststart"])
    command.extend(
        [
            "-t",
            f"{video.duration_s:.6f}",
            "-progress",
            "pipe:1",
            "-nostats",
            str(temp_path),
        ]
    )
    return command


def _failure(
    source: Path,
    status: JobStatus,
    message: str,
    command: Sequence[str] = (),
    log_tail: tuple[str, ...] = (),
) -> JobResult:
    return JobResult(
        source_path=source,
        status=status,
        message=message,
        command=tuple(command),
        log_tail=log_tail,
    )


def _run_and_publish(
    source: Path,
    plan: MediaToolOutputPlan,
    command: list[str],
    duration_s: float,
    ffprobe_path: str | Path,
    cancel_event: threading.Event,
    expected_video: bool,
    expected_audio_count: int,
    progress_callback: ProgressCallback | None,
    log_callback: LogCallback | None,
) -> JobResult:
    if log_callback:
        log_callback("执行命令：" + command_for_display(command))
    return_code, log_tail, cancelled = _run_ffmpeg(
        command, duration_s, cancel_event, progress_callback, log_callback
    )
    if cancelled or cancel_event.is_set():
        _safe_unlink(plan.temp_path)
        return _failure(source, JobStatus.CANCELLED, "任务已取消，源文件未改变", command, log_tail)
    if return_code != 0:
        _safe_unlink(plan.temp_path)
        return _failure(
            source, JobStatus.FAILED, f"FFmpeg 执行失败，退出码 {return_code}", command, log_tail
        )
    if not plan.temp_path.is_file() or plan.temp_path.stat().st_size <= 0:
        _safe_unlink(plan.temp_path)
        return _failure(source, JobStatus.FAILED, "FFmpeg 未生成有效输出文件", command, log_tail)
    output = probe_file(plan.temp_path, ffprobe_path, cancel_event)
    if expected_video and not output.video_streams:
        _safe_unlink(plan.temp_path)
        return _failure(source, JobStatus.FAILED, "输出验证失败：未找到视频流", command, log_tail)
    if len(output.audio_streams) < expected_audio_count:
        _safe_unlink(plan.temp_path)
        return _failure(
            source,
            JobStatus.FAILED,
            f"输出验证失败：预期 {expected_audio_count} 条音轨，实际 {len(output.audio_streams)} 条",
            command,
            log_tail,
        )
    if expected_video and abs(output.duration_s - duration_s) > max(2.0, duration_s * 0.01):
        _safe_unlink(plan.temp_path)
        return _failure(source, JobStatus.FAILED, "输出验证失败：时长与源视频不一致", command, log_tail)
    if cancel_event.is_set():
        _safe_unlink(plan.temp_path)
        return _failure(source, JobStatus.CANCELLED, "提交前取消，源文件未改变", command, log_tail)
    if plan.final_path.exists():
        _safe_unlink(plan.temp_path)
        return _failure(source, JobStatus.FAILED, f"输出文件已存在，拒绝覆盖：{plan.final_path}", command, log_tail)
    plan.temp_path.rename(plan.final_path)
    return JobResult(
        source_path=source,
        status=JobStatus.SUCCESS,
        message=f"处理成功：{plan.final_path.name}",
        output_path=plan.final_path,
        command=tuple(command),
        log_tail=log_tail,
    )


def execute_audio_extraction(
    source: Path,
    settings: AudioExtractionSettings,
    ffmpeg_path: str | Path = "ffmpeg",
    ffprobe_path: str | Path = "ffprobe",
    cancel_event: threading.Event | None = None,
    progress_callback: ProgressCallback | None = None,
    log_callback: LogCallback | None = None,
) -> JobResult:
    cancel_event = cancel_event or threading.Event()
    plan: MediaToolOutputPlan | None = None
    command: list[str] = []
    try:
        info = probe_file(source, ffprobe_path, cancel_event)
        plan = plan_audio_extraction(Path(source), settings)
        command = build_audio_extraction_command(info, settings, plan.temp_path, ffmpeg_path)
        return _run_and_publish(
            Path(source), plan, command, info.duration_s, ffprobe_path, cancel_event,
            False, 1, progress_callback, log_callback
        )
    except ProbeCancelled:
        if plan:
            _safe_unlink(plan.temp_path)
        return _failure(Path(source), JobStatus.CANCELLED, "任务已取消，源文件未改变", command)
    except (MediaToolError, ProbeError, OSError) as exc:
        if plan:
            _safe_unlink(plan.temp_path)
        return _failure(Path(source), JobStatus.FAILED, str(exc), command)


def execute_audio_merge(
    video_path: Path,
    audio_paths: Sequence[Path],
    settings: AudioMergeSettings,
    ffmpeg_path: str | Path = "ffmpeg",
    ffprobe_path: str | Path = "ffprobe",
    cancel_event: threading.Event | None = None,
    progress_callback: ProgressCallback | None = None,
    log_callback: LogCallback | None = None,
) -> JobResult:
    cancel_event = cancel_event or threading.Event()
    plan: MediaToolOutputPlan | None = None
    command: list[str] = []
    try:
        video = probe_media(video_path, ffprobe_path, cancel_event)
        audio_inputs = [probe_file(path, ffprobe_path, cancel_event) for path in audio_paths]
        plan = plan_audio_merge(video, audio_inputs, settings)
        command = build_audio_merge_command(
            video, audio_inputs, settings, plan.temp_path, ffmpeg_path, plan
        )
        expected = (len(video.audio_streams) if settings.preserve_original_audio else 0) + len(audio_inputs)
        return _run_and_publish(
            Path(video_path), plan, command, video.duration_s, ffprobe_path, cancel_event,
            True, expected, progress_callback, log_callback
        )
    except ProbeCancelled:
        if plan:
            _safe_unlink(plan.temp_path)
        return _failure(Path(video_path), JobStatus.CANCELLED, "任务已取消，源文件未改变", command)
    except (MediaToolError, ProbeError, OSError) as exc:
        if plan:
            _safe_unlink(plan.temp_path)
        return _failure(Path(video_path), JobStatus.FAILED, str(exc), command)
