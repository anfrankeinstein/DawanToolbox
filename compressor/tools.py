from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from .models import Toolchain


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ENCODER_ORDER = (
    "libx265",
    "libsvtav1",
    "libx264",
    "hevc_nvenc",
    "h264_nvenc",
)


def _executable_name(base: str) -> str:
    return f"{base}.exe" if os.name == "nt" else base


def _candidate_pair(directory: Path) -> tuple[Path, Path]:
    return directory / _executable_name("ffmpeg"), directory / _executable_name("ffprobe")


def _resolve_tools(user_path: str = "") -> tuple[Path | None, Path | None]:
    candidates: list[tuple[Path, Path]] = []
    if user_path:
        supplied = Path(user_path).expanduser()
        directory = supplied.parent if supplied.is_file() else supplied
        candidates.append(_candidate_pair(directory))
    candidates.append(_candidate_pair(PROJECT_ROOT / "tools" / "ffmpeg" / "bin"))
    for ffmpeg_candidate, ffprobe_candidate in candidates:
        if ffmpeg_candidate.is_file() and ffprobe_candidate.is_file():
            return ffmpeg_candidate.resolve(), ffprobe_candidate.resolve()

    ffmpeg_found = shutil.which("ffmpeg")
    ffprobe_found = shutil.which("ffprobe")
    return (
        Path(ffmpeg_found).resolve() if ffmpeg_found else None,
        Path(ffprobe_found).resolve() if ffprobe_found else None,
    )


def _version(executable: Path) -> str:
    completed = subprocess.run(
        [str(executable), "-version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        creationflags=CREATE_NO_WINDOW,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or f"{executable.name} 无法运行")
    return completed.stdout.splitlines()[0].strip() if completed.stdout else executable.name


def _compiled_encoders(ffmpeg_path: Path) -> set[str]:
    completed = subprocess.run(
        [str(ffmpeg_path), "-hide_banner", "-encoders"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        creationflags=CREATE_NO_WINDOW,
        check=False,
    )
    if completed.returncode != 0:
        return set()
    output = completed.stdout
    return {encoder for encoder in ENCODER_ORDER if encoder in output}


def _hardware_encoder_works(ffmpeg_path: Path, encoder: str) -> bool:
    command = [
        str(ffmpeg_path),
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=256x256:r=1:d=0.1",
        "-frames:v",
        "1",
        "-an",
        "-c:v",
        encoder,
        "-preset",
        "p1",
        "-f",
        "null",
        os.devnull,
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            timeout=15,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0


def find_toolchain(user_path: str = "") -> Toolchain:
    ffmpeg_path, ffprobe_path = _resolve_tools(user_path)
    if ffmpeg_path is None or ffprobe_path is None:
        return Toolchain(
            ffmpeg_path=ffmpeg_path,
            ffprobe_path=ffprobe_path,
            error="未找到 ffmpeg 和 ffprobe。请设置 FFmpeg bin 目录或加入系统 PATH。",
        )
    try:
        ffmpeg_version = _version(ffmpeg_path)
        ffprobe_version = _version(ffprobe_path)
        compiled = _compiled_encoders(ffmpeg_path)
        available: list[str] = []
        for encoder in ENCODER_ORDER:
            if encoder not in compiled:
                continue
            if encoder.endswith("_nvenc") and not _hardware_encoder_works(
                ffmpeg_path, encoder
            ):
                continue
            available.append(encoder)
        if not {"libx265", "libsvtav1", "libx264"}.intersection(available):
            return Toolchain(
                ffmpeg_path=ffmpeg_path,
                ffprobe_path=ffprobe_path,
                ffmpeg_version=ffmpeg_version,
                ffprobe_version=ffprobe_version,
                available_encoders=tuple(available),
                error="FFmpeg 缺少 libx264、libx265 或 libsvtav1 软件编码器。",
            )
        return Toolchain(
            ffmpeg_path=ffmpeg_path,
            ffprobe_path=ffprobe_path,
            ffmpeg_version=ffmpeg_version,
            ffprobe_version=ffprobe_version,
            available_encoders=tuple(available),
        )
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        return Toolchain(
            ffmpeg_path=ffmpeg_path,
            ffprobe_path=ffprobe_path,
            error=f"FFmpeg 依赖检查失败：{exc}",
        )
