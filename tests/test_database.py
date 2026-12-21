"""数据库模型测试（clef / 封禁日志 / 迁移）。"""

import pytest

from database.models import DatabaseManager


class TestDatabaseManager:
    @pytest.fixture(autouse=True)
    def setup(self, temp_db_path):
        self.db = DatabaseManager(temp_db_path)

    def test_database_init(self):
        assert self.db.db_path is not None

    def test_clef_scored_marks(self, sample_chat_id, sample_user_id):
        assert self.db.has_clef_join_scored(sample_chat_id, sample_user_id) is False
        assert self.db.mark_clef_join_scored(sample_chat_id, sample_user_id) is True
        assert self.db.has_clef_join_scored(sample_chat_id, sample_user_id) is True
        assert self.db.mark_clef_message_scored(sample_chat_id, sample_user_id) is True
        assert self.db.has_clef_message_scored(sample_chat_id, sample_user_id) is True

    def test_record_clef_message_score_success_increments(self, sample_chat_id, sample_user_id):
        assert self.db.record_clef_message_score_success(sample_chat_id, sample_user_id)
        assert self.db.get_clef_message_score_count(sample_chat_id, sample_user_id) == 1
        assert self.db.record_clef_message_score_success(sample_chat_id, sample_user_id)
        assert self.db.get_clef_message_score_count(sample_chat_id, sample_user_id) == 2

    def test_ban_and_action_log(self, sample_chat_id, sample_user_id):
        ban_id = self.db.add_ban_record(
            chat_id=sample_chat_id,
            user_id=sample_user_id,
            reason="clef test",
            banned_by=1,
        )
        assert ban_id > 0
        log_id = self.db.add_action_log(
            chat_id=sample_chat_id,
            action_type="clef_message_ban",
            user_id=sample_user_id,
            target_content="sample",
            reason="test",
        )
        assert log_id > 0
        logs = self.db.get_action_logs(sample_chat_id, limit=5)
        assert len(logs) == 1
