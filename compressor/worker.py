from __future__ import annotations

import os
import queue
import subprocess
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Callable

from .command_builder import (
    CommandBuildError,
    build_ffmpeg_command,
    command_for_display,
    plan_output,
)
from .models import CompressionSettings, JobResult, JobStatus, MediaInfo
from .probe import ProbeCancelled, ProbeError, probe_media
from .tools import CREATE_NO_WINDOW


ProgressCallback = Callable[[int], None]
LogCallback = Callable[[str], None]


class ReplacementError(RuntimeError):
    pass


class ManualRecoveryRequired(ReplacementError):
    def __init__(self, message: str, backup_path: Path, temp_path: Path) -> None:
        super().__init__(message)
        self.backup_path = backup_path
        self.temp_path = temp_path


def _unique_backup_path(source: Path, backup_directory: Path) -> Path:
    direct = backup_directory / source.name
    if not direct.exists():
        return direct
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    for counter in range(1, 10_000):
        candidate = backup_directory / (
            f"{source.stem}_{timestamp}_{counter}{source.suffix}"
        )
        if not candidate.exists():
            return candidate
    raise ReplacementError("无法为原文件生成不冲突的备份名称")


def commit_replacement(source: Path, temp: Path, final: Path) -> Path:
    source = Path(source)
    temp = Path(temp)
    final = Path(final)
    if not source.is_file():
        raise ReplacementError(f"原文件不存在：{source}")
    if not temp.is_file():
        raise ReplacementError(f"临时输出不存在：{temp}")
    if final != source and final.exists():
        raise ReplacementError(f"输出文件已存在，拒绝覆盖：{final}")

    backup_directory = source.parent / "待删除"
    created_backup_directory = not backup_directory.exists()
    backup_directory.mkdir(exist_ok=True)
    backup = _unique_backup_path(source, backup_directory)
    try:
        source.rename(backup)
    except OSError as exc:
        if created_backup_directory:
            try:
                backup_directory.rmdir()
            except OSError:
                pass
        raise ReplacementError(f"无法移动原文件到待删除目录：{exc}") from exc

    try:
        if final.exists():
            raise FileExistsError(f"输出文件在提交时出现冲突：{final}")
        temp.rename(final)
    except OSError as exc:
        try:
            if source.exists():
                raise FileExistsError(f"原路径已被其他文件占用：{source}")
            backup.rename(source)
            if created_backup_directory:
                try:
                    backup_directory.rmdir()
                except OSError:
                    pass
        except OSError as rollback_exc:
            raise ManualRecoveryRequired(
                "最终文件就位失败，且原文件自动回滚失败。"
                f"原件位于 {backup}，临时输出位于 {temp}。"
                f"提交错误：{exc}；回滚错误：{rollback_exc}",
                backup,
                temp,
            ) from rollback_exc
        raise ReplacementError(f"最终文件就位失败，原文件已回滚：{exc}") from exc
    return backup


def _parse_time_value(value: str) -> float | None:
    try:
        hours, minutes, seconds = value.split(":", 2)
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    except (TypeError, ValueError):
        return None


def _progress_seconds(key: str, value: str) -> float | None:
    try:
        if key == "out_time_us":
            return int(value) / 1_000_000
        if key == "out_time_ms":
            return int(value) / 1_000_000
        if key == "out_time":
            return _parse_time_value(value)
    except ValueError:
        return None
    return None


def _stop_process(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=3)


def _run_ffmpeg(
    command: list[str],
    duration_s: float,
    cancel_event: threading.Event,
    progress_callback: ProgressCallback | None,
    log_callback: LogCallback | None,
) -> tuple[int, tuple[str, ...], bool]:
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        creationflags=CREATE_NO_WINDOW,
    )
    output_queue: queue.Queue[str | None] = queue.Queue()

    def reader() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            output_queue.put(line.rstrip("\r\n"))
        output_queue.put(None)

    reader_thread = threading.Thread(target=reader, daemon=True)
    reader_thread.start()
    log_tail: deque[str] = deque(maxlen=80)
    cancelled = False
    reader_finished = False
    last_percent = -1

    while not reader_finished or process.poll() is None:
        if cancel_event.is_set() and process.poll() is None:
            cancelled = True
            _stop_process(process)
        try:
            line = output_queue.get(timeout=0.1)
        except queue.Empty:
            continue
        if line is None:
            reader_finished = True
            continue
        key, separator, value = line.partition("=")
        progress_seconds = _progress_seconds(key, value) if separator else None
        if progress_seconds is not None and duration_s > 0:
            percent = max(0, min(100, int(progress_seconds / duration_s * 100)))
            if percent != last_percent:
                last_percent = percent
                if progress_callback:
                    progress_callback(percent)
            continue
        if key == "progress" and separator:
            if value == "end" and progress_callback:
                progress_callback(100)
            continue
        if line:
            log_tail.append(line)
            if log_callback:
                log_callback(line)

    reader_thread.join(timeout=1)
    return process.wait(), tuple(log_tail), cancelled


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _failure_result(
    media: MediaInfo,
    status: JobStatus,
    message: str,
    command: list[str] | tuple[str, ...] = (),
    log_tail: tuple[str, ...] = (),
    **details: object,
) -> JobResult:
    return JobResult(
        source_path=media.path,
        status=status,
        message=message,
        command=tuple(command),
        log_tail=log_tail,
        details=dict(details),
    )


