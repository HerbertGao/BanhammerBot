"""数据库高级功能测试。"""

import pytest

from database.models import DatabaseManager


class TestDatabaseAdvanced:
    @pytest.fixture(autouse=True)
    def setup(self, temp_db_path):
        self.db = DatabaseManager(temp_db_path)

    def test_cleanup_variant_tracking_empty(self):
        result = self.db.cleanup_variant_tracking(now=1_700_000_000.0)
        assert result["samples"] == 0

    def test_clear_variant_tracking_no_error(self, sample_chat_id, sample_user_id):
        self.db.clear_variant_tracking(sample_chat_id, sample_user_id)
