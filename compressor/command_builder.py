from __future__ import annotations

import subprocess
import uuid
from pathlib import Path

from .models import CompressionSettings, MediaInfo, OutputPlan
from .presets import PresetCatalogError, load_preset_catalog, parse_manual_arguments


X26X_ENCODERS = {"libx264", "libx265"}
SVT_AV1_ENCODERS = {"libsvtav1"}
SOFTWARE_ENCODERS = X26X_ENCODERS | SVT_AV1_ENCODERS
HARDWARE_ENCODERS = {"h264_nvenc", "hevc_nvenc"}
SUPPORTED_ENCODERS = SOFTWARE_ENCODERS | HARDWARE_ENCODERS
MP4_VIDEO_CODECS = {"h264", "hevc", "av1", "mpeg4", "mjpeg"}
MP4_AUDIO_CODECS = {"aac", "mp3", "ac3", "eac3", "alac"}
MP4_SUBTITLE_CODECS = {"mov_text"}
MP4_SOURCE_EXTENSIONS = {".mp4", ".m4v", ".mov"}


class CommandBuildError(ValueError):
    pass


def _validated_manual_arguments(settings: CompressionSettings) -> tuple[str, ...]:
    try:
        return parse_manual_arguments(settings.manual_ffmpeg_args)
    except PresetCatalogError as exc:
        raise CommandBuildError(f"附加 FFmpeg 参数无效：{exc}") from exc


def _mp4_incompatibilities(media: MediaInfo) -> list[str]:
    issues: list[str] = []
    for stream in media.streams:
        codec = stream.codec_name.lower()
        if stream.index == media.primary_video_index:
            continue
        if stream.codec_type == "video" and codec not in MP4_VIDEO_CODECS:
            issues.append(f"视频流 {stream.index} ({codec})")
        elif stream.codec_type == "subtitle" and codec not in MP4_SUBTITLE_CODECS:
            issues.append(f"字幕流 {stream.index} ({codec})")
        elif stream.codec_type not in {"video", "audio", "subtitle"}:
            issues.append(f"{stream.codec_type} 流 {stream.index} ({codec})")
    return issues


def _choose_container(media: MediaInfo, settings: CompressionSettings) -> str:
    requested = settings.container
    source_extension = media.path.suffix.lower()
    if requested not in {"auto", "keep", "mp4", "mkv"}:
        raise CommandBuildError(f"不支持的输出容器：{requested}")
    if requested == "mkv":
        return "mkv"
    if requested == "mp4":
        issues = _mp4_incompatibilities(media)
        if issues:
            raise CommandBuildError(
                "MP4 无法无损保留以下流：" + "、".join(issues) + "。请选择自动或 MKV。"
            )
        return "mp4"
    if requested == "keep":
        if source_extension in MP4_SOURCE_EXTENSIONS:
            issues = _mp4_incompatibilities(media)
            if issues:
                raise CommandBuildError(
                    "原容器无法安全保留全部媒体流，请改用自动或 MKV。"
                )
            return "mp4"
        if source_extension == ".mkv":
            return "mkv"
        raise CommandBuildError("保持原容器目前仅支持 MP4/M4V/MOV 和 MKV。")

    if source_extension in MP4_SOURCE_EXTENSIONS and not _mp4_incompatibilities(media):
        return "mp4"
    return "mkv"


def _audio_should_transcode(
    media: MediaInfo, settings: CompressionSettings, container: str
) -> bool:
    if settings.audio_mode == "aac":
        return True
    incompatible = container == "mp4" and any(
        stream.codec_name.lower() not in MP4_AUDIO_CODECS
        for stream in media.audio_streams
    )
    if settings.audio_mode == "copy":
        if incompatible:
            raise CommandBuildError("所选音频编码与 MP4 不兼容，不能使用音频复制。")
        return False
    if settings.audio_mode != "auto":
        raise CommandBuildError(f"不支持的音频模式：{settings.audio_mode}")
    return incompatible


def _target_extension(media: MediaInfo, settings: CompressionSettings, container: str) -> str:
    if settings.container == "keep":
        return media.path.suffix.lower()
    return f".{container}"


def plan_output(
    media: MediaInfo,
    settings: CompressionSettings,
    unique_token: str | None = None,
) -> OutputPlan:
    container = _choose_container(media, settings)
    transcode_audio = _audio_should_transcode(media, settings, container)
    extension = _target_extension(media, settings, container)
    final_path = (
        media.path
        if extension == media.path.suffix.lower()
        else media.path.with_suffix(extension)
    )
    if final_path != media.path and final_path.exists():
        raise CommandBuildError(f"输出文件已存在，拒绝覆盖：{final_path}")
    token = unique_token or uuid.uuid4().hex
    temp_path = media.path.parent / (
        f".{media.path.stem}.compressing-{token}{extension}"
    )
    if temp_path.exists():
        raise CommandBuildError(f"临时输出路径已存在：{temp_path}")
    return OutputPlan(
        container=container,
        extension=extension,
        final_path=final_path,
        temp_path=temp_path,
        transcode_audio=transcode_audio,
    )


