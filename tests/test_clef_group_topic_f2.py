"""F2：群主题（仅标题）推导、state/提示词与 handler 集成测试。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from handlers.clef_handler import ClefHandler, build_join_state, build_message_state
from services.chat_group_topic import (
    clear_group_topic_cache,
    derive_group_topic,
    put_cached_group_topic,
    read_cached_group_topic,
)
from services.clef_prompt import (
    IS_AD_INSTRUCTIONS,
    IS_AD_INSTRUCTIONS_WITH_GROUP_TOPIC,
    RISK_INSTRUCTIONS,
    build_questions,
)

_TOPIC_TITLE = "⏱备考主题群 Group"
_SOCIAL_TITLE = "某用户和胖友们"
_COMMENT_TITLE = "某昵称 Comment"
_RICH_DESCRIPTION = "简介里写了别的主题内容／反垃圾套话／开发者: @dev"


class TestDeriveGroupTopicFromTitleOnly:
    def setup_method(self) -> None:
        clear_group_topic_cache()

    def test_topic_title_yields_cleaned_topic(self):
        assert derive_group_topic(_TOPIC_TITLE) == "备考主题群"

    def test_social_title_is_none(self):
        assert derive_group_topic(_SOCIAL_TITLE) is None

    def test_comment_suffix_title_is_none(self):
        assert derive_group_topic(_COMMENT_TITLE) is None

    def test_derivation_uses_title_only(self):
        assert derive_group_topic(_TOPIC_TITLE) == "备考主题群"
        assert derive_group_topic(_SOCIAL_TITLE) is None

    def test_cache_invalidates_on_title_change(self):
        put_cached_group_topic(-1002001, "旧标题", "旧主题")
        hit, _ = read_cached_group_topic(-1002001, "新标题")
        assert hit is False


class TestF2PromptAndState:
    def test_baseline_questions_match_v42(self):
        q = build_questions()
        assert q["is_ad"]["instructions"] == IS_AD_INSTRUCTIONS
        assert q["risk"]["instructions"] == RISK_INSTRUCTIONS

    def test_with_group_topic_questions_include_f2_rules(self):
        q = build_questions(use_group_topic=True)
        text = q["is_ad"]["instructions"]
        assert text == IS_AD_INSTRUCTIONS_WITH_GROUP_TOPIC
        assert "与本群主题无关的推广" in text
        assert "state 中「群主题」一行" in text
        assert "引导去 @某账号 观看、收听、阅读、关注或领取" in text
        assert "只是介绍自己的项目、作品或笔记" in text

    def test_v42_unchanged_when_no_topic(self):
        state = build_message_state("张三", "bio", "你好")
        assert state == ("Telegram 用户资料与消息：\n" "昵称：张三\n" "简介：bio\n" "消息：你好")
        assert "群主题" not in state

    def test_state_includes_topic_after_header(self):
        topic = "示例主题说明"
        state = build_message_state("昵称", "简介", "消息正文", group_topic=topic)
        lines = state.split("\n")
        assert lines[1] == f"群主题：{topic}"


@pytest.mark.asyncio
class TestClefHandlerResolvesGroupTopicFromTitle:
    def setup_method(self) -> None:
        clear_group_topic_cache()

    async def test_first_message_enables_f2_from_title_only(self, temp_db_path):
        from database.models import DatabaseManager
        from services.clef_client import ClefClient, ClefScore

        db = DatabaseManager(db_path=temp_db_path)
        client = ClefClient(account_id="a", api_token="t", enabled=True)
        client.score_profile = AsyncMock(return_value=ClefScore(0.1, 0.0))
        handler = ClefHandler(db=db, client=client)

        chat_id = -1002000001
        message = MagicMock()
        message.from_user = MagicMock(
            id=1, is_bot=False, first_name="U", last_name=None, username="u"
        )
        message.chat = MagicMock(id=chat_id, title=_TOPIC_TITLE)
        message.text = "hello"
        message.caption = None
        message.message_id = 1
        message.delete = AsyncMock()

        context = MagicMock()
        context.bot.id = 99
        context.bot.get_chat = AsyncMock(side_effect=Exception("no bio"))
        context.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))

        with patch("handlers.clef_handler.Config") as cfg:
            cfg.CLEF_ENABLED = True
            hit = await handler.check_first_message(message, context)

        assert hit is False
        state = client.score_profile.await_args.args[0]
        kwargs = client.score_profile.await_args.kwargs
        assert "群主题：备考主题群" in state
        assert _RICH_DESCRIPTION not in state
        assert "反垃圾" not in state
        assert kwargs["questions"]["is_ad"]["instructions"] == IS_AD_INSTRUCTIONS_WITH_GROUP_TOPIC
        group_get_chat_calls = [
            c.args[0] for c in context.bot.get_chat.await_args_list if c.args[0] == chat_id
        ]
        assert group_get_chat_calls == []

    async def test_first_message_stays_v42_for_social_title(self, temp_db_path):
        from database.models import DatabaseManager
        from services.clef_client import ClefClient, ClefScore

        db = DatabaseManager(db_path=temp_db_path)
        client = ClefClient(account_id="a", api_token="t", enabled=True)
        client.score_profile = AsyncMock(return_value=ClefScore(0.1, 0.0))
        handler = ClefHandler(db=db, client=client)

        chat_id = -1002000002
        message = MagicMock()
        message.from_user = MagicMock(
            id=2, is_bot=False, first_name="U", last_name=None, username="u"
        )
        message.chat = MagicMock(id=chat_id, title=_SOCIAL_TITLE)
        message.text = "hello"
        message.caption = None
        message.message_id = 2
        message.delete = AsyncMock()

        context = MagicMock()
        context.bot.id = 99
        context.bot.get_chat = AsyncMock(side_effect=Exception("no bio"))
        context.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))

        with patch("handlers.clef_handler.Config") as cfg:
            cfg.CLEF_ENABLED = True
            await handler.check_first_message(message, context)

        kwargs = client.score_profile.await_args.kwargs
        assert "群主题" not in client.score_profile.await_args.args[0]
        assert kwargs["questions"]["is_ad"]["instructions"] == IS_AD_INSTRUCTIONS
