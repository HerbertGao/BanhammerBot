"""旧版黑名单备份与清理。"""

import json
import sqlite3

from database.blacklist_purge import (
    LEGACY_TABLES,
    purge_legacy_blacklist_tables,
    restore_blacklist_backup,
)
from database.models import DatabaseManager


def _create_legacy_db(path: str) -> None:
    with sqlite3.connect(path) as conn:
        conn.execute("""
            CREATE TABLE group_blacklists (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                blacklist_type TEXT NOT NULL,
                blacklist_content TEXT NOT NULL,
                created_by INTEGER NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            INSERT INTO group_blacklists (chat_id, blacklist_type, blacklist_content, created_by)
            VALUES (-100, 'link', 'https://example.test', 1)
        """)
        conn.commit()


class TestBlacklistPurge:
    def test_purge_backs_up_and_drops_legacy_tables(self, temp_db_path):
        _create_legacy_db(temp_db_path)
        backup = purge_legacy_blacklist_tables(temp_db_path)
        assert backup is not None
        payload = json.loads(open(backup, encoding="utf-8").read())
        assert payload["tables"]["group_blacklists"]
        with sqlite3.connect(temp_db_path) as conn:
            for table in LEGACY_TABLES:
                row = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                    (table,),
                ).fetchone()
                assert row is None

    def test_database_manager_runs_purge_on_init(self, temp_db_path):
        _create_legacy_db(temp_db_path)
        DatabaseManager(temp_db_path)
        with sqlite3.connect(temp_db_path) as conn:
            assert (
                conn.execute("SELECT 1 FROM sqlite_master WHERE name='group_blacklists'").fetchone()
                is None
            )

    def test_restore_blacklist_backup(self, temp_db_path):
        _create_legacy_db(temp_db_path)
        backup = purge_legacy_blacklist_tables(temp_db_path)
        assert restore_blacklist_backup(temp_db_path, backup) is True
        with sqlite3.connect(temp_db_path) as conn:
            count = conn.execute("SELECT COUNT(*) FROM group_blacklists").fetchone()[0]
            assert count == 1

    def test_second_purge_is_no_op(self, temp_db_path):
        _create_legacy_db(temp_db_path)
        first = purge_legacy_blacklist_tables(temp_db_path)
        second = purge_legacy_blacklist_tables(temp_db_path)
        assert first is not None
        assert second is None
