"""新成员窗口期内逐条 clef 与跳过原因日志。"""

from __future__ import annotations

import sqlite3
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest
from helpers import configure_clef_config_mock

CHAT = -100777
USER = 9001


def _message(text: str = "正常发言", user_id: int = USER, chat_id: int = CHAT) -> MagicMock:
    message = MagicMock()
    message.from_user = MagicMock()
    message.from_user.id = user_id
    message.from_user.is_bot = False
    message.from_user.first_name = "U"
    message.from_user.last_name = None
    message.from_user.username = "u"
    message.chat = MagicMock()
    message.chat.id = chat_id
    message.text = text
    message.caption = None
    message.message_id = 1
    message.delete = AsyncMock()
    message.reply_markup = None
    message.forward_origin = None
    message.sticker = None
    return message


def _context() -> MagicMock:
    context = MagicMock()
    context.bot.id = 1
    context.bot.get_chat = AsyncMock(side_effect=Exception("no bio"))
    context.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))
    context.bot.ban_chat_member = AsyncMock()
    return context


def _seed_new_member(
    db_path: str,
    *,
    join_hours_ago: float = 1.0,
    score_count: int = 0,
    message_scored: bool = False,
    with_join_profile: bool = True,
) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO clef_scored_users (
                chat_id, user_id, join_scored_at, join_profile_scored_at,
                message_scored_at, message_score_count
            )
            VALUES (
                ?, ?,
                datetime('now', ?),
                CASE WHEN ? THEN datetime('now', ?) ELSE NULL END,
                CASE WHEN ? THEN datetime('now') ELSE NULL END,
                ?
            )
            """,
            (
                CHAT,
                USER,
                f"-{join_hours_ago} hours",
                1 if with_join_profile else 0,
                f"-{join_hours_ago} hours",
                1 if message_scored else 0,
                score_count,
            ),
        )
        conn.commit()


@pytest.mark.asyncio
class TestNewMemberWindowScoring:
    async def test_second_message_scored_within_window(self, temp_db_path):
        from database.models import DatabaseManager
        from handlers.clef_handler import ClefHandler
        from services.clef_client import ClefClient, ClefScore

        db = DatabaseManager(db_path=temp_db_path)
        _seed_new_member(temp_db_path, score_count=1, message_scored=True)

        client = ClefClient(account_id="a", api_token="t", enabled=True)
        client.score_profile = AsyncMock(return_value=ClefScore(0.95, 2.0))
        handler = ClefHandler(db=db, client=client)
        message = _message("第二条广告长文")
        context = _context()

        with (
            patch("handlers.clef_handler.Config") as cfg,
            patch("services.clef_client.Config.CLEF_AUTO_KICK_THRESHOLD", 0.85),
        ):
            configure_clef_config_mock(cfg)
            cfg.CLEF_NEW_MEMBER_WINDOW_HOURS = 72
            cfg.CLEF_NEW_MEMBER_MAX_MESSAGES = 10
            hit = await handler.check_first_message(message, context)

        assert hit is True
        assert client.score_profile.await_count == 1
        assert db.get_clef_message_score_count(CHAT, USER) == 2
        context.bot.ban_chat_member.assert_awaited()

    async def test_outside_window_skips_scoring(self, temp_db_path):
        from database.models import DatabaseManager
        from handlers.clef_handler import ClefHandler
        from services.clef_client import ClefClient

        db = DatabaseManager(db_path=temp_db_path)
        _seed_new_member(temp_db_path, join_hours_ago=80, score_count=1, message_scored=True)

        client = ClefClient(account_id="a", api_token="t", enabled=True)
        client.score_profile = AsyncMock()
        handler = ClefHandler(db=db, client=client)

        with (
            patch("handlers.clef_handler.Config") as cfg,
            patch.object(handler, "_log_message_skip") as skip_log,
        ):
            configure_clef_config_mock(cfg)
            cfg.CLEF_NEW_MEMBER_WINDOW_HOURS = 72
            cfg.CLEF_NEW_MEMBER_MAX_MESSAGES = 10
            hit = await handler.check_first_message(_message("迟到的广告"), _context())

        assert hit is False
        client.score_profile.assert_not_awaited()
        skip_log.assert_any_call(CHAT, USER, "超出新成员评分窗口期(72h)", message=ANY)

    async def test_max_messages_skips_scoring(self, temp_db_path):
        from database.models import DatabaseManager
        from handlers.clef_handler import ClefHandler
        from services.clef_client import ClefClient

        db = DatabaseManager(db_path=temp_db_path)
        _seed_new_member(temp_db_path, score_count=10, message_scored=True)

        client = ClefClient(account_id="a", api_token="t", enabled=True)
        client.score_profile = AsyncMock()
        handler = ClefHandler(db=db, client=client)

        with (
            patch("handlers.clef_handler.Config") as cfg,
            patch.object(handler, "_log_message_skip") as skip_log,
        ):
            configure_clef_config_mock(cfg)
            cfg.CLEF_NEW_MEMBER_WINDOW_HOURS = 72
            cfg.CLEF_NEW_MEMBER_MAX_MESSAGES = 10
            hit = await handler.check_first_message(_message("第11条"), _context())

        assert hit is False
        client.score_profile.assert_not_awaited()
        skip_log.assert_any_call(CHAT, USER, "已达新成员窗口内最大评分次数(10)", message=ANY)

    async def test_legacy_member_only_first_message(self, temp_db_path):
        from database.models import DatabaseManager
        from handlers.clef_handler import ClefHandler
        from services.clef_client import ClefClient

        db = DatabaseManager(db_path=temp_db_path)
        db.mark_clef_message_scored(CHAT, USER)

        client = ClefClient(account_id="a", api_token="t", enabled=True)
        client.score_profile = AsyncMock()
        handler = ClefHandler(db=db, client=client)

        with (
            patch("handlers.clef_handler.Config") as cfg,
            patch.object(handler, "_log_message_skip") as skip_log,
        ):
            configure_clef_config_mock(cfg)
            hit = await handler.check_first_message(_message("第二条"), _context())

        assert hit is False
        client.score_profile.assert_not_awaited()
        skip_log.assert_any_call(CHAT, USER, "老成员或无入群评分记录，首条已评分", message=ANY)

    async def test_expired_window_still_scores_first_message(self, temp_db_path):
        from database.models import DatabaseManager
        from handlers.clef_handler import ClefHandler
        from services.clef_client import ClefClient, ClefScore

        db = DatabaseManager(db_path=temp_db_path)
        _seed_new_member(temp_db_path, join_hours_ago=80, score_count=0, message_scored=False)

        client = ClefClient(account_id="a", api_token="t", enabled=True)
        client.score_profile = AsyncMock(return_value=ClefScore(0.1, 0.5))
        handler = ClefHandler(db=db, client=client)

        with patch("handlers.clef_handler.Config") as cfg:
            configure_clef_config_mock(cfg)
            cfg.CLEF_NEW_MEMBER_WINDOW_HOURS = 72
            hit = await handler.check_first_message(_message("迟到首条"), _context())

        assert hit is False
        client.score_profile.assert_awaited_once()
        assert db.get_clef_message_score_count(CHAT, USER) == 1

    async def test_message_ban_does_not_enable_window_anchor(self, temp_db_path):
        from database.models import DatabaseManager
        from handlers.clef_handler import ClefHandler
        from services.clef_client import ClefClient, ClefScore

        db = DatabaseManager(db_path=temp_db_path)
        client = ClefClient(account_id="a", api_token="t", enabled=True)
        client.score_profile = AsyncMock(return_value=ClefScore(0.95, 2.0))
        handler = ClefHandler(db=db, client=client)
        message = _message("广告首条")
        message.delete = AsyncMock()
        context = _context()

        with (
            patch("handlers.clef_handler.Config") as cfg,
            patch("services.clef_client.Config.CLEF_AUTO_KICK_THRESHOLD", 0.85),
        ):
            configure_clef_config_mock(cfg)
            await handler.check_first_message(message, context)

        record = db.get_clef_scored_user(CHAT, USER)
        assert record is not None
        assert record.get("join_scored_at")
        assert record.get("join_profile_scored_at") is None

        client.score_profile.reset_mock()
        with (
            patch("handlers.clef_handler.Config") as cfg,
            patch.object(handler, "_log_message_skip") as skip_log,
        ):
            configure_clef_config_mock(cfg)
            await handler.check_first_message(_message("第二条"), _context())

        client.score_profile.assert_not_awaited()
        skip_log.assert_any_call(CHAT, USER, "老成员或无入群评分记录，首条已评分", message=ANY)

    async def test_api_failure_does_not_consume_quota(self, temp_db_path):
        from database.models import DatabaseManager
        from handlers.clef_handler import ClefHandler
        from services.clef_client import ClefClient

        db = DatabaseManager(db_path=temp_db_path)
        _seed_new_member(temp_db_path, score_count=1, message_scored=True)

        client = ClefClient(account_id="a", api_token="t", enabled=True)
        client.score_profile = AsyncMock(return_value=None)
        handler = ClefHandler(db=db, client=client)

        with patch("handlers.clef_handler.Config") as cfg:
            configure_clef_config_mock(cfg)
            hit = await handler.check_first_message(_message("再试一次"), _context())

        assert hit is False
        assert db.get_clef_message_score_count(CHAT, USER) == 1

    async def test_rejoin_after_expired_window_refreshes_message_scoring(self, temp_db_path):
        from telegram import ChatMemberUpdated

        from database.models import DatabaseManager
        from handlers.clef_handler import ClefHandler
        from services.clef_client import ClefClient, ClefScore

        db = DatabaseManager(db_path=temp_db_path)
        _seed_new_member(temp_db_path, join_hours_ago=80, score_count=1, message_scored=True)

        user = MagicMock()
        user.id = USER
        user.is_bot = False
        user.first_name = "U"
        user.last_name = None
        user.username = "u"
        chat = MagicMock()
        chat.id = CHAT
        chat.type = "supergroup"
        chat.title = "G"
        result = MagicMock(spec=ChatMemberUpdated)
        result.old_chat_member.status = "left"
        result.new_chat_member.status = "member"
        result.new_chat_member.user = user
        result.chat = chat
        join_update = MagicMock()
        join_update.chat_member = result
        join_update.effective_message = None

        client = ClefClient(account_id="a", api_token="t", enabled=True)
        client.score_profile = AsyncMock(return_value=ClefScore(0.1, 0.5))
        handler = ClefHandler(db=db, client=client)
        join_context = MagicMock()
        join_context.bot.id = 1
        join_context.bot.get_chat = AsyncMock(side_effect=Exception("no bio"))
        join_context.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))
        join_context.bot.ban_chat_member = AsyncMock()

        with (
            patch("handlers.clef_handler.Config") as cfg,
            patch("services.clef_client.Config.CLEF_AUTO_KICK_THRESHOLD", 0.85),
        ):
            configure_clef_config_mock(cfg)
            cfg.CLEF_NEW_MEMBER_WINDOW_HOURS = 72
            await handler.handle_chat_member(join_update, join_context)

        assert db.is_within_clef_new_member_window(CHAT, USER, 72) is True
        assert db.get_clef_message_score_count(CHAT, USER) == 0
        assert not db.has_clef_message_scored(CHAT, USER)

        client.score_profile.reset_mock()
        client.score_profile.return_value = ClefScore(0.95, 2.0)
        message = _message("重新入群后的推广贴纸")
        context = _context()

        with (
            patch("handlers.clef_handler.Config") as cfg,
            patch("services.clef_client.Config.CLEF_AUTO_KICK_THRESHOLD", 0.85),
        ):
            configure_clef_config_mock(cfg)
            cfg.CLEF_NEW_MEMBER_WINDOW_HOURS = 72
            cfg.CLEF_NEW_MEMBER_MAX_MESSAGES = 10
            hit = await handler.check_first_message(message, context)

        assert hit is True
        client.score_profile.assert_awaited_once()
        assert db.get_clef_message_score_count(CHAT, USER) == 1
        context.bot.ban_chat_member.assert_awaited()


class TestClefSchemaMigration:
    def test_join_profile_backfill_covers_join_ban_same_second(self, temp_db_path):
        with sqlite3.connect(temp_db_path) as conn:
            conn.execute("""
                CREATE TABLE clef_scored_users (
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    join_scored_at TIMESTAMP NULL,
                    message_scored_at TIMESTAMP NULL,
                    message_score_count INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (chat_id, user_id)
                )
                """)
            conn.execute("""
                CREATE TABLE action_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    action_type TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    target_content TEXT NULL,
                    reason TEXT NULL,
                    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """)
            conn.execute(
                """
                INSERT INTO clef_scored_users (
                    chat_id, user_id, join_scored_at, message_scored_at, message_score_count
                )
                VALUES (?, ?, datetime('now'), datetime('now'), 1)
                """,
                (CHAT, USER),
            )
            conn.execute(
                """
                INSERT INTO action_logs (chat_id, action_type, user_id)
                VALUES (?, 'clef_join_ban', ?)
                """,
                (CHAT, USER),
            )
            conn.commit()

        from database.models import DatabaseManager

        db = DatabaseManager(temp_db_path)
        record = db.get_clef_scored_user(CHAT, USER)
        assert record is not None
        assert record.get("join_profile_scored_at") is not None

    def test_join_profile_backfill_skips_variant_ban_later_join_mark(self, temp_db_path):
        with sqlite3.connect(temp_db_path) as conn:
            conn.execute("""
                CREATE TABLE clef_scored_users (
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    join_scored_at TIMESTAMP NULL,
                    message_scored_at TIMESTAMP NULL,
                    message_score_count INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (chat_id, user_id)
                )
                """)
            conn.execute("""
                CREATE TABLE action_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    action_type TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    target_content TEXT NULL,
                    reason TEXT NULL,
                    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """)
            conn.execute(
                """
                INSERT INTO clef_scored_users (
                    chat_id, user_id, join_scored_at, message_scored_at, message_score_count
                )
                VALUES (?, ?, datetime('now'), datetime('now', '-1 hour'), 1)
                """,
                (CHAT, USER),
            )
            conn.execute(
                """
                INSERT INTO action_logs (chat_id, action_type, user_id)
                VALUES (?, 'clef_variant_ban', ?)
                """,
                (CHAT, USER),
            )
            conn.commit()

        from database.models import DatabaseManager

        db = DatabaseManager(temp_db_path)
        record = db.get_clef_scored_user(CHAT, USER)
        assert record is not None
        assert record.get("join_profile_scored_at") is None

    def test_join_profile_backfill_skips_message_ban_same_second(self, temp_db_path):
        with sqlite3.connect(temp_db_path) as conn:
            conn.execute("""
                CREATE TABLE clef_scored_users (
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    join_scored_at TIMESTAMP NULL,
                    message_scored_at TIMESTAMP NULL,
                    message_score_count INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (chat_id, user_id)
                )
                """)
            conn.execute("""
                CREATE TABLE action_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    action_type TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    target_content TEXT NULL,
                    reason TEXT NULL,
                    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """)
            conn.execute(
                """
                INSERT INTO clef_scored_users (
                    chat_id, user_id, join_scored_at, message_scored_at, message_score_count
                )
                VALUES (?, ?, datetime('now'), datetime('now'), 1)
                """,
                (CHAT, USER),
            )
            conn.execute(
                """
                INSERT INTO action_logs (chat_id, action_type, user_id)
                VALUES (?, 'clef_message_ban', ?)
                """,
                (CHAT, USER),
            )
            conn.commit()

        from database.models import DatabaseManager

        db = DatabaseManager(temp_db_path)
        record = db.get_clef_scored_user(CHAT, USER)
        assert record is not None
        assert record.get("join_profile_scored_at") is None

    def test_legacy_db_gets_message_score_count(self, temp_db_path):
        with sqlite3.connect(temp_db_path) as conn:
            conn.execute("""
                CREATE TABLE clef_scored_users (
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    join_scored_at TIMESTAMP NULL,
                    message_scored_at TIMESTAMP NULL,
                    PRIMARY KEY (chat_id, user_id)
                )
                """)
            conn.execute(
                """
                INSERT INTO clef_scored_users (chat_id, user_id, join_scored_at, message_scored_at)
                VALUES (?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                """,
                (CHAT, USER),
            )
            conn.commit()

        from database.models import DatabaseManager

        db = DatabaseManager(temp_db_path)
        assert db.get_clef_message_score_count(CHAT, USER) == 1
        assert db.has_clef_message_scored(CHAT, USER) is True


@pytest.mark.asyncio
class TestBotMessageDebugLog:
    async def test_handle_message_debug_includes_ids(self):
        from bot import BanhammerBot

        message = _message()
        update = MagicMock()
        update.message = message

        with (
            patch("bot.Config.BOT_TOKEN", "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghij"),
            patch("bot.Config.LOG_LEVEL", "DEBUG"),
            patch("bot.logger") as log_mock,
        ):
            bot = BanhammerBot()
            with (
                patch.object(bot, "clef_handler") as clef_mock,
                patch.object(bot, "_is_admin_or_creator", AsyncMock(return_value=False)),
            ):
                clef_mock.check_contact_message = AsyncMock(return_value=False)
                clef_mock.check_first_message = AsyncMock(return_value=False)
                await bot._handle_message(update, MagicMock())

        debug_calls = [str(c.args[0]) for c in log_mock.debug.call_args_list]
        assert any(
            "处理消息" in line and "chat_id" in line and "user_id" in line for line in debug_calls
        )
