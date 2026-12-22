"""群内联系人名片 clef 检测。"""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram import User

from handlers.clef_handler import (
    _VCARD_TEL_LINE,
    build_message_state,
    format_contact_share_text,
)

CHAT_ID = -100888001
USER_ID = 88001
SPAM_NAME = "出售精仿假钞🔞面交"
SPAM_PHONE = "+44 78 5994 9256"


def _contact(
    *,
    first_name: str | None = SPAM_NAME,
    last_name: str | None = None,
    phone_number: str | None = SPAM_PHONE,
    vcard: str | None = None,
):
    return SimpleNamespace(
        first_name=first_name,
        last_name=last_name,
        phone_number=phone_number,
        vcard=vcard,
    )


def _assert_no_phone_in_scoring_text(text: str, phone: str) -> None:
    assert "手机号" not in text
    if phone:
        assert phone not in text
    for line in text.splitlines():
        assert not _VCARD_TEL_LINE.match(line.strip()), line


class TestFormatContactShareText:
    def test_spam_like_production_card_name_only(self):
        text = format_contact_share_text(_contact())
        assert text.startswith("分享联系人")
        assert SPAM_NAME in text
        _assert_no_phone_in_scoring_text(text, SPAM_PHONE)

    def test_first_and_last_name_without_phone_number(self):
        phone = "+8613800000000"
        text = format_contact_share_text(
            _contact(first_name="张", last_name="三", phone_number=phone)
        )
        assert "姓名：张 三" in text
        _assert_no_phone_in_scoring_text(text, phone)

    def test_phone_only_skips_scoring(self):
        assert (
            format_contact_share_text(
                _contact(first_name=None, last_name=None, phone_number="+123")
            )
            == ""
        )

    def test_name_only_still_scored(self):
        text = format_contact_share_text(_contact(phone_number=None))
        assert SPAM_NAME in text
        _assert_no_phone_in_scoring_text(text, "")

    def test_empty_contact_fields(self):
        assert (
            format_contact_share_text(_contact(first_name=None, last_name=None, phone_number=None))
            == ""
        )

    def test_none_contact(self):
        assert format_contact_share_text(None) == ""

    def test_vcard_appended_when_not_redundant(self):
        extra = "ORG:Spam Ltd;NOTE:buy now"
        text = format_contact_share_text(_contact(vcard=extra))
        assert "vCard：" in text
        assert "ORG:Spam Ltd" in text
        _assert_no_phone_in_scoring_text(text, SPAM_PHONE)

    def test_vcard_grouped_tel_lines_stripped(self):
        vcard = "BEGIN:VCARD\n" "item1.TEL;TYPE=CELL:+44111222333\n" "ORG:Evil Corp\n" "END:VCARD"
        text = format_contact_share_text(
            _contact(first_name=None, last_name=None, phone_number="+1", vcard=vcard)
        )
        _assert_no_phone_in_scoring_text(text, "+44111222333")
        assert "+44111222333" not in text
        assert "ORG:Evil Corp" in text

    def test_vcard_only_grouped_tel_skips_scoring(self):
        vcard = "BEGIN:VCARD\nitem1.TEL;TYPE=VOICE:+123\nEND:VCARD"
        assert (
            format_contact_share_text(
                _contact(first_name=None, last_name=None, phone_number="+123", vcard=vcard)
            )
            == ""
        )

    def test_vcard_tel_lines_stripped(self):
        vcard = (
            "BEGIN:VCARD\n"
            "FN:Spam\n"
            "TEL;TYPE=CELL:+44123456789\n"
            "TEL:+449999\n"
            "ORG:Evil Corp\n"
            "END:VCARD"
        )
        text = format_contact_share_text(
            _contact(first_name=None, last_name=None, phone_number="+1", vcard=vcard)
        )
        _assert_no_phone_in_scoring_text(text, "+44123456789")
        assert "ORG:Evil Corp" in text
        assert "+44123456789" not in text

    def test_vcard_only_tel_lines_skips_scoring(self):
        vcard = "BEGIN:VCARD\nTEL;TYPE=VOICE:+123\nEND:VCARD"
        assert (
            format_contact_share_text(
                _contact(first_name=None, last_name=None, phone_number="+123", vcard=vcard)
            )
            == ""
        )

    def test_long_vcard_truncated(self):
        long_body = "NOTE:" + ("X" * 800)
        text = format_contact_share_text(_contact(vcard=long_body))
        assert "…" in text
        assert len(text) < 900


def _clef_handler(temp_db_path, score=None):
    from database.models import DatabaseManager
    from handlers.clef_handler import ClefHandler
    from services.clef_client import ClefClient

    db = DatabaseManager(db_path=temp_db_path)
    client = ClefClient(account_id="a", api_token="t", enabled=True)
    client.score_profile = AsyncMock(return_value=score)
    return db, client, ClefHandler(db=db, client=client)


