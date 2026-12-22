"""F2：群主题推导、state/提示词与 handler 集成测试。"""

from __future__ import annotations

from types import SimpleNamespace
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

_ANTI_SPAM = "※ 由于反垃圾信息需要，在群内发言必须先关注频道，否则发言将会被自动删除。"
_TOPIC_TITLE = "⏱备考主题群 Group"
_TOPIC_DESC = (
    f"{_ANTI_SPAM}／备考主题群组／某主题Bot: @example_bot"
    "／某主题频道: @example_channel／开发者: @dev_user"
)
_SOCIAL_TITLE = "某用户和胖友们"
_COMMENT_TITLE = "某昵称 Comment"


class TestDeriveGroupTopic:
    def setup_method(self) -> None:
        clear_group_topic_cache()

    def test_title_and_description_yield_topic(self):
        topic = derive_group_topic(_TOPIC_TITLE, _TOPIC_DESC)
        assert topic is not None
        assert "备考主题" in topic

    def test_social_title_with_description_uses_desc_text(self):
        topic = derive_group_topic(_SOCIAL_TITLE, _ANTI_SPAM)
        assert topic is not None
        assert "反垃圾" in topic

    def test_comment_suffix_title_still_skips_title_for_f2_title_part(self):
        topic = derive_group_topic(_COMMENT_TITLE, _ANTI_SPAM)
        assert topic is not None
        assert "反垃圾" in topic
        assert "Comment" not in topic

    def test_title_only_when_getchat_fails_path(self):
        topic = derive_group_topic(_TOPIC_TITLE, "", title_only_fallback=True)
        assert topic == "备考主题群"

    def test_title_with_antispam_only_description_includes_both(self):
        topic = derive_group_topic(_TOPIC_TITLE, _ANTI_SPAM)
        assert topic is not None
        assert "备考主题群" in topic
        assert "反垃圾" in topic

    def test_title_without_desc_parts_needs_fallback(self):
        assert derive_group_topic(_TOPIC_TITLE, "") is None
        assert derive_group_topic(_TOPIC_TITLE, "", title_only_fallback=True) == "备考主题群"

    def test_antispam_description_preserved_across_newlines(self):
        wrapped = _ANTI_SPAM[:20] + "\n" + _ANTI_SPAM[20:]
        topic = derive_group_topic("某主题群 Group", wrapped)
        assert topic is not None
        assert "反垃圾" in topic
        assert "自动删除" in topic

    def test_developer_only_line_not_used_as_topic(self):
        assert derive_group_topic("某群 Group", "开发者: 张三") is None
        assert derive_group_topic(_SOCIAL_TITLE, "开发者: @dev_user") is None

    def test_developer_slash_topic_segment_keeps_topic(self):
        desc = "开发者: @dev_user/某主题讨论区"
        topic = derive_group_topic("群名 Group", desc)
        assert topic is not None
        assert "某主题讨论区" in topic

    def test_substring_dedup_keeps_longer_description_part(self):
        desc = "App／Apple 用户交流群"
        topic = derive_group_topic("某主题群 Group", desc)
        assert topic is not None
        assert "Apple 用户交流群" in topic
        assert "App" not in topic.split("；")

    def test_https_url_kept_as_single_segment(self):
        desc = "https://t.me/example_channel/path"
        topic = derive_group_topic(_COMMENT_TITLE, desc)
        assert topic is not None
        assert "example_channel" in topic

    def test_english_topic_segment_kept_with_boilerplate(self):
        desc = f"{_ANTI_SPAM}／ExamPrep Community"
        topic = derive_group_topic(_COMMENT_TITLE, desc)
        assert topic is not None
        assert "ExamPrep" in topic
        assert "反垃圾" in topic

    def test_multiline_description_segments_joined_in_topic(self):
        desc = "\n".join(
            [
                "※ 由于反垃圾信息需要，",
                "在群内发言必须先关注频道，",
                "否则发言将会被自动删除。",
            ]
        )
        topic = derive_group_topic("某主题群 Group", desc)
        assert topic is not None
        assert "反垃圾" in topic
        assert "自动删除" in topic

    def test_topic_after_separator_preserved(self):
        desc = f"{_ANTI_SPAM}／备考主题群组"
        topic = derive_group_topic(_TOPIC_TITLE, desc)
        assert topic is not None
        assert "备考主题" in topic

    def test_newline_separated_topic_preserved(self):
        desc = f"{_ANTI_SPAM}\n备考主题群组"
        topic = derive_group_topic(_TOPIC_TITLE, desc)
        assert topic is not None
        assert "备考主题" in topic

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
        assert "不是推广的正常闲聊" in text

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
class TestClefHandlerResolvesGroupTopic:
    def setup_method(self) -> None:
        clear_group_topic_cache()

    async def test_first_message_enables_f2_when_topic_derived(self, temp_db_path):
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

        async def get_chat(target):
            if target == 1:
                raise Exception("no bio")
            if target == chat_id:
                return SimpleNamespace(title=_TOPIC_TITLE, description=_TOPIC_DESC)
            raise Exception("unexpected")

        context = MagicMock()
        context.bot.id = 99
        context.bot.get_chat = AsyncMock(side_effect=get_chat)
        context.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))

        with patch("handlers.clef_handler.Config") as cfg:
            cfg.CLEF_ENABLED = True
            hit = await handler.check_first_message(message, context)

        assert hit is False
        state = client.score_profile.await_args.args[0]
        kwargs = client.score_profile.await_args.kwargs
        assert "群主题：" in state
        assert "备考主题" in state
        assert kwargs["questions"]["is_ad"]["instructions"] == IS_AD_INSTRUCTIONS_WITH_GROUP_TOPIC

    async def test_first_message_stays_v42_for_social_group_empty_desc(self, temp_db_path):
        from database.models import DatabaseManager
        from services.clef_client import ClefClient, ClefScore

        db = DatabaseManager(db_path=temp_db_path)
        client = ClefClient(account_id="a", api_token="t", enabled=True)
        client.score_profile = AsyncMock(return_value=ClefScore(0.1, 0.0))
        handler = ClefHandler(db=db, client=client)

        chat_id = -1002000004
        message = MagicMock()
        message.from_user = MagicMock(
            id=4, is_bot=False, first_name="U", last_name=None, username="u"
        )
        message.chat = MagicMock(id=chat_id, title=_SOCIAL_TITLE)
        message.text = "hello"
        message.caption = None
        message.message_id = 4
        message.delete = AsyncMock()

        async def get_chat(target):
            if target == 4:
                raise Exception("no bio")
            if target == chat_id:
                return SimpleNamespace(title=_SOCIAL_TITLE, description="")
            raise Exception("unexpected")

        context = MagicMock()
        context.bot.id = 99
        context.bot.get_chat = AsyncMock(side_effect=get_chat)
        context.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))

        with patch("handlers.clef_handler.Config") as cfg:
            cfg.CLEF_ENABLED = True
            await handler.check_first_message(message, context)

        kwargs = client.score_profile.await_args.kwargs
        assert "群主题" not in client.score_profile.await_args.args[0]
        assert kwargs["questions"]["is_ad"]["instructions"] == IS_AD_INSTRUCTIONS

    async def test_first_message_enables_f2_when_social_title_but_desc_has_text(self, temp_db_path):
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

        async def get_chat(target):
            if target == 2:
                raise Exception("no bio")
            if target == chat_id:
                return SimpleNamespace(title=_SOCIAL_TITLE, description=_ANTI_SPAM)
            raise Exception("unexpected")

        context = MagicMock()
        context.bot.id = 99
        context.bot.get_chat = AsyncMock(side_effect=get_chat)
        context.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))

        with patch("handlers.clef_handler.Config") as cfg:
            cfg.CLEF_ENABLED = True
            await handler.check_first_message(message, context)

        state = client.score_profile.await_args.args[0]
        kwargs = client.score_profile.await_args.kwargs
        assert "群主题：" in state
        assert "反垃圾" in state
        assert kwargs["questions"]["is_ad"]["instructions"] == IS_AD_INSTRUCTIONS_WITH_GROUP_TOPIC

    async def test_getchat_failure_uses_title_only(self, temp_db_path):
        from database.models import DatabaseManager
        from services.clef_client import ClefClient, ClefScore

        db = DatabaseManager(db_path=temp_db_path)
        client = ClefClient(account_id="a", api_token="t", enabled=True)
        client.score_profile = AsyncMock(return_value=ClefScore(0.1, 0.0))
        handler = ClefHandler(db=db, client=client)

        message = MagicMock()
        message.from_user = MagicMock(
            id=3, is_bot=False, first_name="U", last_name=None, username="u"
        )
        message.chat = MagicMock(id=-1002000003, title=_TOPIC_TITLE)
        message.text = "hi"
        message.caption = None
        message.message_id = 3
        message.delete = AsyncMock()

        context = MagicMock()
        context.bot.id = 99
        context.bot.get_chat = AsyncMock(side_effect=Exception("network"))
        context.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))

        with patch("handlers.clef_handler.Config") as cfg:
            cfg.CLEF_ENABLED = True
            await handler.check_first_message(message, context)

        state = client.score_profile.await_args.args[0]
        assert "群主题：备考主题群" in state
