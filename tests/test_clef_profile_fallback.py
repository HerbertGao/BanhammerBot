"""无正文贴纸/动图的资料回退 clef 评分。"""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from helpers import configure_clef_config_mock

from handlers.clef_handler import (
    ProfileFallbackDedup,
    build_message_state,
    profile_fallback_placeholder,
    sticker_metadata_for_log,
)
from services.clef_prompt import build_questions

CHAT_ID = -100901
USER_ID = 901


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


def _message(
    *,
    sticker=None,
    animation=None,
    text=None,
    caption=None,
    user_id=USER_ID,
    username="spam_user",
    message_id=3,
):
    message = MagicMock()
    message.from_user = MagicMock()
    message.from_user.id = user_id
    message.from_user.is_bot = False
    message.from_user.first_name = "Ad"
    message.from_user.last_name = ""
    message.from_user.username = username
    message.from_user.mention_html = MagicMock(return_value="ad")
    message.chat = MagicMock()
    message.chat.id = CHAT_ID
    message.chat.title = "G"
    message.text = text
    message.caption = caption
    message.message_id = message_id
    message.delete = AsyncMock()
    message.sticker = sticker
    message.animation = animation
    message.reply_markup = None
    message.forward_origin = None
    return message


def _sticker(*, set_name=None, **kwargs):
    s = MagicMock()
    s.set_name = set_name
    s.file_unique_id = kwargs.get("file_unique_id", "uniq123")
    s.emoji = kwargs.get("emoji", "🔥")
    s.type = kwargs.get("type", "regular")
    s.is_animated = kwargs.get("is_animated", False)
    s.is_video = kwargs.get("is_video", False)
    s.file_id = "SECRET_FILE_ID"
    return s


def _context(*, bio="TG 广告简介 @evil"):
    context = MagicMock()
    context.bot.id = 1
    context.bot.get_chat = AsyncMock(
        return_value=SimpleNamespace(bio=bio),
    )
    context.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))
    context.bot.ban_chat_member = AsyncMock()
    context.bot.send_message = AsyncMock()
    context.bot.get_sticker_set = AsyncMock(return_value=SimpleNamespace(title="  "))
    return context


class TestProfileFallbackHelpers:
    def test_sticker_metadata_excludes_file_id(self):
        message = _message(sticker=_sticker(set_name="pack"))
        meta = sticker_metadata_for_log(message)
        assert meta is not None
        assert "file_id" not in meta
        assert meta["set_name"] == "pack"
        assert meta["file_unique_id"] == "uniq123"

    def test_placeholder_for_sticker_and_animation(self):
        assert profile_fallback_placeholder(_message(sticker=_sticker())) == "（无文字贴纸）"
        assert profile_fallback_placeholder(_message(animation=MagicMock())) == "（无文字动图）"


class TestProfileFallbackDedup:
    def test_ttl_blocks_repeat(self):
        clock = {"t": 0.0}
        dedup = ProfileFallbackDedup(ttl_seconds=600, clock=lambda: clock["t"])
        dedup.remember(CHAT_ID, USER_ID)
        assert dedup.recently_scored(CHAT_ID, USER_ID) is True
        clock["t"] = 601.0
        assert dedup.recently_scored(CHAT_ID, USER_ID) is False


