"""Cloudflare clef-flash 入群资料与首条消息广告检测。

首条消息包括文本/说明，以及能读到的 inline 按钮文案与转发来源名称。
没有文字、只有贴纸且带 set_name 时，用贴纸包标题（可附带 set_name）当作正文，
不识别贴纸画面。无正文且拿不到贴纸包标题时（无 set_name 或 getStickerSet 失败），
或纯动图无文字时，对尚未完成首条评分的用户做一次资料回退评分（昵称、用户名、简介、群主题）；
未命中广告不写入 message_scored_at。群内分享的联系人名片（message.contact）单独评分，
不限是否已首条评分；未命中时不消耗首条评分资格。
"""

from __future__ import annotations

import re
import time
from typing import Any, Optional

from telegram import Chat, ChatMemberUpdated, Contact, InlineKeyboardMarkup, Message, Update, User
from telegram.constants import ChatMemberStatus, MessageOriginType
from telegram.ext import ContextTypes

from config import Config
from database.models import DatabaseManager
from services.chat_group_topic import (
    derive_group_topic,
    put_cached_group_topic,
    read_cached_group_topic,
)
from services.clef_client import ClefClient, ClefScore, clef_client
from services.clef_prompt import build_questions
from services.sticker_set_cache import lookup_sticker_set_title
from services.variant_review import VariantReview
from utils.logger import logger
from utils.telegram_identity import is_service_user_id, ordinary_user

# 视为「新加入」的目标状态
_JOIN_NEW_STATUSES = {
    ChatMemberStatus.MEMBER,
    ChatMemberStatus.RESTRICTED,
}
# 加入前的旧状态
_JOIN_OLD_STATUSES = {
    ChatMemberStatus.LEFT,
    ChatMemberStatus.BANNED,
}


def display_name(user: User) -> str:
    """拼接 first_name + last_name。"""
    parts = [p for p in (user.first_name, user.last_name) if p]
    return " ".join(parts).strip() or (user.username or str(user.id))


def _group_topic_line(group_topic: str | None) -> str:
    """群主题单行；None 或空白时不输出（不写「未设置」）。"""
    if group_topic is None:
        return ""
    cleaned = " ".join(group_topic.split()).strip()
    if not cleaned:
        return ""
    return f"群主题：{cleaned}\n"


def build_join_state(nickname: str, bio: str, *, group_topic: str | None = None) -> str:
    """入群评分 state。"""
    return (
        "Telegram 入群资料：\n"
        f"{_group_topic_line(group_topic)}"
        f"昵称：{nickname or '（空）'}\n"
        f"简介：{bio or '（空）'}"
    )


def _username_line(username: str | None) -> str:
    if not isinstance(username, str):
        return "用户名：（空）\n"
    cleaned = username.strip().lstrip("@")
    if not cleaned:
        return "用户名：（空）\n"
    return f"用户名：@{cleaned}\n"


def build_message_state(
    nickname: str,
    bio: str,
    message_text: str,
    *,
    group_topic: str | None = None,
    username: str | None = None,
    include_username: bool = False,
) -> str:
    """首条消息评分 state。"""
    username_part = _username_line(username) if include_username else ""
    return (
        "Telegram 用户资料与消息：\n"
        f"{_group_topic_line(group_topic)}"
        f"昵称：{nickname or '（空）'}\n"
        f"{username_part}"
        f"简介：{bio or '（空）'}\n"
        f"消息：{message_text or '（空）'}"
    )


def plain_message_text(message: Message) -> str:
    """文本或说明。贴纸本身没有正文。"""
    raw = message.text or message.caption
    if not isinstance(raw, str):
        return ""
    return raw.strip()


def inline_button_texts(message: Message) -> list[str]:
    """inline 键盘上各按钮的可见文字；没有或非 inline 键盘时返回空列表。"""
    markup = getattr(message, "reply_markup", None)
    if not isinstance(markup, InlineKeyboardMarkup):
        return []
    labels: list[str] = []
    for row in markup.inline_keyboard:
        for button in row:
            text = getattr(button, "text", None)
            if not isinstance(text, str):
                continue
            cleaned = text.strip()
            if cleaned:
                labels.append(cleaned)
    return labels


