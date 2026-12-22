"""F2：可选群主题与 v4.2 基线一致性测试。"""

from __future__ import annotations

import pytest

from config import _clef_group_topics_index, _parse_clef_group_topics, get_clef_group_topic
from handlers.clef_handler import build_join_state, build_message_state
from services.clef_prompt import (
    IS_AD_INSTRUCTIONS,
    IS_AD_INSTRUCTIONS_WITH_GROUP_TOPIC,
    RISK_INSTRUCTIONS,
    build_questions,
)


class TestClefGroupTopicParsing:
    def test_empty_env(self, monkeypatch):
        monkeypatch.delenv("CLEF_GROUP_TOPICS", raising=False)
        assert _parse_clef_group_topics() == {}

    def test_valid_json(self, monkeypatch):
        monkeypatch.setenv(
            "CLEF_GROUP_TOPICS",
            '{"-1001188553671":"高考倒计时（高考、备考复习、志愿填报等高考相关话题）"}',
        )
        parsed = _parse_clef_group_topics()
        assert parsed[-1001188553671] == "高考倒计时（高考、备考复习、志愿填报等高考相关话题）"

    def test_lookup_after_env(self, monkeypatch):
        monkeypatch.setenv("CLEF_GROUP_TOPICS", '{"-1001":"话题 A"}')
        _clef_group_topics_index.cache_clear()
        assert get_clef_group_topic(-1001) == "话题 A"
        assert get_clef_group_topic(-999) is None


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
        assert text.startswith(IS_AD_INSTRUCTIONS[:20])
        assert len(text) > len(IS_AD_INSTRUCTIONS)

    def test_v42_unchanged_when_no_topic(self):
        state = build_message_state("张三", "bio", "你好")
        assert state == ("Telegram 用户资料与消息：\n" "昵称：张三\n" "简介：bio\n" "消息：你好")
        assert "群主题" not in state

    def test_state_includes_topic_after_header(self):
        topic = "高考倒计时（高考、备考复习、志愿填报等高考相关话题）"
        state = build_message_state("牛牛短剧｜吃瓜剧场", "简介", "消息正文", group_topic=topic)
        lines = state.split("\n")
        assert lines[0] == "Telegram 用户资料与消息："
        assert lines[1] == f"群主题：{topic}"
        assert lines[2].startswith("昵称：")

    def test_join_state_with_topic(self):
        state = build_join_state("张三", "简介", group_topic="测试主题")
        assert "Telegram 入群资料：\n群主题：测试主题\n昵称：张三" in state

    def test_empty_topic_skips_line(self):
        assert "群主题" not in build_message_state("a", "", "b", group_topic=None)
        assert "群主题" not in build_message_state("a", "", "b", group_topic="  \n  ")


@pytest.mark.asyncio
class TestClefHandlerUsesGroupTopic:
    async def test_first_message_passes_f2_questions_when_configured(self, temp_db_path):
        from unittest.mock import AsyncMock, MagicMock, patch

        from database.models import DatabaseManager
        from handlers.clef_handler import ClefHandler
        from services.clef_client import ClefClient, ClefScore

        db = DatabaseManager(db_path=temp_db_path)
        client = ClefClient(account_id="a", api_token="t", enabled=True)
        client.score_profile = AsyncMock(return_value=ClefScore(0.1, 0.0))
        handler = ClefHandler(db=db, client=client)

        message = MagicMock()
        message.from_user = MagicMock(
            id=1, is_bot=False, first_name="U", last_name=None, username="u"
        )
        message.chat = MagicMock(id=-1001188553671, title="G")
        message.text = "hello"
        message.caption = None
        message.message_id = 1
        message.delete = AsyncMock()

        context = MagicMock()
        context.bot.id = 99
        context.bot.get_chat = AsyncMock(side_effect=Exception("no bio"))
        context.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))

        topic = "高考倒计时（高考、备考复习、志愿填报等高考相关话题）"
        with (
            patch("handlers.clef_handler.Config") as cfg,
            patch("handlers.clef_handler.get_clef_group_topic", return_value=topic),
        ):
            cfg.CLEF_ENABLED = True
            hit = await handler.check_first_message(message, context)

        assert hit is False
        state, kwargs = (
            client.score_profile.await_args.args[0],
            client.score_profile.await_args.kwargs,
        )
        assert f"群主题：{topic}" in state
        assert kwargs["questions"]["is_ad"]["instructions"] == IS_AD_INSTRUCTIONS_WITH_GROUP_TOPIC
