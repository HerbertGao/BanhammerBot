"""首条 clef 评分：inline 按钮文案与转发来源并入消息正文。"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram import (
    Chat,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MessageOriginChannel,
    MessageOriginHiddenUser,
    MessageOriginUser,
    User,
)

from handlers.clef_handler import (
    build_message_state,
    forward_origin_display_name,
    inline_button_texts,
    message_text_for_scoring,
)

CHAT_ID = -100777
NOW = datetime.now(timezone.utc)


def _message(*, text="58456518451", reply_markup=None, forward_origin=None):
    message = MagicMock()
    message.text = text
    message.caption = None
    message.reply_markup = reply_markup
    message.forward_origin = forward_origin
    return message


class TestInlineButtonTexts:
    def test_collects_labels_in_row_order(self):
        markup = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("网逃人车轨迹微信查档", url="https://example.com/a")],
                [
                    InlineKeyboardButton("查人定位开房司法", url="https://example.com/b"),
                    InlineKeyboardButton("   ", url="https://example.com/c"),
                ],
            ]
        )
        assert inline_button_texts(_message(reply_markup=markup)) == [
            "网逃人车轨迹微信查档",
            "查人定位开房司法",
        ]

    def test_ignores_non_inline_markup(self):
        assert inline_button_texts(_message(reply_markup=SimpleNamespace(keyboard=()))) == []


class TestForwardOriginDisplayName:
    def test_hidden_user_name(self):
        origin = MessageOriginHiddenUser(date=NOW, sender_user_name="帽子路线查/人查/档")
        assert forward_origin_display_name(_message(forward_origin=origin)) == "帽子路线查/人查/档"

    def test_channel_title(self):
        channel = Chat(id=-1001, type="channel", title="广告频道")
        origin = MessageOriginChannel(date=NOW, chat=channel, message_id=9)
        assert forward_origin_display_name(_message(forward_origin=origin)) == "广告频道"

    def test_user_origin_uses_display_name(self):
        sender = User(id=42, is_bot=False, first_name="Fried", last_name="Tomatoes")
        origin = MessageOriginUser(date=NOW, sender_user=sender)
        assert forward_origin_display_name(_message(forward_origin=origin)) == "Fried Tomatoes"


class TestMessageTextForScoring:
    def test_body_only_when_no_extras(self):
        assert message_text_for_scoring(_message(), "58456518451") == "58456518451"

    def test_production_like_forward_and_buttons(self):
        buttons = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("网逃人车轨迹微信查档", url="https://example.com/1")],
                [InlineKeyboardButton("查人定位开房司法", url="https://example.com/2")],
                [InlineKeyboardButton("飞火记录护照实名电销数据", url="https://example.com/3")],
                [InlineKeyboardButton("婚姻外卖地址快递地址", url="https://example.com/4")],
                [InlineKeyboardButton("查档业务点此联系负责人", url="https://example.com/5")],
            ]
        )
        origin = MessageOriginHiddenUser(date=NOW, sender_user_name="帽子路线查/人查/档")
        message = _message(reply_markup=buttons, forward_origin=origin)
        enriched = message_text_for_scoring(message, "58456518451")
        assert enriched.startswith("58456518451\n")
        assert "转发来源：帽子路线查/人查/档" in enriched
        assert "按钮：网逃人车轨迹微信查档 https://example.com/1" in enriched
        assert "查档业务点此联系负责人 https://example.com/5" in enriched


@contextmanager
def _clef_enabled():
    with (
        patch("handlers.clef_handler.Config") as cfg,
        patch("services.clef_client.Config.CLEF_AUTO_KICK_THRESHOLD", 0.85),
    ):
        cfg.CLEF_ENABLED = True
        yield cfg


def _handler(db_path, score=None):
    from database.models import DatabaseManager
    from handlers.clef_handler import ClefHandler
    from services.clef_client import ClefClient

    db = DatabaseManager(db_path=db_path)
    client = ClefClient(account_id="a", api_token="t", enabled=True)
    client.score_profile = AsyncMock(return_value=score)
    return db, client, ClefHandler(db=db, client=client)


def _group_message(**kwargs):
    message = MagicMock()
    message.from_user = MagicMock()
    message.from_user.id = 901
    message.from_user.is_bot = False
    message.from_user.first_name = "Fried"
    message.from_user.last_name = "Green Tomatoes"
    message.from_user.username = None
    message.from_user.mention_html = MagicMock(return_value="u")
    message.chat = MagicMock()
    message.chat.id = CHAT_ID
    message.chat.title = "G"
    message.caption = None
    message.sticker = None
    message.message_id = 3
    message.delete = AsyncMock()
    message.text = kwargs.get("text", "58456518451")
    message.reply_markup = kwargs.get("reply_markup")
    message.forward_origin = kwargs.get("forward_origin")

    context = MagicMock()
    context.bot.id = 1
    context.bot.get_chat = AsyncMock(side_effect=Exception("no bio"))
    context.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))
    context.bot.ban_chat_member = AsyncMock()
    context.bot.send_message = AsyncMock()
    return message, context


@pytest.mark.asyncio
class TestClefFirstMessageEnrichedScoring:
    async def test_score_profile_receives_buttons_and_forward(self, temp_db_path):
        from services.clef_client import ClefScore

        buttons = InlineKeyboardMarkup(
            [[InlineKeyboardButton("网逃人车轨迹微信查档", url="https://example.com/1")]]
        )
        origin = MessageOriginHiddenUser(date=NOW, sender_user_name="帽子路线查/人查/档")
        message, context = _group_message(reply_markup=buttons, forward_origin=origin)
        enriched = message_text_for_scoring(message, message.text)
        _db, client, handler = _handler(temp_db_path, ClefScore(0.92, 2.0))

        with _clef_enabled():
            hit = await handler.check_first_message(message, context)

        assert hit is True
        from services.clef_prompt import build_questions

        client.score_profile.assert_awaited_once_with(
            build_message_state("Fried Green Tomatoes", "", enriched),
            questions=build_questions(use_group_topic=False),
        )