def inline_button_parts(message: Message) -> list[str]:
    """inline 按钮可见文字，并在有 URL 时附上链接目标（供 clef 评分）。"""
    markup = getattr(message, "reply_markup", None)
    if not isinstance(markup, InlineKeyboardMarkup):
        return []
    parts: list[str] = []
    for row in markup.inline_keyboard:
        for button in row:
            raw_text = getattr(button, "text", None)
            label = raw_text.strip() if isinstance(raw_text, str) else ""
            raw_url = getattr(button, "url", None)
            url = raw_url.strip() if isinstance(raw_url, str) else ""
            if url and label:
                parts.append(f"{label} {url}")
            elif url:
                parts.append(url)
            elif label:
                parts.append(label)
    return parts


def forward_origin_display_name(message: Message) -> str:
    """转发来源在客户端展示的昵称或聊天标题；非转发或读不到时返回空串。"""
    origin = getattr(message, "forward_origin", None)
    if origin is None:
        return ""

    origin_type = getattr(origin, "type", None)

    if origin_type == MessageOriginType.HIDDEN_USER:
        name = getattr(origin, "sender_user_name", None)
        if isinstance(name, str) and name.strip():
            return name.strip()

    if origin_type == MessageOriginType.USER:
        sender = getattr(origin, "sender_user", None)
        if isinstance(sender, User):
            return display_name(sender)

    if origin_type == MessageOriginType.CHANNEL:
        chat = getattr(origin, "chat", None)
        if isinstance(chat, Chat):
            title = getattr(chat, "title", None)
            if isinstance(title, str) and title.strip():
                return title.strip()

    if origin_type == MessageOriginType.CHAT:
        sender_chat = getattr(origin, "sender_chat", None)
        if isinstance(sender_chat, Chat):
            title = getattr(sender_chat, "title", None)
            if isinstance(title, str) and title.strip():
                return title.strip()

    return ""


def message_text_for_scoring(message: Message, base_text: str) -> str:
    """拼出送入 clef 首条评分的消息正文（正文 + 可选转发来源 + 按钮）。"""
    parts: list[str] = []
    body = (base_text or "").strip()
    if body:
        parts.append(body)

    forward_label = forward_origin_display_name(message)
    if forward_label:
        parts.append(f"转发来源：{forward_label}")

    buttons = inline_button_parts(message)
    if buttons:
        parts.append("按钮：" + "、".join(buttons))

    return "\n".join(parts)


def sticker_set_name(message: Message) -> str:
    """贴纸所属贴纸包的短名。自定义贴纸没有 set_name。"""
    sticker = getattr(message, "sticker", None)
    if sticker is None:
        return ""
    name = getattr(sticker, "set_name", None)
    if not isinstance(name, str):
        return ""
    return name.strip()


def sticker_metadata_for_log(message: Message) -> Optional[dict[str, Any]]:
    """贴纸轻量元信息，用于调试日志；不记录 file_id。"""
    sticker = getattr(message, "sticker", None)
    if sticker is None:
        return None
    sticker_type = getattr(sticker, "type", None)
    set_name = getattr(sticker, "set_name", None)
    return {
        "set_name": set_name if isinstance(set_name, str) else (set_name or ""),
        "file_unique_id": getattr(sticker, "file_unique_id", None) or "",
        "emoji": getattr(sticker, "emoji", None) or "",
        "type": sticker_type if isinstance(sticker_type, str) else str(sticker_type or ""),
        "is_animated": bool(getattr(sticker, "is_animated", False)),
        "is_video": bool(getattr(sticker, "is_video", False)),
    }


def profile_fallback_applicable(message: Message) -> bool:
    """无正文时，纯贴纸或动图可走资料回退评分。"""
    if plain_message_text(message):
        return False
    if getattr(message, "sticker", None) is not None:
        return True
    return getattr(message, "animation", None) is not None


def profile_fallback_placeholder(message: Message) -> str:
    if getattr(message, "animation", None) is not None:
        return "（无文字动图）"
    return "（无文字贴纸）"


class ProfileFallbackDedup:
    """同一群同一用户短时内不重复资料回退评分（进程内）。"""

    def __init__(self, ttl_seconds: float = 600, clock=None):
        self._ttl = ttl_seconds
        self._clock = clock or time.monotonic
        self._seen: dict[tuple[int, int], float] = {}

    def recently_scored(self, chat_id: int, user_id: int) -> bool:
        expires = self._seen.get((chat_id, user_id))
        if expires is None:
            return False
        if self._clock() >= expires:
            del self._seen[(chat_id, user_id)]
            return False
        return True

    def remember(self, chat_id: int, user_id: int) -> None:
        self._seen[(chat_id, user_id)] = self._clock() + self._ttl


