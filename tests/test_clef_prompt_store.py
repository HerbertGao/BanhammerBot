"""clef 提示词外置文件、热重载与安全回退。"""

from __future__ import annotations

import time

import pytest

from services import clef_prompt
from services.clef_prompt import build_questions, is_ad_instructions_with_group_topic
from services.clef_prompt_store import ClefPromptStore, get_prompt_store


@pytest.fixture(autouse=True)
def reset_prompt_store(monkeypatch):
    """每个测试独立提示词缓存。"""
    monkeypatch.delenv("CLEF_PROMPTS_FILE", raising=False)
    import services.clef_prompt_store as store_mod

    store_mod._store = None
    yield
    store_mod._store = None


class TestDefaultPromptLoad:
    def test_builtin_file_loads(self):
        b = get_prompt_store().get()
        assert b.version == "4.2"
        assert b.is_ad_instructions.startswith("判断该 Telegram")
        assert "引流拉群" in b.is_ad_instructions

    def test_group_topic_rule_5_updated(self):
        text = is_ad_instructions_with_group_topic()
        assert "与本群主题无关的推广" in text
        assert "引导去 @某账号 观看、收听、阅读、关注或领取" in text
        assert "没有给出任何 @账号 或外部去处时，不适用这一句" in text
        assert "只是介绍自己的项目、作品或笔记" in text

    def test_build_questions_use_group_topic(self):
        q = build_questions(use_group_topic=True)
        assert "state 中「群主题」一行" in q["is_ad"]["instructions"]
        assert q["risk"]["criteria"] == [
            "正常或一句普通报价",
            "轻度推销",
            "较像垃圾广告/引流",
            "明显垃圾广告/引流",
        ]


class TestExternalOverride:
    def test_override_is_ad_via_external_file(self, tmp_path, monkeypatch):
        builtin = get_prompt_store().get()
        override_path = tmp_path / "override.toml"
        override_path.write_text(
            """
version = "test-override"

[is_ad]
instructions = "外部覆盖的 is_ad 提示词\\n判「是」：测试\\n判「否」：测试"

[group_topic]
rule_5 = "5. 外部规则五"
neg_off_topic_chat = "- 外部判否补充"

[risk]
instructions = "外部 risk"
criteria = ["a", "b", "c", "d"]

[context]
is_ad = "外部 context is_ad"
risk = "外部 context risk"
""",
            encoding="utf-8",
        )
        monkeypatch.setenv("CLEF_PROMPTS_FILE", str(override_path))
        store = ClefPromptStore()
        store.configure(str(override_path))
        bundle = store.get()
        assert bundle.is_ad_instructions.startswith("外部覆盖")
        assert bundle.risk_instructions == "外部 risk"
        assert builtin.is_ad_instructions != bundle.is_ad_instructions


class TestHotReload:
    def test_mtime_reload_picks_up_edit(self, tmp_path, monkeypatch):
        path = tmp_path / "hot.toml"
        path.write_text(
            """
[is_ad]
instructions = "第一版"

[group_topic]
rule_5 = "5. 规则"
neg_off_topic_chat = "- 补充"

[risk]
instructions = "risk"
criteria = ["1", "2", "3", "4"]

[context]
is_ad = "ctx"
risk = "ctx risk"
""",
            encoding="utf-8",
        )
        store = ClefPromptStore()
        store.configure(str(path))
        assert "第一版" in store.get().is_ad_instructions
        time.sleep(0.05)
        path.write_text(
            path.read_text(encoding="utf-8").replace("第一版", "第二版"),
            encoding="utf-8",
        )
        assert "第二版" in store.get().is_ad_instructions


class TestFallback:
    def test_missing_external_falls_back_to_builtin(self, tmp_path, monkeypatch):
        missing = tmp_path / "no-such-prompts.toml"
        store = ClefPromptStore()
        store.configure(str(missing))
        bundle = store.get()
        assert bundle.is_ad_instructions.startswith("判断该 Telegram")

    def test_invalid_toml_falls_back_to_last_good(self, tmp_path):
        path = tmp_path / "bad.toml"
        path.write_text(
            """
[is_ad]
instructions = "可用版本"

[group_topic]
rule_5 = "5. x"
neg_off_topic_chat = "- y"

[risk]
instructions = "r"
criteria = ["1", "2", "3", "4"]

[context]
is_ad = "c"
risk = "cr"
""",
            encoding="utf-8",
        )
        store = ClefPromptStore()
        store.configure(str(path))
        good = store.get()
        assert "可用版本" in good.is_ad_instructions
        path.write_text("not valid {{{ toml", encoding="utf-8")
        fallback = store.get()
        assert fallback.is_ad_instructions == good.is_ad_instructions

    def test_module_constants_reflect_bundle(self):
        assert clef_prompt.IS_AD_INSTRUCTIONS.startswith("判断该 Telegram")


class TestGroupTopicComposeSafety:
    def test_broken_is_ad_anchors_skip_f2_without_crash(self, tmp_path):
        path = tmp_path / "broken.toml"
        path.write_text(
            """
[is_ad]
instructions = "完全自定义的 is_ad，没有内置锚点"

[group_topic]
rule_5 = "5. 规则"
neg_off_topic_chat = "- 补充"

[risk]
instructions = "risk"
criteria = ["1", "2", "3", "4"]

[context]
is_ad = "ctx"
risk = "ctx risk"
""",
            encoding="utf-8",
        )
        store = ClefPromptStore()
        store.configure(str(path))
        bundle = store.get()
        text = is_ad_instructions_with_group_topic(bundle)
        assert text == bundle.is_ad_instructions
        assert "完全自定义" in text
        assert "5. 规则" not in text

    def test_full_override_used_when_anchors_missing(self, tmp_path):
        path = tmp_path / "override.toml"
        path.write_text(
            """
[is_ad]
instructions = "基底"
instructions_with_group_topic = "整段覆盖的带群主题说明"

[group_topic]
rule_5 = "5. 规则"
neg_off_topic_chat = "- 补充"

[risk]
instructions = "risk"
criteria = ["1", "2", "3", "4"]

[context]
is_ad = "ctx"
risk = "ctx risk"
""",
            encoding="utf-8",
        )
        store = ClefPromptStore()
        store.configure(str(path))
        bundle = store.get()
        assert is_ad_instructions_with_group_topic(bundle) == "整段覆盖的带群主题说明"
