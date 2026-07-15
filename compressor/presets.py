from __future__ import annotations

import json
import shlex
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from .models import CompressionSettings, DEFAULT_QUALITIES


PRESET_CATALOG_PATH = Path(__file__).with_name("presets.json")
CUSTOM_PROFILE_ID = "custom"


class PresetCatalogError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class CombinationPreset:
    identifier: str
    name: str
    description: str
    settings: CompressionSettings | None


@dataclass(frozen=True, slots=True)
class EncoderPreset:
    value: str
    description: str


@dataclass(frozen=True, slots=True)
class ManualArgument:
    option: str
    takes_value: bool
    value_hint: str
    description: str


@dataclass(frozen=True, slots=True)
class PresetCatalog:
    version: int
    combinations: tuple[CombinationPreset, ...]
    encoder_presets: dict[str, tuple[EncoderPreset, ...]]
    manual_arguments: dict[str, ManualArgument]
    warning: str = ""

    def combination(self, identifier: str) -> CombinationPreset | None:
        return next(
            (item for item in self.combinations if item.identifier == identifier),
            None,
        )

    def presets_for_encoder(self, encoder: str) -> tuple[EncoderPreset, ...]:
        return self.encoder_presets.get(encoder, ())


def _required_string(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise PresetCatalogError(f"字段 {key} 必须是非空字符串")
    return value.strip()


def _compression_settings(data: dict[str, Any], profile_id: str) -> CompressionSettings:
    try:
        settings = CompressionSettings(
            encoder=_required_string(data, "encoder"),
            quality=int(data["quality"]),
            preset=_required_string(data, "preset"),
            audio_mode=_required_string(data, "audio_mode"),
            audio_bitrate_kbps=int(data["audio_bitrate_kbps"]),
            container=_required_string(data, "container"),
            max_dimension=int(data.get("max_dimension", 0)),
            extreme_size=bool(data.get("extreme_size", False)),
            min_saving_percent=float(data.get("min_saving_percent", 5.0)),
            profile_id=profile_id,
            manual_ffmpeg_args="",
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise PresetCatalogError(f"组合预设 {profile_id} 参数无效：{exc}") from exc
    if settings.encoder not in DEFAULT_QUALITIES:
        raise PresetCatalogError(
            f"组合预设 {profile_id} 使用了不支持的编码器：{settings.encoder}"
        )
    if not 18 <= settings.quality <= 35:
        raise PresetCatalogError(f"组合预设 {profile_id} 的质量必须在 18 到 35 之间")
    if settings.audio_mode not in {"auto", "copy", "aac"}:
        raise PresetCatalogError(f"组合预设 {profile_id} 的音频模式无效")
    if not 64 <= settings.audio_bitrate_kbps <= 512:
        raise PresetCatalogError(f"组合预设 {profile_id} 的 AAC 码率无效")
    if settings.container not in {"auto", "keep", "mp4", "mkv"}:
        raise PresetCatalogError(f"组合预设 {profile_id} 的容器无效")
    if not 0 <= settings.max_dimension <= 8192:
        raise PresetCatalogError(f"组合预设 {profile_id} 的最大长边无效")
    if not 0 <= settings.min_saving_percent <= 95:
        raise PresetCatalogError(f"组合预设 {profile_id} 的最小节省比例无效")
    return settings


def _parse_catalog(data: dict[str, Any]) -> PresetCatalog:
    version = data.get("version")
    if not isinstance(version, int) or version < 1:
        raise PresetCatalogError("version 必须是正整数")

    raw_combinations = data.get("combination_presets")
    if not isinstance(raw_combinations, list) or not raw_combinations:
        raise PresetCatalogError("combination_presets 必须是非空数组")
    combinations: list[CombinationPreset] = []
    combination_ids: set[str] = set()
    for raw in raw_combinations:
        if not isinstance(raw, dict):
            raise PresetCatalogError("组合预设条目必须是对象")
        identifier = _required_string(raw, "id")
        if identifier in combination_ids:
            raise PresetCatalogError(f"组合预设 ID 重复：{identifier}")
        combination_ids.add(identifier)
        settings_data = raw.get("settings")
        if settings_data is not None and not isinstance(settings_data, dict):
            raise PresetCatalogError(f"组合预设 {identifier} 的 settings 必须是对象或 null")
        combinations.append(
            CombinationPreset(
                identifier=identifier,
                name=_required_string(raw, "name"),
                description=_required_string(raw, "description"),
                settings=(
                    _compression_settings(settings_data, identifier)
                    if isinstance(settings_data, dict)
                    else None
                ),
            )
        )
    if CUSTOM_PROFILE_ID not in combination_ids:
        raise PresetCatalogError("组合预设必须包含 custom 高级自定义项")
    custom_profile = next(
        item for item in combinations if item.identifier == CUSTOM_PROFILE_ID
    )
    if custom_profile.settings is not None:
        raise PresetCatalogError("custom 高级自定义项的 settings 必须为 null")

    raw_groups = data.get("encoder_preset_groups")
    if not isinstance(raw_groups, list) or not raw_groups:
        raise PresetCatalogError("encoder_preset_groups 必须是非空数组")
    encoder_presets: dict[str, tuple[EncoderPreset, ...]] = {}
    for raw_group in raw_groups:
        if not isinstance(raw_group, dict):
            raise PresetCatalogError("编码预设组必须是对象")
        encoders = raw_group.get("encoders")
        items = raw_group.get("items")
        if not isinstance(encoders, list) or not encoders:
            raise PresetCatalogError("编码预设组必须包含 encoders")
        if not isinstance(items, list) or not items:
            raise PresetCatalogError("编码预设组必须包含 items")
        parsed_items = tuple(
            EncoderPreset(
                value=_required_string(item, "value"),
                description=_required_string(item, "description"),
            )
            for item in items
            if isinstance(item, dict)
        )
        if len(parsed_items) != len(items):
            raise PresetCatalogError("编码预设条目必须是对象")
        for encoder in encoders:
            if not isinstance(encoder, str) or not encoder:
                raise PresetCatalogError("编码器名称必须是非空字符串")
            if encoder in encoder_presets:
                raise PresetCatalogError(f"编码器预设重复：{encoder}")
            encoder_presets[encoder] = parsed_items

    for combination in combinations:
        if combination.settings is None:
            continue
        allowed = {
            item.value
            for item in encoder_presets.get(combination.settings.encoder, ())
        }
        if combination.settings.preset not in allowed:
            raise PresetCatalogError(
                f"组合预设 {combination.identifier} 的编码 preset 未在对应预设组中定义："
                f"{combination.settings.preset}"
            )

    raw_manual = data.get("manual_arguments")
    if not isinstance(raw_manual, list):
        raise PresetCatalogError("manual_arguments 必须是数组")
    manual_arguments: dict[str, ManualArgument] = {}
    for raw in raw_manual:
        if not isinstance(raw, dict):
            raise PresetCatalogError("高级参数条目必须是对象")
        option = _required_string(raw, "option")
        if not option.startswith("-") or option in manual_arguments:
            raise PresetCatalogError(f"高级参数名称无效或重复：{option}")
        manual_arguments[option] = ManualArgument(
            option=option,
            takes_value=bool(raw.get("takes_value", True)),
            value_hint=_required_string(raw, "value_hint"),
            description=_required_string(raw, "description"),
        )

    return PresetCatalog(
        version=version,
        combinations=tuple(combinations),
        encoder_presets=encoder_presets,
        manual_arguments=manual_arguments,
    )


def _fallback_catalog(warning: str) -> PresetCatalog:
    combinations = (
        CombinationPreset(
            "balanced",
            "均衡",
            "预设文件不可用，已使用内置均衡参数。",
            CompressionSettings(profile_id="balanced"),
        ),
        CombinationPreset(
            CUSTOM_PROFILE_ID,
            "高级自定义",
            "预设文件不可用；附加 FFmpeg 参数已禁用。",
            None,
        ),
    )
    encoder_presets = {
        "libx264": (EncoderPreset("medium", "内置默认预设。"),),
        "libx265": (EncoderPreset("medium", "内置默认预设。"),),
        "libsvtav1": (EncoderPreset("6", "内置默认预设。"),),
        "hevc_nvenc": (EncoderPreset("p5", "内置默认预设。"),),
        "h264_nvenc": (EncoderPreset("p5", "内置默认预设。"),),
    }
    return PresetCatalog(1, combinations, encoder_presets, {}, warning)


@lru_cache(maxsize=8)
def _load_cached(path_text: str) -> PresetCatalog:
    path = Path(path_text)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise PresetCatalogError("预设文件根节点必须是对象")
        return _parse_catalog(raw)
    except (OSError, UnicodeError, json.JSONDecodeError, PresetCatalogError) as exc:
        return _fallback_catalog(f"预设文件加载失败：{exc}")


def load_preset_catalog(path: Path = PRESET_CATALOG_PATH) -> PresetCatalog:
    return _load_cached(str(path.resolve()))


def parse_manual_arguments(
    text: str,
    catalog: PresetCatalog | None = None,
) -> tuple[str, ...]:
    value = text.strip()
    if not value:
        return ()
    if len(value) > 2000:
        raise PresetCatalogError("附加参数不能超过 2000 个字符")
    if any(character in value for character in ("\x00", "\r", "\n")):
        raise PresetCatalogError("附加参数不能包含换行或空字符")
    try:
        tokens = shlex.split(value, posix=True)
    except ValueError as exc:
        raise PresetCatalogError(f"附加参数引号不完整：{exc}") from exc
    if len(tokens) > 64:
        raise PresetCatalogError("附加参数不能超过 64 段")

    active_catalog = catalog or load_preset_catalog()
    parsed: list[str] = []
    index = 0
    while index < len(tokens):
        option = tokens[index]
        specification = active_catalog.manual_arguments.get(option)
        if specification is None:
            raise PresetCatalogError(
                f"不允许的附加参数：{option}。请点击“可用参数…”查看安全白名单。"
            )
        parsed.append(option)
        index += 1
        if specification.takes_value:
            if index >= len(tokens) or tokens[index] in active_catalog.manual_arguments:
                raise PresetCatalogError(f"附加参数 {option} 缺少值")
            argument_value = tokens[index]
            if len(argument_value) > 512:
                raise PresetCatalogError(f"附加参数 {option} 的值过长")
            parsed.append(argument_value)
            index += 1
    return tuple(parsed)
