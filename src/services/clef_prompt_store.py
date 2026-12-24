"""clef 提示词外置文件加载与按 mtime 热重载。"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

_BUILTIN_PROMPTS_PATH = Path(__file__).resolve().parent.parent / "prompts" / "clef.toml"

_REQUIRED_TOP = ("is_ad", "group_topic", "risk", "context")
_REQUIRED_STRINGS = {
    ("is_ad", "instructions"),
    ("group_topic", "rule_5"),
    ("group_topic", "neg_off_topic_chat"),
    ("risk", "instructions"),
    ("context", "is_ad"),
    ("context", "risk"),
}


@dataclass(frozen=True)
class ClefPromptBundle:
    """一次解析成功的 clef 提示词集合。"""

    version: str
    is_ad_instructions: str
    group_topic_rule_5: str
    group_topic_neg_off_topic: str
    risk_instructions: str
    risk_criteria: tuple[str, ...]
    context_is_ad: str
    context_risk: str
    source_path: str
    is_ad_with_group_topic_override: str | None = None


def _nested_get(data: dict, section: str, key: str):
    block = data.get(section)
    if not isinstance(block, dict):
        return None
    return block.get(key)


def _parse_risk_criteria(data: dict) -> tuple[str, ...]:
    criteria = _nested_get(data, "risk", "criteria")
    if not isinstance(criteria, list) or not criteria:
        raise ValueError("[risk].criteria 必须是非空数组")
    parsed: list[str] = []
    for index, item in enumerate(criteria):
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"[risk].criteria[{index}] 必须是非空字符串")
        parsed.append(item.strip())
    return tuple(parsed)


def _parse_group_topic_override(data: dict) -> str | None:
    override_raw = _nested_get(data, "is_ad", "instructions_with_group_topic")
    if override_raw is None:
        return None
    if not isinstance(override_raw, str) or not override_raw.strip():
        raise ValueError("[is_ad].instructions_with_group_topic 必须是非空字符串")
    return override_raw.strip()


def _warn_if_group_topic_not_composable(bundle: ClefPromptBundle, source: str) -> None:
    if bundle.is_ad_with_group_topic_override:
        return
    from services.clef_prompt_anchors import is_ad_group_topic_composable

    if is_ad_group_topic_composable(bundle.is_ad_instructions):
        return
    logger.warning(
        "clef 提示词 is_ad 无法拼接群主题规则；"
        "请保留内置锚点文案，或设置 [is_ad].instructions_with_group_topic 整段覆盖（来源 {}）",
        source,
    )


def _parse_toml_bytes(raw: bytes, source: str) -> ClefPromptBundle:
    data = tomllib.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("提示词文件根节点必须是表")

    for section in _REQUIRED_TOP:
        if section not in data or not isinstance(data[section], dict):
            raise ValueError(f"缺少或非法节 [{section}]")

    for section, key in _REQUIRED_STRINGS:
        value = _nested_get(data, section, key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"缺少或空字段 [{section}].{key}")

    version = data.get("version")
    if version is not None and not isinstance(version, str):
        raise ValueError("version 必须是字符串")

    bundle = ClefPromptBundle(
        version=(version or "4.2").strip(),
        is_ad_instructions=str(_nested_get(data, "is_ad", "instructions")).strip(),
        group_topic_rule_5=str(_nested_get(data, "group_topic", "rule_5")).strip(),
        group_topic_neg_off_topic=str(
            _nested_get(data, "group_topic", "neg_off_topic_chat")
        ).strip(),
        risk_instructions=str(_nested_get(data, "risk", "instructions")).strip(),
        risk_criteria=_parse_risk_criteria(data),
        context_is_ad=str(_nested_get(data, "context", "is_ad")).strip(),
        context_risk=str(_nested_get(data, "context", "risk")).strip(),
        source_path=source,
        is_ad_with_group_topic_override=_parse_group_topic_override(data),
    )
    _warn_if_group_topic_not_composable(bundle, source)
    return bundle


def _load_path(path: Path) -> ClefPromptBundle:
    raw = path.read_bytes()
    return _parse_toml_bytes(raw, str(path))


class ClefPromptStore:
    """按文件 mtime 热重载；失败时回退到上一份有效配置或内置文件。"""

    def __init__(self) -> None:
        self._configured_path: str | None = None
        self._active_path: Path | None = None
        self._mtime_ns: int | None = None
        self._bundle: ClefPromptBundle | None = None
        self._last_good: ClefPromptBundle | None = None

    def configure(self, path: str | None) -> None:
        cleaned = (path or "").strip() or None
        if cleaned == self._configured_path:
            return
        self._configured_path = cleaned
        self._active_path = None
        self._mtime_ns = None
        self._bundle = None

    def reset_for_tests(self) -> None:
        """测试用：清空缓存并恢复默认路径配置。"""
        self._configured_path = None
        self._active_path = None
        self._mtime_ns = None
        self._bundle = None
        self._last_good = None

    def _resolve_primary_path(self) -> Path:
        if self._configured_path:
            return Path(self._configured_path)
        return _BUILTIN_PROMPTS_PATH

    def _try_load(self, path: Path, *, label: str) -> ClefPromptBundle | None:
        try:
            bundle = _load_path(path)
        except OSError as exc:
            logger.warning("clef 提示词文件不可读（{}）：{} — {}", label, path, exc)
            return None
        except (ValueError, tomllib.TOMLDecodeError) as exc:
            logger.warning("clef 提示词文件格式错误（{}）：{} — {}", label, path, exc)
            return None
        return bundle

    def get(self) -> ClefPromptBundle:
        primary = self._resolve_primary_path()
        try:
            mtime_ns = primary.stat().st_mtime_ns
        except OSError as exc:
            logger.warning(
                "clef 提示词主文件不可用：{} — {}；尝试回退",
                primary,
                exc,
            )
            return self._fallback_after_primary_missing(primary)

        if self._bundle is not None and self._active_path == primary and self._mtime_ns == mtime_ns:
            return self._bundle

        bundle = self._try_load(primary, label="主文件")
        if bundle is not None:
            self._bundle = bundle
            self._last_good = bundle
            self._active_path = primary
            self._mtime_ns = mtime_ns
            return bundle

        return self._fallback_after_parse_failure(primary)

    def _fallback_after_primary_missing(self, primary: Path) -> ClefPromptBundle:
        if primary != _BUILTIN_PROMPTS_PATH:
            builtin = self._try_load(_BUILTIN_PROMPTS_PATH, label="内置回退")
            if builtin is not None:
                return self._remember_fallback(builtin, _BUILTIN_PROMPTS_PATH)
        if self._last_good is not None:
            logger.warning(
                "使用上一份有效的 clef 提示词配置（来源 {}）", self._last_good.source_path
            )
            return self._last_good
        raise RuntimeError("无法加载任何 clef 提示词配置")

    def _fallback_after_parse_failure(self, primary: Path) -> ClefPromptBundle:
        if self._last_good is not None:
            logger.warning(
                "主文件 {} 解析失败，使用上一份有效 clef 提示词（来源 {}）",
                primary,
                self._last_good.source_path,
            )
            return self._last_good
        if primary != _BUILTIN_PROMPTS_PATH:
            builtin = self._try_load(_BUILTIN_PROMPTS_PATH, label="内置回退")
            if builtin is not None:
                return self._remember_fallback(builtin, _BUILTIN_PROMPTS_PATH)
        raise RuntimeError("无法加载任何 clef 提示词配置")

    def _remember_fallback(self, bundle: ClefPromptBundle, path: Path) -> ClefPromptBundle:
        self._bundle = bundle
        self._last_good = bundle
        self._active_path = path
        try:
            self._mtime_ns = path.stat().st_mtime_ns
        except OSError:
            self._mtime_ns = None
        return bundle


_store: ClefPromptStore | None = None


def get_prompt_store() -> ClefPromptStore:
    global _store
    if _store is None:
        _store = ClefPromptStore()
        from config import Config

        _store.configure(getattr(Config, "CLEF_PROMPTS_FILE", None))
    return _store


def init_prompt_store_from_env() -> None:
    """启动时按环境变量绑定外置路径（测试可在此之前 configure）。"""
    path = os.getenv("CLEF_PROMPTS_FILE", "").strip() or None
    get_prompt_store().configure(path)