def execute_and_replace(
    media: MediaInfo,
    settings: CompressionSettings,
    ffmpeg_path: str | Path = "ffmpeg",
    ffprobe_path: str | Path = "ffprobe",
    cancel_event: threading.Event | None = None,
    progress_callback: ProgressCallback | None = None,
    log_callback: LogCallback | None = None,
) -> JobResult:
    cancel_event = cancel_event or threading.Event()
    output_plan = None
    command: list[str] = []
    log_tail: tuple[str, ...] = ()
    try:
        output_plan = plan_output(media, settings)
        command = build_ffmpeg_command(
            media,
            settings,
            output_plan.temp_path,
            ffmpeg_path=ffmpeg_path,
            output_plan=output_plan,
        )
        if log_callback:
            log_callback("执行命令：" + command_for_display(command))
        if cancel_event.is_set():
            return _failure_result(media, JobStatus.CANCELLED, "任务在启动前已取消", command)
        return_code, log_tail, cancelled = _run_ffmpeg(
            command,
            media.duration_s,
            cancel_event,
            progress_callback,
            log_callback,
        )
        if cancelled or cancel_event.is_set():
            _safe_unlink(output_plan.temp_path)
            return _failure_result(
                media, JobStatus.CANCELLED, "压缩已取消，原文件未改变", command, log_tail
            )
        if return_code != 0:
            _safe_unlink(output_plan.temp_path)
            return _failure_result(
                media,
                JobStatus.FAILED,
                f"FFmpeg 压缩失败，退出码 {return_code}",
                command,
                log_tail,
            )
        if not output_plan.temp_path.is_file() or output_plan.temp_path.stat().st_size <= 0:
            _safe_unlink(output_plan.temp_path)
            return _failure_result(
                media, JobStatus.FAILED, "FFmpeg 未生成有效输出文件", command, log_tail
            )

        if cancel_event.is_set():
            _safe_unlink(output_plan.temp_path)
            return _failure_result(
                media, JobStatus.CANCELLED, "验证前取消，原文件未改变", command, log_tail
            )
        output_media = probe_media(
            output_plan.temp_path,
            ffprobe_path=ffprobe_path,
            cancel_event=cancel_event,
        )
        duration_tolerance = max(2.0, media.duration_s * 0.01)
        if abs(output_media.duration_s - media.duration_s) > duration_tolerance:
            _safe_unlink(output_plan.temp_path)
            return _failure_result(
                media,
                JobStatus.FAILED,
                "输出时长验证失败，原文件未改变",
                command,
                log_tail,
                source_duration=media.duration_s,
                output_duration=output_media.duration_s,
            )
        saved_percent = (1 - output_media.size_bytes / media.size_bytes) * 100
        if saved_percent < settings.min_saving_percent:
            _safe_unlink(output_plan.temp_path)
            return JobResult(
                source_path=media.path,
                status=JobStatus.NOT_REPLACED,
                message=(
                    f"仅节省 {saved_percent:.1f}%，低于设置的 "
                    f"{settings.min_saving_percent:.1f}%，原文件未改变"
                ),
                saved_percent=saved_percent,
                command=tuple(command),
                log_tail=log_tail,
            )
        if cancel_event.is_set():
            _safe_unlink(output_plan.temp_path)
            return _failure_result(
                media, JobStatus.CANCELLED, "提交前取消，原文件未改变", command, log_tail
            )

        backup_path = commit_replacement(
            media.path, output_plan.temp_path, output_plan.final_path
        )
        return JobResult(
            source_path=media.path,
            status=JobStatus.SUCCESS,
            message=f"压缩成功，节省 {saved_percent:.1f}%",
            output_path=output_plan.final_path,
            backup_path=backup_path,
            saved_percent=saved_percent,
            command=tuple(command),
            log_tail=log_tail,
        )
    except ManualRecoveryRequired as exc:
        return JobResult(
            source_path=media.path,
            status=JobStatus.MANUAL_RECOVERY,
            message=str(exc),
            backup_path=exc.backup_path,
            command=tuple(command),
            log_tail=log_tail,
            details={"temp_path": str(exc.temp_path)},
        )
    except ProbeCancelled:
        if output_plan:
            _safe_unlink(output_plan.temp_path)
        return _failure_result(
            media, JobStatus.CANCELLED, "验证已取消，原文件未改变", command, log_tail
        )
    except (CommandBuildError, ReplacementError, ProbeError, OSError) as exc:
        if output_plan and media.path.exists():
            _safe_unlink(output_plan.temp_path)
        return _failure_result(media, JobStatus.FAILED, str(exc), command, log_tail)
