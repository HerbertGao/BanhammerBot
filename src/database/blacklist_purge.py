"""一次性备份并清理旧版黑名单表，支持从备份文件回滚。

清理范围：group_blacklists、global_blacklists、group_settings、text_report_counts。
不触碰 clef_scored_users、变体复评表、ban_records、action_logs。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from utils.logger import logger

MIGRATION_KEY = "blacklist_purge_v1"
BACKUP_VERSION = "blacklist_purge_v1"

LEGACY_TABLES: tuple[str, ...] = (
    "group_blacklists",
    "global_blacklists",
    "group_settings",
    "text_report_counts",
)


def _table_exists(cursor: sqlite3.Cursor, name: str) -> bool:
    cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    )
    return cursor.fetchone() is not None


def _migration_applied(cursor: sqlite3.Cursor) -> bool:
    if not _table_exists(cursor, "schema_migrations"):
        return False
    cursor.execute(
        "SELECT 1 FROM schema_migrations WHERE key = ?",
        (MIGRATION_KEY,),
    )
    return cursor.fetchone() is not None


def _export_table(cursor: sqlite3.Cursor, table: str) -> list[dict[str, Any]]:
    if not _table_exists(cursor, table):
        return []
    cursor.execute(f"SELECT * FROM {table}")
    columns = [description[0] for description in cursor.description]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def _backup_path_for(db_path: str) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return Path(f"{db_path}.blacklist_backup.{stamp}.json")


def purge_legacy_blacklist_tables(db_path: str) -> Optional[str]:
    """若尚未迁移且存在旧表，则备份后删除。返回备份文件路径，无需操作时返回 None。"""
    try:
        with sqlite3.connect(db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            if _migration_applied(cursor):
                return None

            has_legacy = any(_table_exists(cursor, name) for name in LEGACY_TABLES)
            if not has_legacy:
                cursor.execute(
                    """
                    INSERT OR REPLACE INTO schema_migrations (key, value)
                    VALUES (?, ?)
                    """,
                    (MIGRATION_KEY, "no_legacy_tables"),
                )
                conn.commit()
                return None

            payload: dict[str, Any] = {
                "version": BACKUP_VERSION,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "database_path": str(Path(db_path).resolve()),
                "tables": {name: _export_table(cursor, name) for name in LEGACY_TABLES},
            }
            backup_path = _backup_path_for(db_path)
            backup_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            for name in LEGACY_TABLES:
                if _table_exists(cursor, name):
                    cursor.execute(f"DROP TABLE {name}")

            cursor.execute(
                """
                INSERT OR REPLACE INTO schema_migrations (key, value)
                VALUES (?, ?)
                """,
                (MIGRATION_KEY, str(backup_path)),
            )
            conn.commit()
            logger.info(
                f"已备份并清理旧版黑名单数据，备份文件: {backup_path} "
                f"（表: {', '.join(LEGACY_TABLES)}）"
            )
            return str(backup_path)
    except Exception as exc:
        logger.error(f"清理旧版黑名单数据失败: {exc}", exc_info=True)
        raise


def restore_blacklist_backup(db_path: str, backup_path: str) -> bool:
    """从备份 JSON 恢复黑名单相关表（回滚迁移）。成功返回 True。"""
    path = Path(backup_path)
    if not path.is_file():
        logger.error(f"备份文件不存在: {backup_path}")
        return False

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("version") != BACKUP_VERSION:
            logger.error(f"不支持的备份版本: {payload.get('version')}")
            return False

        tables: dict[str, list[dict[str, Any]]] = payload.get("tables") or {}
        with sqlite3.connect(db_path) as conn:
            cursor = conn.cursor()
            for table in LEGACY_TABLES:
                rows = tables.get(table) or []
                if not rows:
                    continue
                if not _table_exists(cursor, table):
                    _recreate_legacy_table(cursor, table)
                columns = list(rows[0].keys())
                placeholders = ", ".join("?" for _ in columns)
                col_list = ", ".join(columns)
                cursor.executemany(
                    f"INSERT OR REPLACE INTO {table} ({col_list}) VALUES ({placeholders})",
                    [tuple(row[col] for col in columns) for row in rows],
                )

            if _table_exists(cursor, "schema_migrations"):
                cursor.execute(
                    "DELETE FROM schema_migrations WHERE key = ?",
                    (MIGRATION_KEY,),
                )
            conn.commit()
        logger.info(f"已从备份恢复黑名单数据: {backup_path}")
        return True
    except Exception as exc:
        logger.error(f"恢复黑名单备份失败: {exc}", exc_info=True)
        return False


def _recreate_legacy_table(cursor: sqlite3.Cursor, table: str) -> None:
    """按旧版结构重建单张表（仅用于回滚）。"""
    ddl = {
        "group_blacklists": """
            CREATE TABLE group_blacklists (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                blacklist_type TEXT NOT NULL,
                blacklist_content TEXT NOT NULL,
                created_by INTEGER NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(chat_id, blacklist_type, blacklist_content)
            )
        """,
        "global_blacklists": """
            CREATE TABLE global_blacklists (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                blacklist_type TEXT NOT NULL,
                blacklist_content TEXT NOT NULL,
                contributed_by INTEGER NOT NULL,
                contributed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                usage_count INTEGER DEFAULT 0,
                UNIQUE(blacklist_type, blacklist_content)
            )
        """,
        "group_settings": """
            CREATE TABLE group_settings (
                chat_id INTEGER PRIMARY KEY,
                contribute_to_global BOOLEAN DEFAULT 0,
                use_global_blacklist BOOLEAN DEFAULT 1,
                log_channel_id INTEGER NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """,
        "text_report_counts": """
            CREATE TABLE text_report_counts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                message_hash TEXT NOT NULL,
                report_count INTEGER DEFAULT 1,
                first_reported_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_reported_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                is_blacklisted BOOLEAN DEFAULT 0,
                UNIQUE(chat_id, user_id, message_hash)
            )
        """,
    }
    statement = ddl.get(table)
    if not statement:
        raise ValueError(f"未知表: {table}")
    cursor.execute(statement)
