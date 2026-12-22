"""从 Telegram 群标题与简介推导 clef「群主题」（F2 用）。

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

_META_DESC_LINE = re.compile(r"^(开发者|developer)\s*[：:]", re.IGNORECASE)
_MENTION_ONLY = re.compile(r"^[@\s\d:：]+$")


def _cjk_count(text: str) -> int:
    return sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")


def _segment_has_topic_signal(text: str) -> bool:
    """片段是否像可读主题线索（汉字或英文/数字名称）。"""
    if _cjk_count(text) >= 2:
        return True
    alnum = sum(1 for ch in text if ch.isalnum())
    return alnum >= 3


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


def _split_description_segments(description: str) -> list[str]:
    """按全角分隔符与换行切段，不按 ASCII `/` 切（避免拆开 URL）。"""
    if not description:
        return []
    parts = re.split(r"[／\n]+", description)
    return [_one_line(p) for p in parts if _one_line(p)]


def _merge_topic_part(parts: list[str], item: str) -> None:
    """去重：保留更长片段，避免短拉丁标签误吞后续主题句。"""
    if not item or item in parts:
        return
    parts[:] = [p for p in parts if not (p != item and p in item)]
    if any(item in p and item != p for p in parts):
        return
    parts.append(item)


def _normalize_description_segment_body(seg: str) -> str:
    seg = re.sub(r"@[\w]+", "", seg).strip()
    seg = re.sub(r"[：:]\s*$", "", seg).strip()
    if not seg or _MENTION_ONLY.match(seg):
        return ""
    if not _segment_has_topic_signal(seg):
        return ""
    return seg


def _normalize_description_segment(segment: str) -> str:
    """去掉纯开发者行与纯 @ 段；其余简介原文保留进入群主题。"""
    seg = _one_line(segment)
    if not seg:
        return ""
    if _META_DESC_LINE.match(seg):
        remainder = re.sub(r"^(开发者|developer)\s*[：:]\s*", "", seg, flags=re.IGNORECASE).strip()
        if not remainder:
            return ""
        # 无分隔符时视为纯开发者署名（@ 或人名），不作为群主题
        if not re.search(r"[／/]", remainder):
            return ""
        pieces = [_one_line(p) for p in re.split(r"[／/]+", remainder) if _one_line(p)]
        collected = [_normalize_description_segment_body(p) for p in pieces]
        collected = [c for c in collected if c]
        if not collected:
            return ""
        return "；".join(collected)
    return _normalize_description_segment_body(seg)


def _topic_parts_from_description(description: str) -> list[str]:
    parts: list[str] = []
    for raw in _split_description_segments(description):
        normalized = _normalize_description_segment(raw)
        if not normalized:
            continue
        _merge_topic_part(parts, normalized)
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
        if title_topic and part == title_topic:
            continue
        if title_topic and title_topic in part:
            if title_topic in combined:
                combined.remove(title_topic)
            _merge_topic_part(combined, part)
            continue
        if title_topic and part in title_topic:
            continue
        _merge_topic_part(combined, part)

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
