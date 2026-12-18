"""Guest bot 召唤广告拦截测试。"""

from datetime import datetime, timezone
from types import MappingProxyType
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram import Chat, InlineKeyboardButton, InlineKeyboardMarkup, Message, Update, User
from telegram.constants import ChatMemberStatus
from telegram.ext import Application, ApplicationHandlerStop, ExtBot

from bot import BanhammerBot
from handlers.guest_bot_handler import (
    GuestBotHandler,
    guest_reply_body,
    guest_reply_state,
    guest_reply_state_from_body,
)
from services.clef_client import ClefScore
from services.clef_prompt import build_context_questions
from utils.guest_bot_message import (
    guest_bot_caller_user,
    guest_bot_reply_filter,
    guest_query_id,
    is_guest_bot_reply,
    summon_message_id,
)
from utils.telegram_identity import GROUP_ANONYMOUS_BOT_ID


def _guest_reply_message(
    *,
    caller_id: int = 501,
    chat_id: int = -100123,
    guest_message_id: int = 99,
    summon_id: int | None = 55,
    admin_caller: bool = False,
) -> Message:
    guest_bot = User(id=900001, first_name="AdBot", is_bot=True, username="adbot")
    caller = User(id=caller_id, first_name="Caller", is_bot=False)
    chat = Chat(id=chat_id, type="supergroup")

    message = MagicMock(spec=Message)
    message.message_id = guest_message_id
    message.chat = chat
    message.from_user = guest_bot
    message.via_bot = None
    message.guest_query_id = "guest-query-abc"
    message.guest_bot_caller_user = caller
    message.guest_bot_caller_chat = chat
    message.api_kwargs = {}
    message.reply_to_message = None
    message.external_reply = None
    message.text = "优惠链接 https://spam.example"
    message.caption = None
    message.reply_markup = None

    if summon_id is not None:
        summon = MagicMock(spec=Message)
        summon.message_id = summon_id
        summon.chat = chat
        message.reply_to_message = summon

    return message


class TestGuestBotMessageHelpers:
    def test_reads_guest_fields_from_mapping_proxy_api_kwargs(self):
        caller = User(id=43, first_name="U", is_bot=False)
        message = MagicMock(spec=Message)
        message.from_user = User(id=1, first_name="B", is_bot=True)
        message.via_bot = None
        message.guest_query_id = None
        message.guest_bot_caller_user = None
        message.api_kwargs = MappingProxyType(
            {
                "guest_query_id": "q-proxy",
                "guest_bot_caller_user": caller.to_dict(),
            }
        )

        assert guest_query_id(message) == "q-proxy"
        assert guest_bot_caller_user(message).id == 43
        assert is_guest_bot_reply(message) is True

    def test_reads_guest_fields_from_api_kwargs(self):
        caller = User(id=42, first_name="U", is_bot=False)
        message = MagicMock(spec=Message)
        message.from_user = User(id=1, first_name="B", is_bot=True)
        message.via_bot = None
        message.guest_query_id = None
        message.guest_bot_caller_user = None
        message.api_kwargs = {
            "guest_query_id": "q-1",
            "guest_bot_caller_user": caller.to_dict(),
        }

        assert guest_query_id(message) == "q-1"
        assert guest_bot_caller_user(message).id == 42
        assert is_guest_bot_reply(message) is True

    def test_summon_message_id_from_external_reply_dict(self):
        chat = Chat(id=-100, type="supergroup")
        message = MagicMock(spec=Message)
        message.chat = chat
        message.reply_to_message = None
        message.external_reply = None
        message.api_kwargs = {
            "external_reply": {"chat": {"id": -100, "type": "supergroup"}, "message_id": 77}
        }
        assert summon_message_id(message) == 77

    def test_guest_filter_matches_slash_prefixed_guest_reply(self):
        message = _guest_reply_message()
        message.text = "/start http://spam.example"
        assert guest_bot_reply_filter.filter(message) is True


