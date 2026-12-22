"""从 Telegram 群标题与简介推导 clef「群主题」（F2 用）。

看不出主题时返回 None，调用方应保持 v4.2，不写「群主题」行、不启用 F2 提示词。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Optional

# 简介中常见的反垃圾套话（去掉后剩余片段才可能成为主题线索）
_ANTI_SPAM_LINE = re.compile(
    r"※?\s*由于反垃圾信息需要[^／\n]*自动删除[。.]?",
    re.IGNORECASE,
)
_FOLLOW_CHANNEL_LINE = re.compile(
    r"在群内发言必须先关注频道[^／\n]*",
    re.IGNORECASE,
)
_ANTI_SPAM_FRAGMENT = re.compile(
    r"反垃圾|由于反垃圾|必须先关注频道|发言将会被自动删除|否则发言将会|在群内发言",
    re.IGNORECASE,
)

# 去掉标题首尾装饰与常见英文后缀
_TITLE_EMOJI_PREFIX = re.compile(
    r"^[\s\u200d\uFE0F" r"\U0001F300-\U0001FAFF" r"\u2600-\u27BF" r"⏱⌛⏳]+",
)
_TITLE_SUFFIX = re.compile(r"\s*(Group|GROUP|group|Comment|COMMENT|comment)\s*$")

_META_DESC_LINE = re.compile(r"^(开发者|developer)\s*[：:]", re.IGNORECASE)
_MENTION_ONLY = re.compile(r"^[@\s\d:：]+$")


def _cjk_count(text: str) -> int:
    return sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")


def _one_line(text: str) -> str:
    return " ".join((text or "").split()).strip()


def _clean_chat_title(title: str) -> str:
    cleaned = _one_line(title)
    cleaned = _TITLE_EMOJI_PREFIX.sub("", cleaned).strip()
    cleaned = _TITLE_SUFFIX.sub("", cleaned).strip()
    return cleaned


def _title_looks_like_social_chat_name(raw_title: str, cleaned_title: str) -> bool:
    """标题像私友群/评论区名称，而非可识别的讨论主题。"""
    raw = _one_line(raw_title)
    if not cleaned_title:
        return True
    # 先判断原始标题是否以 Comment 结尾（清洗后会去掉后缀，不能只看过 cleaned）
    if re.search(r"Comment\s*$", raw, re.IGNORECASE):
        return True
    if _MENTION_ONLY.match(cleaned_title):
        return True
    if re.search(r"胖友", cleaned_title):
        return True
    if re.search(r"和朋友们?$", cleaned_title):
        return True
    lower = cleaned_title.lower()
    if lower in {"group", "comment"}:
        return True
    return False


def _topic_from_title(title: str) -> Optional[str]:
    cleaned = _clean_chat_title(title)
    if not cleaned or _title_looks_like_social_chat_name(title, cleaned):
        return None
    # 极短且无汉字主题线索时不采用标题
    if _cjk_count(cleaned) < 2 and len(cleaned) < 4:
        return None
    return cleaned


def _segment_is_antispam_boilerplate(segment: str) -> bool:
    """整段是否为反垃圾套话（按段判断，不跨分隔符吞掉后续主题）。"""
    seg = _one_line(segment)
    if not seg:
        return True
    if _ANTI_SPAM_LINE.fullmatch(seg) or _FOLLOW_CHANNEL_LINE.fullmatch(seg):
        return True
    if _ANTI_SPAM_LINE.search(seg) and len(seg) < 120:
        return True
    if _FOLLOW_CHANNEL_LINE.search(seg) and _ANTI_SPAM_FRAGMENT.search(seg):
        return True
    if _ANTI_SPAM_FRAGMENT.search(seg):
        return True
    return False


def _description_is_antispam_only(description: str) -> bool:
    """整段简介折叠后是否只剩反垃圾套话（换行拆碎时也判定为无主题）。"""
    collapsed = _one_line(description)
    if not collapsed:
        return True
    if not (
        _ANTI_SPAM_LINE.search(collapsed) or ("反垃圾" in collapsed and "自动删除" in collapsed)
    ):
        return False
    remainder = _ANTI_SPAM_LINE.sub("", collapsed)
    remainder = _FOLLOW_CHANNEL_LINE.sub("", remainder)
    remainder = re.sub(r"[※\s，,。．.]", "", remainder)
    return _cjk_count(remainder) < 4


def _split_description_segments(description: str) -> list[str]:
    if not description:
        return []
    parts = re.split(r"[／/\n]+", description)
    return [_one_line(p) for p in parts if _one_line(p)]


def _normalize_description_segment(segment: str) -> str:
    seg = _one_line(segment)
    if not seg:
        return ""
    if (
        _ANTI_SPAM_LINE.search(seg)
        or _FOLLOW_CHANNEL_LINE.search(seg)
        or _ANTI_SPAM_FRAGMENT.search(seg)
    ):
        return ""
    if _META_DESC_LINE.match(seg):
        return ""
    seg = re.sub(r"@[\w]+", "", seg).strip()
    seg = re.sub(r"[：:]\s*$", "", seg).strip()
    if not seg or _MENTION_ONLY.match(seg):
        return ""
    if _cjk_count(seg) < 2:
        return ""
    return seg


def _topic_parts_from_description(description: str) -> list[str]:
    if _description_is_antispam_only(description):
        return []
    parts: list[str] = []
    for raw in _split_description_segments(description):
        if _segment_is_antispam_boilerplate(raw):
            continue
        normalized = _normalize_description_segment(raw)
        if not normalized:
            continue
        if normalized in parts:
            continue
        if any(normalized in existing or existing in normalized for existing in parts):
            continue
        parts.append(normalized)
    return parts


def derive_group_topic(
    title: str | None,
    description: str | None,
    *,
    title_only_fallback: bool = False,
) -> Optional[str]:
    """从群标题与简介拼出群主题一行；无法判断时返回 None。

    title_only_fallback 仅在 getChat 失败时为 True，允许仅凭标题推导。
    成功读到简介但无主题片段时，不因标题单独启用 F2。
    """
    title_topic = _topic_from_title(title or "")
    desc_parts = _topic_parts_from_description(description or "")

    if not desc_parts:
        if title_only_fallback and title_topic:
            return title_topic
        return None

    combined: list[str] = []
    if title_topic:
        combined.append(title_topic)
    for part in desc_parts:
        if part in combined:
            continue
        if title_topic and (part == title_topic or title_topic in part or part in title_topic):
            continue
        combined.append(part)

    if not combined:
        return None

    line = "；".join(combined)
    if line in {"（未设置）", "未设置"}:
        return None
    return line


# --- 短时缓存（按 chat_id；群标题变化时立即失效）---

GROUP_TOPIC_CACHE_TTL_SECONDS = 120.0


@dataclass
class _GroupTopicCacheEntry:
    title: str
    topic: Optional[str]
    cached_at: float


_group_topic_cache: dict[int, _GroupTopicCacheEntry] = {}


def read_cached_group_topic(chat_id: int, current_title: str) -> tuple[bool, Optional[str]]:
    """命中缓存时 (True, topic)；未命中 (False, None)。"""
    entry = _group_topic_cache.get(chat_id)
    if entry is None:
        return False, None
    if entry.title != _one_line(current_title):
        return False, None
    if time.monotonic() - entry.cached_at > GROUP_TOPIC_CACHE_TTL_SECONDS:
        return False, None
    return True, entry.topic


def put_cached_group_topic(chat_id: int, title: str, topic: Optional[str]) -> None:
    _group_topic_cache[chat_id] = _GroupTopicCacheEntry(
        title=_one_line(title),
        topic=topic,
        cached_at=time.monotonic(),
    )


def clear_group_topic_cache() -> None:
    """仅供测试。"""
    _group_topic_cache.clear()