_VCARD_SCORING_MAX_LEN = 500
_VCARD_TEL_LINE = re.compile(r"^(?:[A-Za-z0-9-]+\.)?TEL(?:;[^:]*)?:", re.IGNORECASE)
_VCARD_ENVELOPE_PREFIXES = ("BEGIN:VCARD", "END:VCARD", "VERSION:")


def _vcard_line_is_scoring_content(line: str) -> bool:
    if _VCARD_TEL_LINE.match(line):
        return False
    upper = line.upper()
    return not any(upper.startswith(prefix) for prefix in _VCARD_ENVELOPE_PREFIXES)


def _vcard_text_without_phones(vcard: str) -> str:
    """去掉 vCard 中的电话行与包装行，保留其余有效文本。"""
    kept: list[str] = []
    for raw_line in vcard.replace("\r\n", "\n").split("\n"):
        line = raw_line.strip()
        if not line or not _vcard_line_is_scoring_content(line):
            continue
        kept.append(line)
    return " ".join(kept).strip()


def _contact_vcard_line(vcard: object, name: str) -> str:
    if not isinstance(vcard, str):
        return ""
    vcard_body = _vcard_text_without_phones(vcard)
    if not vcard_body:
        return ""
    if name and vcard_body == name:
        return ""
    if len(vcard_body) > _VCARD_SCORING_MAX_LEN:
        vcard_body = vcard_body[:_VCARD_SCORING_MAX_LEN] + "…"
    return f"vCard：{vcard_body}"


def format_contact_share_text(contact: Optional[Contact]) -> str:
    """从联系人名片拼出送入 clef 的正文（不含手机号）；无有效字段时返回空串。"""
    if contact is None:
        return ""

    first = getattr(contact, "first_name", None)
    last = getattr(contact, "last_name", None)
    vcard = getattr(contact, "vcard", None)

    name = " ".join(p.strip() for p in (first, last) if isinstance(p, str) and p.strip())

    parts: list[str] = ["分享联系人"]
    if name:
        parts.append(f"姓名：{name}")

    vcard_line = _contact_vcard_line(vcard, name)
    if vcard_line:
        parts.append(vcard_line)

    if len(parts) == 1:
        return ""
    return "\n".join(parts)


def format_sticker_set_message(title: str, set_name: str = "") -> str:
    """把贴纸包标题当作消息正文，标题里还没有 set_name 时附在后面。

    没有标题就返回空串，调用方应跳过，不要用 set_name 猜广告。
    """
    cleaned_title = (title or "").strip()
    cleaned_name = (set_name or "").strip()
    if not cleaned_title:
        return ""
    if cleaned_name and cleaned_name not in cleaned_title:
        return f"{cleaned_title}（{cleaned_name}）"
    return cleaned_title


def is_join_transition(old_status: str, new_status: str) -> bool:
    """判断 ChatMember 更新是否为入群（仅 status 字符串，供单测）。"""
    return old_status in _JOIN_OLD_STATUSES and new_status in _JOIN_NEW_STATUSES


def chat_member_in_group(chat_member) -> bool:
    """成员是否在群内（含 restricted 且 is_member 为真的情况）。"""
    status = chat_member.status
    if status in (
        ChatMemberStatus.MEMBER,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.OWNER,
    ):
        return True
    if status == ChatMemberStatus.RESTRICTED:
        return bool(getattr(chat_member, "is_member", False))
    return False


def is_join_chat_member_transition(old_member, new_member) -> bool:
    """判断 ChatMember 更新是否为入群（含 restricted 仅 is_member 翻转）。"""
    if not chat_member_in_group(old_member) and chat_member_in_group(new_member):
        return True
    return is_join_transition(old_member.status, new_member.status)


def join_user_is_not_ordinary(user: User) -> bool:
    """机器人或 Telegram 服务身份没有可评分的入群资料。"""
    return bool(user.is_bot) or is_service_user_id(user.id)


