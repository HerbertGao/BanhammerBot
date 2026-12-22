"""从 Telegram 群标题推导 clef「群主题」（F2 用）。

看不出主题时返回 None，调用方应保持 v4.2，不写「群主题」行、不启用 F2 提示词。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Optional

# 去掉标题首尾装饰与常见英文后缀
_TITLE_EMOJI_PREFIX = re.compile(
    r"^[\s\u200d\uFE0F" r"\U0001F300-\U0001FAFF" r"\u2600-\u27BF" r"⏱⌛⏳]+",
)
_TITLE_SUFFIX = re.compile(r"\s*(Group|GROUP|group|Comment|COMMENT|comment)\s*$")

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


def derive_group_topic(title: str | None) -> Optional[str]:
    """仅从群标题推导群主题一行；无法判断时返回 None。"""
    cleaned = _clean_chat_title(title or "")
    if not cleaned or _title_looks_like_social_chat_name(title or "", cleaned):
        return None
    # 极短且无汉字主题线索时不采用标题
    if _cjk_count(cleaned) < 2 and len(cleaned) < 4:
        return None
    if cleaned in {"（未设置）", "未设置"}:
        return None
    return cleaned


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
