from __future__ import annotations

from .models import (
    MediaInfo,
    SuitabilityLevel,
    SuitabilityResult,
    SuitabilityRules,
)


RESOLUTION_TIERS = (
    (480, 640, "480p"),
    (720, 1280, "720p"),
    (1080, 1920, "1080p"),
    (1440, 2560, "1440p"),
    (2160, 3840, "2160p"),
)
EFFICIENT_CODECS = {"hevc", "h265", "av1"}
HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}


def _is_ten_bit(pixel_format: str) -> bool:
    value = pixel_format.lower()
    return any(marker in value for marker in ("10le", "10be", "p010", "yuv420p10"))


def estimate_target_bitrate(media: MediaInfo, rules: SuitabilityRules) -> int | None:
    video = media.primary_video
    if video.width <= 0 or video.height <= 0:
        return None
    short_side, long_side = sorted((video.width, video.height))
    base_kbps: float | None = None
    for tier_short, tier_long, key in RESOLUTION_TIERS:
        if short_side <= tier_short and long_side <= tier_long:
            base_kbps = float(rules.target_bitrates_kbps[key])
            break
    if base_kbps is None:
        pixel_ratio = (video.width * video.height) / (3840 * 2160)
        base_kbps = rules.target_bitrates_kbps["2160p"] * pixel_ratio

    fps = video.frame_rate if video.frame_rate > 0 else 30.0
    fps_factor = min(2.0, max(0.8, fps / 30.0))
    depth_factor = (
        1.15
        if _is_ten_bit(video.pixel_format)
        or video.color_transfer.lower() in HDR_TRANSFERS
        else 1.0
    )
    return round(base_kbps * 1000 * fps_factor * depth_factor)


def assess_suitability(
    media: MediaInfo, rules: SuitabilityRules | None = None
) -> SuitabilityResult:
    rules = rules or SuitabilityRules()
    target = estimate_target_bitrate(media, rules)
    if target is None:
        return SuitabilityResult(
            level=SuitabilityLevel.UNKNOWN,
            target_bit_rate_bps=None,
            ratio=None,
            reason="缺少有效分辨率，无法估算目标码率",
            default_selected=False,
        )
    if media.video_bit_rate_bps is None or media.video_bit_rate_bps <= 0:
        return SuitabilityResult(
            level=SuitabilityLevel.UNKNOWN,
            target_bit_rate_bps=target,
            ratio=None,
            reason="缺少可靠的视频码率",
            default_selected=False,
        )

    ratio = media.video_bit_rate_bps / target
    codec = media.primary_video.codec_name.lower()
    efficient = codec in EFFICIENT_CODECS
    recommendation_threshold = (
        rules.efficient_codec_ratio if efficient else rules.recommend_ratio
    )
    estimate_note = "（源码率为估算值）" if media.bit_rate_estimated else ""
    if ratio >= recommendation_threshold:
        reason = f"源码率为目标值的 {ratio:.2f} 倍，预计有压缩空间{estimate_note}"
        if efficient:
            reason += "；源文件已是高效编码，重压前请关注画质"
        return SuitabilityResult(
            SuitabilityLevel.RECOMMENDED, target, ratio, reason, True
        )
    if ratio >= rules.possible_ratio:
        reason = f"源码率为目标值的 {ratio:.2f} 倍，可小范围试压{estimate_note}"
        if efficient:
            reason += "；源文件已是 HEVC/AV1，重复有损编码风险较高"
        return SuitabilityResult(
            SuitabilityLevel.POSSIBLE, target, ratio, reason, False
        )
    reason = f"源码率仅为目标值的 {ratio:.2f} 倍，可能难以明显缩小{estimate_note}"
    if efficient:
        reason += "；源文件已经使用高效编码"
    return SuitabilityResult(
        SuitabilityLevel.NOT_RECOMMENDED, target, ratio, reason, False
    )