class ClefHandler:
    """clef-flash 入群 / 首条消息检测处理器。"""

    def __init__(
        self,
        db: Optional[DatabaseManager] = None,
        client: Optional[ClefClient] = None,
    ):
        self.db = db if db is not None else DatabaseManager()
        self.client = client if client is not None else clef_client
        self.variant = VariantReview(db=self.db, client=self.client)
        self._profile_fallback_dedup = ProfileFallbackDedup()

    @property
    def enabled(self) -> bool:
        return bool(Config.CLEF_ENABLED and self.client.is_configured())

    async def handle_chat_member(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """处理 chat_member 入群事件。"""
        if not self.enabled:
            return

        result = update.chat_member
        if not isinstance(result, ChatMemberUpdated):
            return

        old_member = result.old_chat_member
        new_member = result.new_chat_member
        new_status = new_member.status
        if not is_join_chat_member_transition(old_member, new_member):
            return

        user = new_member.user
        chat = result.chat
        if not user or not chat:
            return

        if getattr(chat, "type", None) not in ("group", "supergroup"):
            return

        # 服务身份不是群成员。已有的 user 黑名单脏数据也不能在这里把 777000 封掉。
        if join_user_is_not_ordinary(user):
            logger.debug(f"clef: 跳过非普通用户入群 user_id={user.id}")
            return

        # 跳过管理员/群主（防御性；通常不会从 left→administrator 走此分支）
        if new_status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER):
            return
        if await self._is_admin(chat.id, user.id, context):
            logger.debug(f"clef: 跳过管理员入群 user_id={user.id}")
            return

        is_rejoin = self.db.has_clef_join_scored(chat.id, user.id)

        nickname = display_name(user)
        bio = await self._fetch_bio(user.id, context)
        topic = self._resolve_group_topic_for_scoring(chat)
        state = build_join_state(nickname, bio, group_topic=topic)
        questions = build_questions(use_group_topic=topic is not None)

        score = await self.client.score_profile(state, questions=questions)
        if score is None:
            return

        if is_rejoin:
            self.db.refresh_clef_new_member_on_rejoin(chat.id, user.id)
            logger.info(f"clef: 重新入群，刷新新成员评分窗口 chat={chat.id} user={user.id}")

        logger.info(
            f"[CLEF_JOIN] chat={chat.id} user={user.id} "
            f"is_ad={score.is_ad:.4f} risk={score.risk_score:.4f} nick={nickname!r}"
        )

        if not score.should_auto_kick():
            self.db.mark_clef_join_scored(chat.id, user.id)
            return

        # 尝试删除入群服务消息（chat_member 更新通常没有 message）
        service_message = update.effective_message
        if service_message is not None:
            try:
                await service_message.delete()
            except Exception as e:
                logger.debug(f"clef: 删除入群服务消息失败: {e}")

        if await self._ban_user(
            context=context,
            chat=chat,
            user=user,
            score=score,
            content=f"昵称={nickname}; 简介={(bio or '')[:80]}",
            reason=(
                f"clef-flash 入群检测命中 "
                f"(is_ad={score.is_ad:.3f}, risk={score.risk_score:.2f})"
            ),
            action_type="clef_join_ban",
        ):
            self._mark_ban_paths_closed(chat.id, user.id, from_join_profile=True)

    async def check_contact_message(
        self, message: Message, context: ContextTypes.DEFAULT_TYPE
    ) -> bool:
        """评分群内分享的联系人名片；已首条评分成员也会检测。

        未命中或 clef 失败时不写入 message_scored_at。命中则删消息并本群封禁。

        Returns:
            True 表示已封禁，调用方应停止后续逻辑。
        """
        if not self.enabled:
            return False
        if message is None or getattr(message, "chat", None) is None:
            return False

        contact = getattr(message, "contact", None)
        if contact is None:
            return False

        user = ordinary_user(message)
        if user is None or user.is_bot:
            return False

        chat = message.chat
        if await self._is_admin(chat.id, user.id, context):
            return False

        body = format_contact_share_text(contact)
        if not body:
            return False

        text = message_text_for_scoring(message, body)
        nickname = display_name(user)
        bio = await self._fetch_bio(user.id, context)
        topic = self._resolve_group_topic_for_scoring(chat)
        state = build_message_state(nickname, bio, text.strip(), group_topic=topic)
        questions = build_questions(use_group_topic=topic is not None)

        score = await self.client.score_profile(state, questions=questions)
        if score is None:
            return False

        logger.info(
            f"[CLEF_CONTACT] chat={chat.id} user={user.id} "
            f"is_ad={score.is_ad:.4f} risk={score.risk_score:.4f}"
        )

        if not score.should_auto_kick():
            return False

        try:
            await message.delete()
            logger.info(f"clef: 已删除联系人名片消息 message_id={message.message_id}")
        except Exception as e:
            logger.error(f"clef: 删除联系人名片失败: {e}", exc_info=True)

        banned = await self._ban_user(
            context=context,
            chat=chat,
            user=user,
            score=score,
            content=text[:200],
            reason=(
                f"clef-flash 联系人名片检测命中 "
                f"(is_ad={score.is_ad:.3f}, risk={score.risk_score:.2f})"
            ),
            action_type="clef_contact_ban",
        )
        if banned:
            self._mark_both_scored(chat.id, user.id)
        return banned

    async def check_first_message(
        self, message: Message, context: ContextTypes.DEFAULT_TYPE
    ) -> bool:
        """检查群组首条消息。

        有文本或说明时用原文。没有文字但贴纸带 set_name 时，用贴纸包标题
        （可附带 set_name）当作正文。否则对尚未首条评分的用户走资料回退评分。
        命中后删消息并本群封禁。频道自动转发、sender_chat 和 Telegram 服务身份没有
        可追责的个人，不评分、不封禁。

        变体复评默认关闭。打开后，已有 message_scored_at 的普通用户仍会因
        跨小时的近似文本再评当前消息；编辑过的消息不在订阅里，不会进这里。

        Returns:
            True 表示已处理（命中并封禁），调用方应停止后续逻辑。
        """
        prepared = await self._prepare_first_message(message, context)
        if prepared is not None:
            return await self._finish_first_message(message, context, prepared)
        return await self._review_scored_variant(message, context)

    async def _finish_first_message(
        self,
        message: Message,
        context: ContextTypes.DEFAULT_TYPE,
        prepared: tuple[User, Chat, str, bool],
    ) -> bool:
        """走原来的首条单句评分，未封禁时才把文本记入变体窗口。"""
        user, chat, _text, profile_fallback = prepared
        if profile_fallback:
            banned = await self._enforce_profile_fallback_score(message, context, user, chat, _text)
        else:
            banned = await self._enforce_first_message_score(message, context, user, chat, _text)
        if banned:
            return True
        if not profile_fallback:
            await self._remember_cleared_text(message, user, chat)
        return False

    async def _remember_cleared_text(self, message: Message, user: User, chat: Chat) -> None:
        text = plain_message_text(message)
        if not text or not self.db.has_clef_message_scored(chat.id, user.id):
            return
        try:
            await self.variant.observe(
                chat_id=chat.id, user_id=user.id, message_id=message.message_id, text=text
            )
        except Exception as exc:
            logger.error(f"clef variant: 记录首条骨架失败: {type(exc).__name__}")

    def _log_message_skip(
        self,
        chat_id: int | None,
        user_id: int | None,
        reason: str,
        *,
        message: Message | None = None,
    ) -> None:
        extra = ""
        if message is not None:
            meta = sticker_metadata_for_log(message)
            if meta is not None:
                extra = f" sticker_meta={meta}"
        logger.debug(
            f"clef: 跳过消息评分 chat_id={chat_id} user_id={user_id} reason={reason}{extra}"
        )

    def _message_scoring_skip_reason(self, chat_id: int, user_id: int) -> Optional[str]:
        """若本条不应再送 clef 消息评分，返回原因；否则 None。"""
        record = self.db.get_clef_scored_user(chat_id, user_id)
        join_profile_scored_at = record.get("join_profile_scored_at") if record else None
        message_scored_at = record.get("message_scored_at") if record else None
        score_count = int((record or {}).get("message_score_count") or 0)
        window_hours = Config.CLEF_NEW_MEMBER_WINDOW_HOURS
        max_messages = Config.CLEF_NEW_MEMBER_MAX_MESSAGES

        if not join_profile_scored_at:
            if message_scored_at:
                return "老成员或无入群评分记录，首条已评分"
            return None

        if window_hours == 0:
            if message_scored_at:
                return "CLEF_NEW_MEMBER_WINDOW_HOURS=0，仅评首条且已评分"
            return None

        if not self.db.is_within_clef_new_member_window(chat_id, user_id, window_hours):
            if not message_scored_at:
                return None
            return f"超出新成员评分窗口期({window_hours}h)"

        if max_messages > 0 and score_count >= max_messages:
            return f"已达新成员窗口内最大评分次数({max_messages})"

        return None

    async def _review_scored_variant(
        self, message: Message, context: ContextTypes.DEFAULT_TYPE
    ) -> bool:
        """已评过首条的用户，证据够时只复评当前这条。"""
        chat_id = getattr(getattr(message, "chat", None), "id", None)
        sender = ordinary_user(message) if message is not None else None
        user_id = sender.id if sender is not None else None

        if message is None or getattr(message, "chat", None) is None:
            return False
        if self.variant.mode_for(message.chat.id) == "off":
            self._log_message_skip(chat_id, user_id, "变体复评未开启(CLEF_VARIANT_MODE=off)")
            return False
        subject = self._first_message_subject(message)
        if subject is None:
            self._log_message_skip(chat_id, user_id, "变体路径无可评分用户或正文")
            return False
        user, chat, text = subject
        if not text:
            self._log_message_skip(chat.id, user.id, "变体路径消息无文本")
            return False
        if not self.db.has_clef_message_scored(chat.id, user.id):
            self._log_message_skip(chat.id, user.id, "变体路径首条尚未完成评分")
            return False
        if await self._is_admin(chat.id, user.id, context):
            self._log_message_skip(chat.id, user.id, "变体路径跳过管理员")
            return False

        async def _bio() -> str:
            return await self._fetch_bio(user.id, context)

        decision = await self.variant.consider(
            chat_id=chat.id,
            user_id=user.id,
            message_id=message.message_id,
            nickname=display_name(user),
            text=text,
            bio_provider=_bio,
        )
        if decision.action != "ban" or decision.is_ad is None:
            self._log_message_skip(chat.id, user.id, "变体复评未达封禁决策")
            return False
        if decision.is_ad < self.variant.threshold():
            self._log_message_skip(
                chat.id,
                user.id,
                f"变体复评 is_ad 低于阈值({decision.is_ad:.4f})",
            )
            return False
        return await self._ban_variant_message(
            message, context, user, chat, decision.is_ad, decision.risk or 0.0
        )

    def _first_message_subject(self, message: Message) -> Optional[tuple[User, Chat, str]]:
        """返回 (user, chat, 原文)。原文可为空，留给贴纸包标题。不符合则 None。"""
        if not self.enabled:
            return None
        if message is None or message.chat is None:
            return None
        # 伪造的 from（777000 / 匿名管理员 / 频道身份）不能当作首条消息的用户。
        user = ordinary_user(message)
        if user is None or user.is_bot:
            return None

        chat = message.chat

        text = plain_message_text(message)
        if text or sticker_set_name(message):
            return user, chat, text
        return None

    async def _prepare_first_message(
        self, message: Message, context: ContextTypes.DEFAULT_TYPE
    ) -> Optional[tuple[User, Chat, str, bool]]:
        """解析出要评分的正文。跳过时返回 None，且不标记已评分。"""
        chat_id = getattr(getattr(message, "chat", None), "id", None)
        sender = ordinary_user(message) if message is not None else None
        user_id = sender.id if sender is not None else None

        if not self.enabled:
            self._log_message_skip(chat_id, user_id, "clef 未启用", message=message)
            return None
        if message is None or message.chat is None:
            self._log_message_skip(chat_id, user_id, "消息无效", message=message)
            return None
        user = ordinary_user(message)
        if user is None or user.is_bot:
            self._log_message_skip(chat_id, user_id, "无可评分正文或非普通用户", message=message)
            return None
        chat = message.chat

        if await self._is_admin(chat.id, user.id, context):
            self._log_message_skip(chat.id, user.id, "管理员消息", message=message)
            return None
        skip = self._message_scoring_skip_reason(chat.id, user.id)
        if skip:
            self._log_message_skip(chat.id, user.id, skip, message=message)
            return None

        text = plain_message_text(message)
        if text:
            return user, chat, message_text_for_scoring(message, text), False

        if sticker_set_name(message):
            sticker_body = await self._sticker_message_text(message, context)
            if sticker_body:
                return user, chat, message_text_for_scoring(message, sticker_body), False

        if profile_fallback_applicable(message):
            if self.db.has_clef_message_scored(chat.id, user.id):
                self._log_message_skip(
                    chat.id,
                    user.id,
                    "首条已评分，跳过资料回退",
                    message=message,
                )
                return None
            if self._profile_fallback_dedup.recently_scored(chat.id, user.id):
                self._log_message_skip(
                    chat.id,
                    user.id,
                    "资料回退评分短时去重",
                    message=message,
                )
                return None
            placeholder = profile_fallback_placeholder(message)
            return user, chat, placeholder, True

        self._log_message_skip(
            chat.id,
            user.id,
            "无可评分正文或非普通用户",
            message=message,
        )
        return None

    async def _sticker_message_text(
        self, message: Message, context: ContextTypes.DEFAULT_TYPE
    ) -> str:
        """无字贴纸：用包标题当正文。拿不到标题则空串（fail-open）。"""
        set_name = sticker_set_name(message)
        title = await lookup_sticker_set_title(context.bot, set_name)
        if not title:
            return ""
        logger.debug(f"clef: 贴纸包标题作为首条正文 set={set_name}")
        return format_sticker_set_message(title, set_name)

    async def _enforce_first_message_score(
        self,
        message: Message,
        context: ContextTypes.DEFAULT_TYPE,
        user: User,
        chat: Chat,
        text: str,
    ) -> bool:
        """评分并按现有首条规则处理：未命中只标记消息已评分，命中则删消息并封禁。"""
        nickname = display_name(user)
        bio = await self._fetch_bio(user.id, context)
        topic = self._resolve_group_topic_for_scoring(chat)
        state = build_message_state(nickname, bio, text.strip(), group_topic=topic)
        questions = build_questions(use_group_topic=topic is not None)

        score = await self.client.score_profile(state, questions=questions)
        if score is None:
            self._log_message_skip(chat.id, user.id, "clef API 失败或超时(fail-open)")
            return False

        logger.info(
            f"[CLEF_MSG] chat={chat.id} user={user.id} "
            f"is_ad={score.is_ad:.4f} risk={score.risk_score:.4f}"
        )

        if not score.should_auto_kick():
            self.db.record_clef_message_score_success(chat.id, user.id)
            return False

        try:
            await message.delete()
            logger.info(f"clef: 已删除首条广告消息 message_id={message.message_id}")
        except Exception as e:
            logger.error(f"clef: 删除消息失败: {e}", exc_info=True)

        banned = await self._ban_user(
            context=context,
            chat=chat,
            user=user,
            score=score,
            content=text[:200],
            reason=(
                f"clef-flash 首条消息检测命中 "
                f"(is_ad={score.is_ad:.3f}, risk={score.risk_score:.2f})"
            ),
            action_type="clef_message_ban",
        )
        if banned:
            self.db.record_clef_message_score_success(chat.id, user.id)
            self._mark_both_scored(chat.id, user.id)
        return banned

    async def _enforce_profile_fallback_score(
        self,
        message: Message,
        context: ContextTypes.DEFAULT_TYPE,
        user: User,
        chat: Chat,
        placeholder: str,
    ) -> bool:
        """无正文贴纸/动图：用资料 + 占位消息评分；未命中不消耗首条评分资格。"""
        nickname = display_name(user)
        bio = await self._fetch_bio(user.id, context)
        topic = self._resolve_group_topic_for_scoring(chat)
        state = build_message_state(
            nickname,
            bio,
            placeholder,
            group_topic=topic,
            username=getattr(user, "username", None),
            include_username=True,
        )
        questions = build_questions(use_group_topic=topic is not None)

        score = await self.client.score_profile(state, questions=questions)
        if score is None:
            self._log_message_skip(
                chat.id,
                user.id,
                "clef API 失败或超时(fail-open)",
                message=message,
            )
            return False

        self._profile_fallback_dedup.remember(chat.id, user.id)

        logger.info(
            f"[CLEF_MSG_PROFILE] chat={chat.id} user={user.id} "
            f"is_ad={score.is_ad:.4f} risk={score.risk_score:.4f} "
            f"placeholder={placeholder!r}"
        )

        if not score.should_auto_kick():
            return False

        try:
            await message.delete()
            logger.info(f"clef: 已删除资料回退命中消息 message_id={message.message_id}")
        except Exception as e:
            logger.error(f"clef: 删除消息失败: {e}", exc_info=True)

        banned = await self._ban_user(
            context=context,
            chat=chat,
            user=user,
            score=score,
            content=placeholder,
            reason=(
                f"clef-flash 资料回退检测命中 "
                f"(is_ad={score.is_ad:.3f}, risk={score.risk_score:.2f})"
            ),
            action_type="clef_message_ban",
        )
        if banned:
            self.db.record_clef_message_score_success(chat.id, user.id)
            self._mark_both_scored(chat.id, user.id)
        return banned

    async def _ban_variant_message(
        self,
        message: Message,
        context: ContextTypes.DEFAULT_TYPE,
        user: User,
        chat: Chat,
        is_ad: float,
        risk: float,
    ) -> bool:
        """处罚当前消息。日志和封禁记录不保存正文。"""
        try:
            await message.delete()
            logger.info(f"clef variant: 已删除当前消息 message_id={message.message_id}")
        except Exception as exc:
            logger.error(f"clef variant: 删除消息失败: {type(exc).__name__}")
        banned = await self._ban_user(
            context=context,
            chat=chat,
            user=user,
            score=ClefScore(is_ad=is_ad, risk_score=risk),
            content="variant_review",
            reason=f"clef-flash 变体复评当前消息命中 (is_ad={is_ad:.3f})",
            action_type="clef_variant_ban",
        )
        if banned:
            self._mark_both_scored(chat.id, user.id)
        return banned

    def _mark_both_scored(self, chat_id: int, user_id: int) -> None:
        """封禁已经做出，两条路径都不再打分（仅消息/变体封禁，不启用新成员窗口锚点）。"""
        self._mark_ban_paths_closed(chat_id, user_id, from_join_profile=False)

    def _mark_ban_paths_closed(
        self, chat_id: int, user_id: int, *, from_join_profile: bool
    ) -> None:
        if from_join_profile:
            self.db.mark_clef_join_scored(chat_id, user_id)
        else:
            self.db.mark_clef_join_scored_for_rejoin_block(chat_id, user_id)
        self.db.mark_clef_message_scored(chat_id, user_id)

    async def _ban_user(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat: Chat,
        user: User,
        score: ClefScore,
        content: str,
        reason: str,
        action_type: str,
    ) -> bool:
        """Telegram 本群封禁并写封禁/操作日志。封禁成功返回 True。"""
        if is_service_user_id(user.id):
            logger.warning(f"clef: 拒绝封禁服务身份 user={user.id}")
            return False

        try:
            await context.bot.ban_chat_member(chat_id=chat.id, user_id=user.id)
        except Exception as e:
            logger.error(f"clef: 封禁用户失败 user={user.id}: {e}", exc_info=True)
            return False

        self.db.add_ban_record(
            chat_id=chat.id,
            user_id=user.id,
            reason=reason,
            banned_by=context.bot.id,
        )
        self.db.add_action_log(
            chat_id=chat.id,
            action_type=action_type,
            user_id=user.id,
            target_content=content,
            reason=reason,
        )
        logger.info(
            f"[CLEF_BAN] action={action_type} chat={chat.id} user={user.id} "
            f"is_ad={score.is_ad:.4f} risk={score.risk_score:.4f}"
        )
        return True

    def _resolve_group_topic_for_scoring(self, chat: Chat) -> Optional[str]:
        """仅从群标题推导 F2 群主题；看不出主题时 None（保持 v4.2）。不调用 getChat。"""
        title = (getattr(chat, "title", None) or "").strip()
        hit, cached = read_cached_group_topic(chat.id, title)
        if hit:
            return cached
        topic = derive_group_topic(title)
        put_cached_group_topic(chat.id, title, topic)
        return topic

    async def _fetch_bio(self, user_id: int, context: ContextTypes.DEFAULT_TYPE) -> str:
        """尝试通过 get_chat 拉取用户简介；失败则空串。"""
        try:
            chat = await context.bot.get_chat(user_id)
            bio = getattr(chat, "bio", None) or ""
            return str(bio).strip()
        except Exception as e:
            logger.debug(f"clef: 无法获取用户简介 user={user_id}: {e}")
            return ""

    async def _is_admin(
        self, chat_id: int, user_id: int, context: ContextTypes.DEFAULT_TYPE
    ) -> bool:
        """检查是否为群管理员/群主。"""
        try:
            member = await context.bot.get_chat_member(chat_id, user_id)
            return member.status in (
                ChatMemberStatus.ADMINISTRATOR,
                ChatMemberStatus.OWNER,
                "administrator",
                "creator",
            )
        except Exception as e:
            logger.debug(f"clef: 检查管理员失败: {e}")
            return False
