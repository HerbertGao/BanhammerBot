import sqlite3
import time
from datetime import datetime, timezone
from functools import wraps
from typing import Callable, Dict, List, Optional

from config import Config
from database import variant_store
from database.blacklist_purge import purge_legacy_blacklist_tables
from utils.logger import logger


def retry_on_operational_error(
    max_retries: int = 3, base_delay: float = 0.1, max_delay: float = 2.0
) -> Callable:
    """装饰器：针对 SQLite OperationalError 进行重试"""

    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args, **kwargs):
            last_error = None

            for attempt in range(max_retries + 1):
                try:
                    return func(*args, **kwargs)
                except sqlite3.OperationalError as e:
                    last_error = e

                    if attempt >= max_retries:
                        logger.error(
                            f"{func.__name__} 失败（OperationalError，已重试 {max_retries} 次）: {e}",
                            exc_info=True,
                        )
                        raise

                    delay = min(base_delay * (2**attempt), max_delay)

                    logger.warning(
                        f"{func.__name__} 遇到 OperationalError（尝试 {attempt + 1}/{max_retries + 1}），"
                        f"{delay:.2f}s 后重试: {e}"
                    )

                    time.sleep(delay)

            raise last_error  # type: ignore

        return wrapper

    return decorator


def _parse_sqlite_timestamp(value: object) -> Optional[float]:
    """将 clef_scored_users 中的 TIMESTAMP 转为 UTC epoch 秒。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        elif " " in text and "T" not in text:
            dt = datetime.fromisoformat(text.replace(" ", "T"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _migrate_clef_scored_users(cursor: sqlite3.Cursor) -> None:
    """向后兼容：新增 message_score_count / join_profile_scored_at 并初始化历史行。"""
    columns = {row[1] for row in cursor.execute("PRAGMA table_info(clef_scored_users)").fetchall()}
    if "message_score_count" not in columns:
        cursor.execute("""
            ALTER TABLE clef_scored_users
            ADD COLUMN message_score_count INTEGER NOT NULL DEFAULT 0
            """)
        cursor.execute("""
            UPDATE clef_scored_users
            SET message_score_count = 1
            WHERE message_scored_at IS NOT NULL
              AND message_score_count = 0
            """)
    if "join_profile_scored_at" not in columns:
        cursor.execute("""
            ALTER TABLE clef_scored_users
            ADD COLUMN join_profile_scored_at TIMESTAMP NULL
            """)
        cursor.execute("""
            UPDATE clef_scored_users
            SET join_profile_scored_at = join_scored_at
            WHERE join_scored_at IS NOT NULL
              AND join_profile_scored_at IS NULL
              AND (
                message_scored_at IS NULL
                OR join_scored_at < message_scored_at
                OR (
                  join_scored_at > message_scored_at
                  AND NOT EXISTS (
                    SELECT 1 FROM action_logs a
                    WHERE a.chat_id = clef_scored_users.chat_id
                      AND a.user_id = clef_scored_users.user_id
                      AND a.action_type IN ('clef_message_ban', 'clef_variant_ban')
                  )
                )
                OR (
                  join_scored_at = message_scored_at
                  AND EXISTS (
                    SELECT 1 FROM action_logs a
                    WHERE a.chat_id = clef_scored_users.chat_id
                      AND a.user_id = clef_scored_users.user_id
                      AND a.action_type = 'clef_join_ban'
                  )
                )
              )
            """)


class DatabaseManager:
    """数据库管理器（clef 评分、封禁记录、变体复评）。"""

    def __init__(self, db_path: str = "banhammer_bot.db"):
        self.db_path = db_path
        self.init_database()

    def init_database(self):
        """初始化数据库表，并在升级时备份清理旧黑名单数据。"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()

                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS ban_records (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        chat_id INTEGER NOT NULL,
                        user_id INTEGER NOT NULL,
                        reason TEXT NOT NULL,
                        banned_by INTEGER NOT NULL,
                        banned_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        unbanned_at TIMESTAMP NULL,
                        unbanned_by INTEGER NULL,
                        is_active BOOLEAN DEFAULT 1
                    )
                """)

                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS action_logs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        chat_id INTEGER NOT NULL,
                        action_type TEXT NOT NULL,
                        user_id INTEGER NOT NULL,
                        target_content TEXT NULL,
                        reason TEXT NULL,
                        timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                """)

                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS clef_scored_users (
                        chat_id INTEGER NOT NULL,
                        user_id INTEGER NOT NULL,
                        join_scored_at TIMESTAMP NULL,
                        message_scored_at TIMESTAMP NULL,
                        PRIMARY KEY (chat_id, user_id)
                    )
                """)
                _migrate_clef_scored_users(cursor)
                variant_store.create_tables(cursor)

                conn.commit()
                logger.info("数据库初始化完成")

            purge_legacy_blacklist_tables(self.db_path)

        except Exception as e:
            logger.error(f"数据库初始化失败: {e}", exc_info=True)
            raise

    def add_ban_record(self, chat_id: int, user_id: int, reason: str, banned_by: int) -> int:
        """添加封禁记录"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    INSERT INTO ban_records (chat_id, user_id, reason, banned_by)
                    VALUES (?, ?, ?, ?)
                """,
                    (chat_id, user_id, reason, banned_by),
                )
                conn.commit()
                ban_id = cursor.lastrowid
                logger.info(f"已添加封禁记录: {ban_id} - {user_id} - {reason}")
                return ban_id
        except Exception as e:
            logger.error(f"添加封禁记录失败: {e}", exc_info=True)
            return 0

    def get_clef_scored_user(self, chat_id: int, user_id: int) -> Optional[Dict]:
        """获取用户在该群的 clef 评分记录。"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT chat_id, user_id, join_scored_at, message_scored_at,
                           message_score_count, join_profile_scored_at
                    FROM clef_scored_users
                    WHERE chat_id = ? AND user_id = ?
                    """,
                    (chat_id, user_id),
                )
                row = cursor.fetchone()
                if not row:
                    return None
                return {
                    "chat_id": row[0],
                    "user_id": row[1],
                    "join_scored_at": row[2],
                    "message_scored_at": row[3],
                    "message_score_count": int(row[4] or 0),
                    "join_profile_scored_at": row[5],
                }
        except Exception as e:
            logger.error(f"查询 clef_scored_users 失败: {e}", exc_info=True)
            return None

    def mark_clef_join_scored(self, chat_id: int, user_id: int) -> bool:
        """标记已完成入群资料 clef 评分（同时启用新成员消息窗口锚点）。"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    INSERT INTO clef_scored_users (
                        chat_id, user_id, join_scored_at, join_profile_scored_at
                    )
                    VALUES (?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    ON CONFLICT(chat_id, user_id) DO UPDATE SET
                        join_scored_at = COALESCE(
                            clef_scored_users.join_scored_at, CURRENT_TIMESTAMP
                        ),
                        join_profile_scored_at = COALESCE(
                            clef_scored_users.join_profile_scored_at, CURRENT_TIMESTAMP
                        )
                    """,
                    (chat_id, user_id),
                )
                conn.commit()
                return True
        except Exception as e:
            logger.error(f"标记 clef join_scored 失败: {e}", exc_info=True)
            return False

    def mark_clef_join_scored_for_rejoin_block(self, chat_id: int, user_id: int) -> bool:
        """封禁后仅阻止入群路径复评，不写入 join_profile_scored_at。"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    INSERT INTO clef_scored_users (chat_id, user_id, join_scored_at)
                    VALUES (?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(chat_id, user_id) DO UPDATE SET
                        join_scored_at = COALESCE(
                            clef_scored_users.join_scored_at, CURRENT_TIMESTAMP
                        )
                    """,
                    (chat_id, user_id),
                )
                conn.commit()
                return True
        except Exception as e:
            logger.error(f"标记 clef join 封禁关闭失败: {e}", exc_info=True)
            return False

    def mark_clef_message_scored(self, chat_id: int, user_id: int) -> bool:
        """标记已完成首条消息 clef 评分（测试/兼容；不增加 message_score_count）。"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    INSERT INTO clef_scored_users (chat_id, user_id, message_scored_at)
                    VALUES (?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(chat_id, user_id) DO UPDATE SET
                        message_scored_at = COALESCE(
                            clef_scored_users.message_scored_at, CURRENT_TIMESTAMP
                        )
                    """,
                    (chat_id, user_id),
                )
                conn.commit()
                return True
        except Exception as e:
            logger.error(f"标记 clef message_scored 失败: {e}", exc_info=True)
            return False

    def record_clef_message_score_success(self, chat_id: int, user_id: int) -> bool:
        """clef 成功返回分数后：保留首条 message_scored_at，并累加评分条数。"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    INSERT INTO clef_scored_users (
                        chat_id, user_id, message_scored_at, message_score_count
                    )
                    VALUES (?, ?, CURRENT_TIMESTAMP, 1)
                    ON CONFLICT(chat_id, user_id) DO UPDATE SET
                        message_scored_at = COALESCE(
                            clef_scored_users.message_scored_at, CURRENT_TIMESTAMP
                        ),
                        message_score_count = COALESCE(
                            clef_scored_users.message_score_count, 0
                        ) + 1
                    """,
                    (chat_id, user_id),
                )
                conn.commit()
                return True
        except Exception as e:
            logger.error(f"记录 clef 消息评分成功失败: {e}", exc_info=True)
            return False

    def get_clef_message_score_count(self, chat_id: int, user_id: int) -> int:
        record = self.get_clef_scored_user(chat_id, user_id)
        if not record:
            return 0
        return int(record.get("message_score_count") or 0)

    def is_within_clef_new_member_window(
        self, chat_id: int, user_id: int, window_hours: int, *, now: float | None = None
    ) -> bool:
        """join_profile_scored_at 起算 window_hours 内为 True。"""
        if window_hours <= 0:
            return False
        record = self.get_clef_scored_user(chat_id, user_id)
        if not record or not record.get("join_profile_scored_at"):
            return False
        joined_at = _parse_sqlite_timestamp(record["join_profile_scored_at"])
        if joined_at is None:
            return False
        current = time.time() if now is None else now
        return current - joined_at <= window_hours * 3600

    def has_clef_message_scored(self, chat_id: int, user_id: int) -> bool:
        """是否已对首条消息评过分。"""
        record = self.get_clef_scored_user(chat_id, user_id)
        return bool(record and record.get("message_scored_at"))

    def has_clef_join_scored(self, chat_id: int, user_id: int) -> bool:
        """是否已对入群资料评过分。"""
        record = self.get_clef_scored_user(chat_id, user_id)
        return bool(record and record.get("join_scored_at"))

    def refresh_clef_new_member_on_rejoin(self, chat_id: int, user_id: int) -> bool:
        """重新入群：清零消息评分会话，允许再次走完整的入群资料评分与新成员窗口。"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    UPDATE clef_scored_users
                    SET join_scored_at = NULL,
                        join_profile_scored_at = NULL,
                        message_scored_at = NULL,
                        message_score_count = 0
                    WHERE chat_id = ? AND user_id = ?
                    """,
                    (chat_id, user_id),
                )
                conn.commit()
                return cursor.rowcount > 0
        except Exception as e:
            logger.error(f"刷新 clef 新成员入群窗口失败: {e}", exc_info=True)
            return False

    def add_action_log(
        self,
        chat_id: int,
        action_type: str,
        user_id: int,
        target_content: str = None,
        reason: str = None,
    ) -> int:
        """添加操作日志，返回日志ID"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    INSERT INTO action_logs (chat_id, action_type, user_id, target_content, reason)
                    VALUES (?, ?, ?, ?, ?)
                """,
                    (chat_id, action_type, user_id, target_content, reason),
                )
                conn.commit()
                log_id = cursor.lastrowid
                logger.info(f"已添加操作日志: {log_id} - {action_type} - {user_id}")
                return log_id
        except Exception as e:
            logger.error(f"添加操作日志失败: {e}", exc_info=True)
            return 0

    def get_action_logs(self, chat_id: int, limit: int = 50) -> List[Dict]:
        """获取操作日志"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT action_type, user_id, target_content, reason, timestamp
                    FROM action_logs
                    WHERE chat_id = ?
                    ORDER BY timestamp DESC
                    LIMIT ?
                """,
                    (chat_id, limit),
                )

                results = []
                for row in cursor.fetchall():
                    results.append(
                        {
                            "action_type": row[0],
                            "user_id": row[1],
                            "target_content": row[2],
                            "reason": row[3],
                            "timestamp": row[4],
                        }
                    )
                return results
        except Exception as e:
            logger.error(f"获取操作日志失败: {e}", exc_info=True)
            return []

    def clear_variant_tracking(self, chat_id: int, user_id: int) -> None:
        """清掉该用户在本群的变体窗口，保留 clef 已评分标记。"""
        variant_store.clear_user(self.db_path, chat_id, user_id)

    def cleanup_variant_tracking(self, now: float | None = None) -> dict[str, int]:
        """删除过期变体样本。不触碰 clef_scored_users。"""
        ttl = Config.VARIANT_REVIEW_CONFIG.get("sample_ttl_seconds", 129600)
        return variant_store.cleanup(
            self.db_path,
            now=time.time() if now is None else now,
            ttl_seconds=float(ttl),
        )