def _scaled_size(
    media: MediaInfo,
    max_dimension: int,
    max_short_edge: int = 0,
) -> tuple[int, int] | None:
    video = media.primary_video
    if video.width <= 0 or video.height <= 0:
        return None
    ratios = [1.0]
    if max_dimension > 0:
        ratios.append(max_dimension / max(video.width, video.height))
    if max_short_edge > 0:
        ratios.append(max_short_edge / min(video.width, video.height))
    ratio = min(ratios)
    if ratio >= 1.0:
        return None
    width = max(2, int(video.width * ratio) // 2 * 2)
    height = max(2, int(video.height * ratio) // 2 * 2)
    return width, height


def validate_compression_settings(settings: CompressionSettings) -> None:
    if settings.encoder not in SUPPORTED_ENCODERS:
        raise CommandBuildError(f"不支持的编码器：{settings.encoder}")
    if not 18 <= settings.quality <= 35:
        raise CommandBuildError("质量数值必须在 18 到 35 之间。")
    allowed_presets = {
        item.value for item in load_preset_catalog().presets_for_encoder(settings.encoder)
    }
    if settings.preset not in allowed_presets:
        raise CommandBuildError(
            f"{settings.encoder} 编码预设无效：{settings.preset}。"
            "请在 presets.json 中维护可用预设。"
        )
    if not 64 <= settings.audio_bitrate_kbps <= 512:
        raise CommandBuildError("AAC 码率必须在 64 到 512 kbps 之间。")
    if not 0 <= settings.max_dimension <= 8192:
        raise CommandBuildError("最大长边必须在 0 到 8192 之间。")
    if not 0 <= settings.min_saving_percent <= 95:
        raise CommandBuildError("最小节省比例必须在 0% 到 95% 之间。")
    _validated_manual_arguments(settings)


def build_ffmpeg_command(
    media: MediaInfo,
    settings: CompressionSettings,
    temp_path: Path,
    ffmpeg_path: str | Path = "ffmpeg",
    output_plan: OutputPlan | None = None,
) -> list[str]:
    validate_compression_settings(settings)
    output_plan = output_plan or plan_output(media, settings)
    if Path(temp_path).suffix.lower() != output_plan.extension:
        raise CommandBuildError("临时文件扩展名与输出容器不一致。")

    command = [
        str(ffmpeg_path),
        "-hide_banner",
        "-loglevel",
        "warning",
        "-nostdin",
        "-n",
        "-i",
        str(media.path),
    ]
    ordered_streams = [media.primary_video_index] + [
        stream.index
        for stream in media.streams
        if stream.index != media.primary_video_index
    ]
    for stream_index in ordered_streams:
        command.extend(["-map", f"0:{stream_index}"])
    command.extend(
        ["-map_metadata", "0", "-map_chapters", "0", "-c", "copy", "-c:v:0", settings.encoder]
    )

    if settings.encoder in SOFTWARE_ENCODERS:
        command.extend(["-crf", str(settings.quality), "-preset", settings.preset])
        if settings.encoder in SVT_AV1_ENCODERS:
            command.extend(["-pix_fmt", "yuv420p10le"])
    else:
        command.extend(
            [
                "-preset",
                settings.preset,
                "-tune",
                "hq",
                "-rc",
                "vbr",
                "-cq",
                str(settings.quality),
                "-b:v",
                "0",
                "-spatial_aq",
                "1",
                "-temporal_aq",
                "1",
            ]
        )

    filters: list[str] = []
    scaled = _scaled_size(
        media,
        settings.max_dimension,
        max_short_edge=720 if settings.extreme_size else 0,
    )
    if scaled:
        filters.append(f"scale={scaled[0]}:{scaled[1]}")
    if settings.extreme_size and media.primary_video.frame_rate > 30.01:
        filters.append("fps=30")
    if filters:
        command.extend(["-filter:v:0", ",".join(filters)])
    if output_plan.transcode_audio:
        command.extend(["-c:a", "aac", "-b:a", f"{settings.audio_bitrate_kbps}k"])
    if output_plan.container == "mp4":
        if settings.encoder in {"libx265", "hevc_nvenc"}:
            command.extend(["-tag:v:0", "hvc1"])
        command.extend(["-movflags", "+faststart"])
    command.extend(_validated_manual_arguments(settings))
    command.extend(["-progress", "pipe:1", "-nostats", str(temp_path)])
    return command


def command_for_display(command: list[str] | tuple[str, ...]) -> str:
    return subprocess.list2cmdline([str(part) for part in command])