@pytest.mark.asyncio
class TestClefProfileFallbackScoring:
    async def test_sticker_without_set_name_scores_profile_not_message_slot(self, temp_db_path):
        from services.clef_client import ClefScore

        db, client, handler = _handler(temp_db_path, ClefScore(0.2, 0.1))
        message = _message(sticker=_sticker(set_name=None))
        context = _context()

        with _clef_enabled():
            hit = await handler.check_first_message(message, context)

        assert hit is False
        client.score_profile.assert_awaited_once()
        args, kwargs = client.score_profile.await_args
        expected = build_message_state(
            "Ad",
            "TG 广告简介 @evil",
            "（无文字贴纸）",
            username="spam_user",
            include_username=True,
        )
        assert args[0] == expected
        assert kwargs == {"questions": build_questions(use_group_topic=False)}
        context.bot.get_sticker_set.assert_not_awaited()
        assert db.has_clef_message_scored(CHAT_ID, USER_ID) is False

    async def test_blank_sticker_title_uses_profile_fallback(self, temp_db_path):
        from services.clef_client import ClefScore

        db, client, handler = _handler(temp_db_path, ClefScore(0.2, 0.0))
        message = _message(sticker=_sticker(set_name="custom_pack"))
        context = _context()

        with _clef_enabled():
            await handler.check_first_message(message, context)

        context.bot.get_sticker_set.assert_awaited_once_with("custom_pack")
        state = client.score_profile.await_args[0][0]
        assert "（无文字贴纸）" in state
        assert db.has_clef_message_scored(CHAT_ID, USER_ID) is False

    async def test_animation_uses_motion_placeholder(self, temp_db_path):
        from services.clef_client import ClefScore

        _db, client, handler = _handler(temp_db_path, ClefScore(0.1, 0.0))
        message = _message(animation=MagicMock())
        context = _context()

        with _clef_enabled():
            await handler.check_first_message(message, context)

        state = client.score_profile.await_args[0][0]
        assert "（无文字动图）" in state

    async def test_profile_hit_bans_and_marks_scored(self, temp_db_path):
        from services.clef_client import ClefScore

        db, client, handler = _handler(temp_db_path, ClefScore(0.95, 3.0))
        message = _message(sticker=_sticker(set_name=None))
        context = _context()

        with _clef_enabled():
            hit = await handler.check_first_message(message, context)

        assert hit is True
        message.delete.assert_awaited()
        context.bot.ban_chat_member.assert_awaited()
        assert db.has_clef_message_scored(CHAT_ID, USER_ID) is True

    async def test_already_message_scored_skips_profile_fallback(self, temp_db_path):
        db, client, handler = _handler(temp_db_path)
        db.mark_clef_message_scored(CHAT_ID, USER_ID)
        message = _message(sticker=_sticker(set_name=None))
        context = _context()

        with _clef_enabled(), patch.object(handler, "_log_message_skip") as log_skip:
            hit = await handler.check_first_message(message, context)

        assert hit is False
        client.score_profile.assert_not_awaited()
        log_skip.assert_any_call(
            CHAT_ID,
            USER_ID,
            "老成员或无入群评分记录，首条已评分",
            message=message,
        )

    async def test_dedup_skips_second_sticker_within_ttl(self, temp_db_path):
        from services.clef_client import ClefScore

        _db, client, handler = _handler(temp_db_path, ClefScore(0.1, 0.0))
        message_a = _message(sticker=_sticker(set_name=None), message_id=1)
        message_b = _message(sticker=_sticker(set_name=None), message_id=2)
        context = _context()

        with _clef_enabled():
            await handler.check_first_message(message_a, context)
            await handler.check_first_message(message_b, context)

        assert client.score_profile.await_count == 1
        context.bot.get_chat.assert_awaited_once()

    async def test_get_chat_failure_still_scores_with_empty_bio(self, temp_db_path):
        from services.clef_client import ClefScore

        _db, client, handler = _handler(temp_db_path, ClefScore(0.1, 0.0))
        message = _message(sticker=_sticker(set_name=None))
        context = _context()
        context.bot.get_chat = AsyncMock(side_effect=RuntimeError("blocked"))

        with _clef_enabled():
            await handler.check_first_message(message, context)

        state = client.score_profile.await_args[0][0]
        assert "简介：（空）" in state

    async def test_new_member_with_message_scored_skips_profile_fallback(self, temp_db_path):
        import sqlite3

        db, client, handler = _handler(temp_db_path)
        with sqlite3.connect(temp_db_path) as conn:
            conn.execute(
                """
                INSERT INTO clef_scored_users (
                    chat_id, user_id, join_scored_at, join_profile_scored_at,
                    message_scored_at, message_score_count
                )
                VALUES (?, ?, datetime('now'), datetime('now'), datetime('now'), 1)
                """,
                (CHAT_ID, USER_ID),
            )
            conn.commit()
        message = _message(sticker=_sticker(set_name=None))
        context = _context()

        with (
            _clef_enabled() as cfg,
            patch.object(handler, "_log_message_skip") as log_skip,
        ):
            configure_clef_config_mock(cfg)
            await handler.check_first_message(message, context)

        client.score_profile.assert_not_awaited()
        log_skip.assert_any_call(
            CHAT_ID,
            USER_ID,
            "首条已评分，跳过资料回退",
            message=message,
        )

    async def test_clef_failure_allows_immediate_retry(self, temp_db_path):
        from services.clef_client import ClefScore

        db, client, handler = _handler(temp_db_path)
        client.score_profile = AsyncMock(side_effect=[None, ClefScore(0.1, 0.0)])
        message_a = _message(sticker=_sticker(set_name=None), message_id=10)
        message_b = _message(sticker=_sticker(set_name=None), message_id=11)
        context = _context()

        with _clef_enabled():
            await handler.check_first_message(message_a, context)
            await handler.check_first_message(message_b, context)

        assert client.score_profile.await_count == 2
        assert db.has_clef_message_scored(CHAT_ID, USER_ID) is False

    async def test_clef_failure_does_not_mark_message_scored(self, temp_db_path):
        db, client, handler = _handler(temp_db_path, None)
        message = _message(sticker=_sticker(set_name=None))
        context = _context()

        with _clef_enabled():
            hit = await handler.check_first_message(message, context)

        assert hit is False
        assert db.has_clef_message_scored(CHAT_ID, USER_ID) is False

    async def test_skip_log_includes_sticker_meta(self, temp_db_path):
        db, client, handler = _handler(temp_db_path)
        db.mark_clef_message_scored(CHAT_ID, USER_ID)
        message = _message(sticker=_sticker(set_name="x", emoji="🎯"))
        context = _context()

        with _clef_enabled(), patch.object(handler, "_log_message_skip") as log_skip:
            await handler.check_first_message(message, context)

        log_skip.assert_any_call(
            CHAT_ID,
            USER_ID,
            "老成员或无入群评分记录，首条已评分",
            message=message,
        )