class TestGuestBotHandler:
    @pytest.fixture
    def clef_client(self):
        client = MagicMock()
        client.score_profile = AsyncMock(return_value=ClefScore(is_ad=0.95, risk_score=1.0))
        return client

    @pytest.fixture
    def handler(self, clef_client):
        return GuestBotHandler(client=clef_client)

    def test_guest_reply_state_keeps_full_body_beyond_variant_limit(self):
        marker = "END_OF_SPAM_TAIL"
        body = ("x" * 450) + marker
        state = guest_reply_state_from_body(body)
        assert marker in state
        assert ("x" * 450) + marker in state

    @pytest.mark.asyncio
    async def test_guest_clef_state_keeps_button_url_after_400_chars(self):
        """变体默认 400 字截断时，第 400 字之后的按钮 URL 仍应进入 clef state。"""
        tail_url = "https://spam.example/after-char-400"
        message = _guest_reply_message()
        message.text = "a" * 420
        message.reply_markup = InlineKeyboardMarkup([[InlineKeyboardButton("领取", url=tail_url)]])
        body = await guest_reply_body(message, AsyncMock())
        assert tail_url in body
        state = guest_reply_state_from_body(body)
        assert tail_url in state
        assert "<<<CURRENT>>>" in state
        current_block = state.split("<<<CURRENT>>>", 1)[1].split("<<<END>>>", 1)[0]
        assert tail_url in current_block

    @pytest.mark.asyncio
    async def test_guest_reply_state_uses_message_body_not_caller(self):
        message = _guest_reply_message()
        message.text = "买断广告文案"
        bot = AsyncMock()
        state = await guest_reply_state(message, bot)
        assert "买断广告文案" in state
        assert "当前消息（只判断这一条）" in state
        assert "Caller" not in state

    @pytest.mark.asyncio
    async def test_guest_reply_body_includes_inline_button_urls(self):
        message = _guest_reply_message()
        message.text = None
        message.reply_markup = InlineKeyboardMarkup(
            [[InlineKeyboardButton("领取", url="https://spam.example/offer")]]
        )
        bot = AsyncMock()
        body = await guest_reply_body(message, bot)
        assert "https://spam.example/offer" in body

    @pytest.mark.asyncio
    async def test_empty_body_fail_open_without_clef(self, clef_client):
        handler = GuestBotHandler(client=clef_client)
        message = _guest_reply_message()
        message.text = None
        message.sticker = MagicMock(set_name="pack_by_name_only")
        context = MagicMock()
        context.bot = AsyncMock()
        context.bot.delete_message = AsyncMock()
        with patch(
            "handlers.guest_bot_handler.lookup_sticker_set_title",
            new_callable=AsyncMock,
            return_value="",
        ):
            assert await handler.handle(message, context) is True
        clef_client.score_profile.assert_not_awaited()
        context.bot.delete_message.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_deletes_only_guest_reply_and_permanent_ban(self, handler, clef_client):
        message = _guest_reply_message(summon_id=55)
        context = MagicMock()
        context.bot.delete_message = AsyncMock()
        context.bot.ban_chat_member = AsyncMock()
        context.bot.get_chat_member = AsyncMock(
            return_value=MagicMock(status=ChatMemberStatus.MEMBER)
        )

        handled = await handler.handle(message, context)

        assert handled is True
        clef_client.score_profile.assert_awaited_once()
        score_kwargs = clef_client.score_profile.await_args.kwargs
        assert score_kwargs.get("questions") == build_context_questions()
        context.bot.delete_message.assert_awaited_once_with(chat_id=message.chat.id, message_id=99)
        context.bot.ban_chat_member.assert_awaited_once_with(chat_id=message.chat.id, user_id=501)
        ban_kwargs = context.bot.ban_chat_member.await_args.kwargs
        assert "until_date" not in ban_kwargs

    @pytest.mark.asyncio
    async def test_clef_below_threshold_no_delete_no_ban(self, clef_client):
        clef_client.score_profile = AsyncMock(return_value=ClefScore(is_ad=0.2, risk_score=0.1))
        handler = GuestBotHandler(client=clef_client)
        message = _guest_reply_message(summon_id=55)
        context = MagicMock()
        context.bot.delete_message = AsyncMock()
        context.bot.ban_chat_member = AsyncMock()

        assert await handler.handle(message, context) is True
        context.bot.delete_message.assert_not_awaited()
        context.bot.ban_chat_member.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_clef_fail_open_no_delete_no_ban(self, clef_client):
        clef_client.score_profile = AsyncMock(return_value=None)
        handler = GuestBotHandler(client=clef_client)
        message = _guest_reply_message()
        context = MagicMock()
        context.bot.delete_message = AsyncMock()
        context.bot.ban_chat_member = AsyncMock()

        assert await handler.handle(message, context) is True
        context.bot.delete_message.assert_not_awaited()
        context.bot.ban_chat_member.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_multiple_guest_replies_scored_and_handled_individually(self, clef_client):
        clef_client.score_profile = AsyncMock(
            side_effect=[
                ClefScore(is_ad=0.95, risk_score=1.0),
                ClefScore(is_ad=0.1, risk_score=0.0),
            ]
        )
        handler = GuestBotHandler(client=clef_client)
        context = MagicMock()
        context.bot.delete_message = AsyncMock()
        context.bot.ban_chat_member = AsyncMock()
        context.bot.get_chat_member = AsyncMock(
            return_value=MagicMock(status=ChatMemberStatus.MEMBER)
        )

        first = _guest_reply_message(guest_message_id=101)
        first.from_user = User(id=900001, first_name="BotA", is_bot=True)
        second = _guest_reply_message(guest_message_id=102)
        second.from_user = User(id=900002, first_name="BotB", is_bot=True)

        await handler.handle(first, context)
        await handler.handle(second, context)

        assert clef_client.score_profile.await_count == 2
        context.bot.delete_message.assert_awaited_once_with(chat_id=first.chat.id, message_id=101)
        context.bot.ban_chat_member.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_multiple_guest_replies_each_deleted(self, handler):
        context = MagicMock()
        context.bot.delete_message = AsyncMock()
        context.bot.ban_chat_member = AsyncMock()
        context.bot.get_chat_member = AsyncMock(
            return_value=MagicMock(status=ChatMemberStatus.MEMBER)
        )

        first = _guest_reply_message(guest_message_id=101)
        first.from_user = User(id=900001, first_name="BotA", is_bot=True)
        second = _guest_reply_message(guest_message_id=102)
        second.from_user = User(id=900002, first_name="BotB", is_bot=True)

        await handler.handle(first, context)
        await handler.handle(second, context)

        assert context.bot.delete_message.await_count == 2
        context.bot.delete_message.assert_any_await(chat_id=first.chat.id, message_id=101)
        context.bot.delete_message.assert_any_await(chat_id=second.chat.id, message_id=102)

    @pytest.mark.asyncio
    async def test_admin_caller_deletes_reply_no_ban(self, handler):
        message = _guest_reply_message(summon_id=55)
        context = MagicMock()
        context.bot.delete_message = AsyncMock()
        context.bot.ban_chat_member = AsyncMock()
        context.bot.get_chat_member = AsyncMock(
            return_value=MagicMock(status=ChatMemberStatus.ADMINISTRATOR)
        )

        handled = await handler.handle(message, context)

        assert handled is True
        assert context.bot.delete_message.await_count == 1
        context.bot.delete_message.assert_awaited_once_with(chat_id=message.chat.id, message_id=99)
        context.bot.ban_chat_member.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_without_summon_link_still_bans_caller(self, handler):
        message = _guest_reply_message(summon_id=None)
        context = MagicMock()
        context.bot.delete_message = AsyncMock()
        context.bot.ban_chat_member = AsyncMock()
        context.bot.get_chat_member = AsyncMock(
            return_value=MagicMock(status=ChatMemberStatus.MEMBER)
        )

        await handler.handle(message, context)

        context.bot.delete_message.assert_awaited_once()
        context.bot.ban_chat_member.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_caller_chat_mismatch_deletes_guest_only_on_spam(self, clef_client):
        clef_client.score_profile = AsyncMock(return_value=ClefScore(is_ad=0.99, risk_score=2.0))
        handler = GuestBotHandler(client=clef_client)
        message = _guest_reply_message()
        message.guest_bot_caller_chat = Chat(id=-999, type="supergroup")
        context = MagicMock()
        context.bot.delete_message = AsyncMock()
        context.bot.ban_chat_member = AsyncMock()

        await handler.handle(message, context)

        context.bot.delete_message.assert_awaited_once()
        context.bot.ban_chat_member.assert_not_awaited()


