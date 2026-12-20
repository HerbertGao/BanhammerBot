"""服务身份、频道代发与 clef 路径（无黑名单）。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram import Update, User

from utils.telegram_identity import (
    GROUP_ANONYMOUS_BOT_ID,
    TELEGRAM_SERVICE_USER_ID,
    is_service_user_blacklist,
    ordinary_user,
)

GROUP_ID = -100424242001
CHANNEL_A = -100900001
REAL_USER_ID = 555001
AD_TEXT = "虚构广告：加群看项目"
NORMAL_TEXT = "虚构的正常频道更新"


def _user(user_id: int, *, is_bot: bool = False, first_name: str = "User") -> User:
    return User(id=user_id, first_name=first_name, is_bot=is_bot, username=f"u{user_id}")


def _message(
    *,
    user_id: int | None,
    text: str = NORMAL_TEXT,
    is_bot: bool = False,
    first_name: str = "User",
    sender_chat_id: int | None = None,
    automatic: bool = False,
):
    message = MagicMock()
    message.chat = MagicMock()
    message.chat.id = GROUP_ID
    message.chat.title = "Fiction Group"
    message.message_id = 1000 + (user_id or 0)
    message.text = text
    message.caption = None
    message.via_bot = None
    message.sticker = None
    message.animation = None
    message.delete = AsyncMock()
    message.is_automatic_forward = automatic
    message.forward_origin = None
    message.sender_chat = (
        None if sender_chat_id is None else SimpleNamespace(id=sender_chat_id, type="channel")
    )
    message.from_user = (
        None if user_id is None else _user(user_id, is_bot=is_bot, first_name=first_name)
    )
    return message


def _context():
    context = MagicMock()
    context.bot.id = 1
    context.bot.ban_chat_member = AsyncMock()
    context.bot.get_chat = AsyncMock(side_effect=Exception("no bio"))
    context.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))
    return context


def _clef_handler(temp_db_path, score=None):
    from database.models import DatabaseManager
    from handlers.clef_handler import ClefHandler
    from services.clef_client import ClefClient

    db = DatabaseManager(db_path=temp_db_path)
    client = ClefClient(account_id="a", api_token="t", enabled=True)
    client.score_profile = AsyncMock(return_value=score)
    return db, ClefHandler(db=db, client=client), client


class TestOrdinaryUser:
    def test_service_ids_are_not_users(self):
        assert ordinary_user(_message(user_id=TELEGRAM_SERVICE_USER_ID, automatic=True)) is None
        assert ordinary_user(_message(user_id=GROUP_ANONYMOUS_BOT_ID, is_bot=True)) is None

    def test_real_user_stays_accountable(self):
        assert ordinary_user(_message(user_id=REAL_USER_ID, text=AD_TEXT)).id == REAL_USER_ID

    def test_threshold_and_prompt_stay(self):
        from config import Config
        from services import clef_prompt
        from services.clef_client import ClefScore

        assert Config.CLEF_AUTO_KICK_THRESHOLD == 0.80
        assert clef_prompt.__doc__ and "v4.2" in clef_prompt.__doc__
        assert ClefScore(0.80, 1.0).should_auto_kick() is True
        assert ClefScore(0.7999, 1.0).should_auto_kick() is False
        assert is_service_user_blacklist("user", str(TELEGRAM_SERVICE_USER_ID)) is True


@pytest.mark.asyncio
class TestClefWithoutBlacklist:
    async def test_channel_forward_not_scored(self, temp_db_path):
        from services.clef_client import ClefScore

        _db, clef, client = _clef_handler(temp_db_path, ClefScore(0.91, 2.5))
        context = _context()
        msg = _message(
            user_id=TELEGRAM_SERVICE_USER_ID,
            text=AD_TEXT,
            automatic=True,
            sender_chat_id=CHANNEL_A,
        )
        with patch("handlers.clef_handler.Config") as cfg:
            cfg.CLEF_ENABLED = True
            assert await clef.check_first_message(msg, context) is False

        client.score_profile.assert_not_awaited()
        context.bot.ban_chat_member.assert_not_awaited()

    async def test_real_user_ad_bans_without_db_blacklist(self, temp_db_path):
        from helpers import configure_clef_config_mock

        from database.models import DatabaseManager
        from handlers.clef_handler import ClefHandler
        from services.clef_client import ClefClient, ClefScore

        client = ClefClient(account_id="a", api_token="t", enabled=True)
        client.score_profile = AsyncMock(side_effect=[ClefScore(0.80, 2.0), ClefScore(0.10, 0.5)])
        db = DatabaseManager(temp_db_path)
        clef = ClefHandler(db=db, client=client)
        context = _context()
        first = _message(user_id=REAL_USER_ID, text=AD_TEXT)

        with (
            patch("handlers.clef_handler.Config") as cfg,
            patch("services.clef_client.Config.CLEF_AUTO_KICK_THRESHOLD", 0.8),
        ):
            configure_clef_config_mock(cfg)
            assert await clef.check_first_message(first, context) is True

        context.bot.ban_chat_member.assert_awaited()
        assert db.has_clef_message_scored(GROUP_ID, REAL_USER_ID) is True
        second = _message(user_id=REAL_USER_ID, text="第二条")
        with (
            patch("handlers.clef_handler.Config") as cfg,
            patch("services.clef_client.Config.CLEF_AUTO_KICK_THRESHOLD", 0.8),
        ):
            configure_clef_config_mock(cfg)
            assert await clef.check_first_message(second, context) is False
        assert client.score_profile.await_count == 2

    async def test_ban_user_refuses_service_identity(self, temp_db_path):
        from services.clef_client import ClefScore

        _db, clef, _client = _clef_handler(temp_db_path)
        context = _context()
        chat = SimpleNamespace(id=GROUP_ID, title="Fiction Group")
        user = _user(TELEGRAM_SERVICE_USER_ID, first_name="Telegram")

        banned = await clef._ban_user(
            context=context,
            chat=chat,
            user=user,
            score=ClefScore(0.91, 2.5),
            content="fiction",
            reason="should not run",
            action_type="clef_message_ban",
        )

        assert banned is False
        context.bot.ban_chat_member.assert_not_awaited()

    async def test_handle_message_skips_channel_post(self, temp_db_path):
        from bot import BanhammerBot
        from services.clef_client import ClefScore

        with patch("bot.Config") as mock_config:
            mock_config.BOT_TOKEN = "test_token"
            mock_config.LOG_LEVEL = "INFO"
            mock_config.CLEF_AUTO_KICK_THRESHOLD = 0.8
            bot = BanhammerBot()
            bot.db.db_path = temp_db_path
            bot.db.init_database()
            bot.clef_handler.client.score_profile = AsyncMock(return_value=ClefScore(0.91, 2.5))
            message = _message(
                user_id=TELEGRAM_SERVICE_USER_ID,
                text=NORMAL_TEXT,
                automatic=True,
                sender_chat_id=CHANNEL_A,
            )
            update = MagicMock(spec=Update)
            update.message = message
            context = _context()
            with patch("handlers.clef_handler.Config") as cfg:
                cfg.CLEF_ENABLED = True
                await bot._handle_message(update, context)
            bot.clef_handler.client.score_profile.assert_not_awaited()