def _group_message(*, contact=None, user_id=USER_ID, text=None):
    message = MagicMock()
    message.from_user = User(
        id=user_id, is_bot=False, first_name="Member", last_name=None, username="m"
    )
    message.chat = MagicMock()
    message.chat.id = CHAT_ID
    message.chat.type = "supergroup"
    message.message_id = 42
    message.text = text
    message.caption = None
    message.sticker = None
    message.contact = contact
    message.forward_origin = None
    message.reply_markup = None
    message.delete = AsyncMock()

    context = MagicMock()
    context.bot.id = 1
    context.bot.get_chat = AsyncMock(side_effect=Exception("no bio"))
    context.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))
    context.bot.ban_chat_member = AsyncMock()
    return message, context


@contextmanager
def _clef_enabled():
    with patch("handlers.clef_handler.Config") as cfg:
        cfg.CLEF_ENABLED = True
        yield cfg


@pytest.mark.asyncio
class TestCheckContactMessage:
    async def test_new_member_spam_contact_bans(self, temp_db_path):
        from services.clef_client import ClefScore

        db, client, handler = _clef_handler(temp_db_path, ClefScore(0.91, 2.5))
        message, context = _group_message(contact=_contact())

        with _clef_enabled():
            hit = await handler.check_contact_message(message, context)

        assert hit is True
        client.score_profile.assert_awaited_once()
        message_body = client.score_profile.await_args.args[0].split("消息：", 1)[1]
        _assert_no_phone_in_scoring_text(message_body, SPAM_PHONE)
        message.delete.assert_awaited()
        context.bot.ban_chat_member.assert_awaited()
        logs = db.get_action_logs(CHAT_ID, limit=3)
        assert logs and logs[0]["action_type"] == "clef_contact_ban"
        assert "联系人名片" in logs[0]["reason"]

    async def test_scored_member_spam_contact_still_bans(self, temp_db_path):
        from services.clef_client import ClefScore

        db, client, handler = _clef_handler(temp_db_path, ClefScore(0.95, 3.0))
        db.mark_clef_message_scored(CHAT_ID, USER_ID)
        message, context = _group_message(contact=_contact())

        with _clef_enabled():
            hit = await handler.check_contact_message(message, context)

        assert hit is True
        client.score_profile.assert_awaited_once()
        context.bot.ban_chat_member.assert_awaited()

    async def test_normal_contact_pass_without_message_scored(self, temp_db_path):
        from services.clef_client import ClefScore

        db, client, handler = _clef_handler(temp_db_path, ClefScore(0.1, 0.2))
        message, context = _group_message(
            contact=_contact(first_name="Alice", phone_number="+441234")
        )

        with _clef_enabled():
            hit = await handler.check_contact_message(message, context)

        assert hit is False
        assert db.has_clef_message_scored(CHAT_ID, USER_ID) is False
        message.delete.assert_not_awaited()
        context.bot.ban_chat_member.assert_not_awaited()

    async def test_phone_only_contact_skips_clef(self, temp_db_path):
        _db, client, handler = _clef_handler(temp_db_path)
        message, context = _group_message(
            contact=_contact(first_name=None, last_name=None, phone_number="+999")
        )

        with _clef_enabled():
            hit = await handler.check_contact_message(message, context)

        assert hit is False
        client.score_profile.assert_not_awaited()

    async def test_admin_contact_skipped(self, temp_db_path):
        from services.clef_client import ClefScore

        _db, client, handler = _clef_handler(temp_db_path, ClefScore(0.99, 3.0))
        message, context = _group_message(contact=_contact())
        context.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))

        with _clef_enabled():
            hit = await handler.check_contact_message(message, context)

        assert hit is False
        client.score_profile.assert_not_awaited()

    async def test_state_uses_message_profile_prompt(self, temp_db_path):
        from services.clef_client import ClefScore

        _db, client, handler = _clef_handler(temp_db_path, ClefScore(0.2, 0.1))
        body = format_contact_share_text(_contact())
        message, context = _group_message(contact=_contact())

        with _clef_enabled():
            await handler.check_contact_message(message, context)

        from services.clef_prompt import build_questions

        client.score_profile.assert_awaited_once_with(
            build_message_state("Member", "", body),
            questions=build_questions(use_group_topic=False),
        )
        _assert_no_phone_in_scoring_text(body, SPAM_PHONE)

    async def test_clef_failure_fail_open(self, temp_db_path):
        db, client, handler = _clef_handler(temp_db_path, None)
        message, context = _group_message(contact=_contact())

        with _clef_enabled():
            hit = await handler.check_contact_message(message, context)

        assert hit is False
        assert db.has_clef_message_scored(CHAT_ID, USER_ID) is False

    async def test_no_contact_returns_false(self, temp_db_path):
        _db, client, handler = _clef_handler(temp_db_path)
        message, context = _group_message(contact=None)

        with _clef_enabled():
            hit = await handler.check_contact_message(message, context)

        assert hit is False
        client.score_profile.assert_not_awaited()