class TestBotIntegrationGuestBot:
    @pytest.fixture
    def bot_instance(self, temp_db_path):
        with patch("bot.Config") as mock_config:
            mock_config.BOT_TOKEN = "test_token_123456"
            mock_config.LOG_LEVEL = "INFO"
            mock_config.CLEF_ENABLED = False

            bot = BanhammerBot()
            bot.db.db_path = temp_db_path
            bot.db.init_database()
            return bot

    @pytest.mark.asyncio
    async def test_non_guest_bot_message_skipped(self, bot_instance):
        update = MagicMock(spec=Update)
        update.message = MagicMock(spec=Message)
        update.message.from_user = User(id=123, first_name="OtherBot", is_bot=True)
        update.message.via_bot = None
        update.message.text = "bot noise"
        update.message.sticker = None
        update.message.animation = None
        update.message.chat = Chat(id=-100, type="supergroup")

        with patch.object(
            bot_instance.clef_handler, "check_first_message", new_callable=AsyncMock
        ) as clef_mock:
            with patch.object(
                bot_instance.admin_handler, "handle_admin_call", new_callable=AsyncMock
            ) as admin_mock:
                await bot_instance._handle_message(update, MagicMock())

        clef_mock.assert_not_awaited()
        admin_mock.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_service_bot_from_reaches_admin_call(self, bot_instance):
        update = MagicMock(spec=Update)
        update.message = MagicMock(spec=Message)
        update.message.from_user = User(
            id=GROUP_ANONYMOUS_BOT_ID,
            first_name="GroupAnonymousBot",
            is_bot=True,
        )
        update.message.text = "need @admin here"
        update.message.sticker = None
        update.message.animation = None
        update.message.chat = MagicMock()
        update.message.chat.id = -100
        update.message.chat.get_member = AsyncMock()

        with patch.object(bot_instance, "_is_admin_or_creator", return_value=False):
            with patch.object(
                bot_instance.clef_handler,
                "check_first_message",
                new_callable=AsyncMock,
                return_value=False,
            ):
                with patch.object(
                    bot_instance.admin_handler, "handle_admin_call", new_callable=AsyncMock
                ) as admin_mock:
                    await bot_instance._handle_message(update, MagicMock())

        admin_mock.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_guest_bot_reply_handler_raises_stop(self, bot_instance):
        update = MagicMock(spec=Update)
        update.message = _guest_reply_message()

        with patch.object(
            bot_instance.guest_bot_handler, "handle", new_callable=AsyncMock
        ) as guest_mock:
            with pytest.raises(ApplicationHandlerStop):
                await bot_instance._handle_guest_bot_reply(update, MagicMock())

        guest_mock.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_guest_slash_reply_does_not_run_start_command(self, temp_db_path):
        token = "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi"
        with patch("bot.Config") as mock_config:
            mock_config.BOT_TOKEN = token
            mock_config.LOG_LEVEL = "INFO"
            mock_config.CLEF_ENABLED = False
            mock_config.CLEF_AUTO_KICK_THRESHOLD = 0.85
            mock_config.VARIANT_REVIEW_CONFIG = {"mode": "off"}

            bot = BanhammerBot()
            bot.db.db_path = temp_db_path
            bot.db.init_database()

            start_mock = AsyncMock()
            bot._handle_start = start_mock
            bot.guest_bot_handler.handle = AsyncMock()

            application = Application.builder().token(token).build()
            bot._register_handlers(application)

            message = Message.de_json(
                {
                    "message_id": 401,
                    "date": int(datetime.now(timezone.utc).timestamp()),
                    "chat": {"id": -100200, "type": "supergroup"},
                    "from": {"id": 900001, "is_bot": True, "first_name": "AdBot"},
                    "text": "/start http://ad.example",
                    "guest_query_id": "guest-q-1",
                    "guest_bot_caller_user": {
                        "id": 501,
                        "is_bot": False,
                        "first_name": "Caller",
                    },
                },
                None,
            )
            update = Update(update_id=1, message=message)

            with patch.object(
                ExtBot,
                "get_me",
                AsyncMock(return_value=User(id=1, is_bot=True, first_name="Ban", username="bh")),
            ):
                await application.initialize()
                try:
                    await application.process_update(update)
                finally:
                    await application.shutdown()

        bot.guest_bot_handler.handle.assert_awaited_once()
        start_mock.assert_not_awaited()
