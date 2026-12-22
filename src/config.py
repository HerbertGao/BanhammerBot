import json
import os
import re
from functools import lru_cache

from dotenv import load_dotenv

# 加载环境变量
load_dotenv()


def _validate_bot_token(token: str | None) -> list[str]:
    """验证 Bot Token 格式

    Args:
        token: Bot Token 字符串

    Returns:
        list[str]: 验证错误列表（空列表表示验证通过）
    """
    errors = []

    if not token:
        errors.append("环境变量 BOT_TOKEN 未设置")
        return errors

    # Telegram Bot Token 格式: <bot_id>:<hash>
    # 示例: 123456789:ABCdefGHIjklMNOpqrsTUVwxyz-1234567890
    token_pattern = r"^\d+:[A-Za-z0-9_-]{35,}$"

    if not re.match(token_pattern, token):
        errors.append(
            f"BOT_TOKEN 格式无效。正确格式: <bot_id>:<hash> "
            f"(示例: 123456789:ABCdefGHIjklMNOpqrsTUVwxyz-1234567890)"
        )
        return errors

    # 检查长度
    if len(token) < 45:
        errors.append(
            f"BOT_TOKEN 长度可疑 ({len(token)} 字符)，"
            f"正常的 Telegram Bot Token 应该至少 45 字符"
        )

    return errors


def _parse_bool_env(name: str, default: bool) -> bool:
    """解析布尔环境变量。

    接受 true/1/yes/on 与 false/0/no/off（大小写不敏感）。
    未设置时返回 default。
    """
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    value = str(raw).strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    return default


def _parse_float_env(name: str, default: float) -> float:
    """解析浮点环境变量，非法值回退 default。"""
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return float(str(raw).strip())
    except ValueError:
        return default


def _parse_int_env(name: str, default: int, minimum: int, maximum: int) -> int:
    """解析整数环境变量。越界或非法时回退 default。"""
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        return default
    if value < minimum or value > maximum:
        return default
    return value


def parse_variant_mode(raw: str | None) -> str:
    """变体复评模式。无法识别时关闭，避免误开处罚。"""
    if raw is None or not str(raw).strip():
        return "off"
    value = str(raw).strip().lower()
    if value in {"off", "shadow", "enforce"}:
        return value
    return "off"


def _parse_clef_group_topics() -> dict[int, str]:
    """解析 CLEF_GROUP_TOPICS：JSON 对象，键为群 chat_id，值为群主题说明。

    示例：{"-1001188553671":"高考倒计时（高考、备考复习、志愿填报等高考相关话题）"}
    解析失败或空环境变量时返回空 dict；未配置的群不传群主题，保持 v4.2 行为。
    """
    raw = os.getenv("CLEF_GROUP_TOPICS", "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    parsed: dict[int, str] = {}
    for key, value in data.items():
        if not isinstance(value, str):
            continue
        topic = " ".join(value.split()).strip()
        if not topic:
            continue
        try:
            chat_id = int(str(key).strip())
        except ValueError:
            continue
        parsed[chat_id] = topic
    return parsed


def _parse_chat_ids(name: str) -> frozenset[int]:
    """逗号分隔的群 ID。空表示不按群限制。"""
    raw = os.getenv(name, "")
    parsed: list[int] = []
    for part in str(raw).split(","):
        text = part.strip()
        if not text:
            continue
        try:
            parsed.append(int(text))
        except ValueError:
            continue
    return frozenset(parsed)


class Config:
    """Bot 配置类"""

    # Bot Token
    BOT_TOKEN = os.getenv("BOT_TOKEN")

    # 日志配置
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

    # 数据库配置
    DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///banhammer_bot.db")

    # 网络配置
    NETWORK_CONFIG = {
        "use_proxy": False,  # 是否使用代理
        "proxy_url": None,  # 代理URL (例如: http://127.0.0.1:7890)
        "timeout": 30,  # 连接超时时间(秒)
        "retry_count": 3,  # 重试次数
    }

    # 数据库清理配置
    DATABASE_CLEANUP_CONFIG = {
        "enabled": True,  # 是否启用定期数据库清理
        "hour": 3,  # 每日清理时间（小时，0-23）
        "minute": 0,  # 每日清理时间（分钟，0-59）
    }

    # 数据库重试配置
    DATABASE_RETRY_CONFIG = {
        "max_retries": 3,  # 最大重试次数
        "base_delay": 0.1,  # 基础延迟时间（秒）
        "max_delay": 2.0,  # 最大延迟时间（秒）
    }

    # Cloudflare Workers AI / clef-flash（中文区入群与首条广告检测）
    CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip() or None
    CLOUDFLARE_AI_TOKEN = os.getenv("CLOUDFLARE_AI_TOKEN", "").strip() or None
    # CLEF_ENABLED：显式 false 关闭；未设置时仅在 Account ID + Token 都有时默认开启
    _clef_creds_ready = bool(CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_AI_TOKEN)
    _clef_enabled_raw = os.getenv("CLEF_ENABLED")
    if _clef_enabled_raw is not None and str(_clef_enabled_raw).strip() != "":
        CLEF_ENABLED = _parse_bool_env("CLEF_ENABLED", False)
    else:
        CLEF_ENABLED = _clef_creds_ready
    _clef_threshold = _parse_float_env("CLEF_AUTO_KICK_THRESHOLD", 0.80)
    CLEF_AUTO_KICK_THRESHOLD = _clef_threshold if 0.0 < _clef_threshold <= 1.0 else 0.80
    CLEF_TIMEOUT = _parse_float_env("CLEF_TIMEOUT", 15.0)
    # 启动时快照；运行时 lookup 走 get_clef_group_topic() / _clef_group_topics_index()
    CLEF_GROUP_TOPICS = _parse_clef_group_topics()
    # 新成员入群后窗口期内逐条消息 clef（需有 join_scored_at）。0 表示仅评首条（与旧行为一致）。
    CLEF_NEW_MEMBER_WINDOW_HOURS = _parse_int_env("CLEF_NEW_MEMBER_WINDOW_HOURS", 72, 0, 8760)
    # 窗口内单用户最多评分条数（含首条）。0 表示窗口内不设条数上限。
    CLEF_NEW_MEMBER_MAX_MESSAGES = _parse_int_env("CLEF_NEW_MEMBER_MAX_MESSAGES", 10, 0, 1000)

    # 慢变体复评。默认关闭。下面的数字是未实测的保守假设，需影子流量再调。
    # 次数、相似度和间隔只决定要不要再问模型，不能直接删除或封禁。
    VARIANT_REVIEW_CONFIG = {
        "mode": parse_variant_mode(os.getenv("CLEF_VARIANT_MODE")),
        "chat_ids": _parse_chat_ids("CLEF_VARIANT_CHAT_IDS"),
        "min_similar": _parse_int_env("CLEF_VARIANT_MIN_SIMILAR", 4, 3, 20),
        "min_span_seconds": _parse_int_env("CLEF_VARIANT_MIN_SPAN_SECONDS", 1200, 300, 86400),
        "cooldown_seconds": _parse_int_env("CLEF_VARIANT_COOLDOWN_SECONDS", 3600, 60, 86400),
        "max_reviews": _parse_int_env("CLEF_VARIANT_MAX_REVIEWS", 4, 1, 20),
        "window_seconds": _parse_int_env("CLEF_VARIANT_WINDOW_SECONDS", 86400, 3600, 604800),
        "backoff_seconds": _parse_int_env("CLEF_VARIANT_BACKOFF_SECONDS", 21600, 300, 604800),
        "failure_cooldown_seconds": _parse_int_env(
            "CLEF_VARIANT_FAILURE_COOLDOWN_SECONDS", 900, 30, 86400
        ),
        "sample_ttl_seconds": _parse_int_env(
            "CLEF_VARIANT_SAMPLE_TTL_SECONDS", 129600, 3600, 604800
        ),
        "max_samples": _parse_int_env("CLEF_VARIANT_MAX_SAMPLES", 8, 4, 20),
        "excerpt_chars": 80,
        "skeleton_chars": 96,
        "current_chars": 400,
        "history_limit": 3,
        "global_hourly_budget": _parse_int_env("CLEF_VARIANT_GLOBAL_HOURLY", 60, 1, 10000),
        "max_inflight": _parse_int_env("CLEF_VARIANT_MAX_INFLIGHT", 2, 1, 20),
        "similarity_ratio": 0.90,
        "plain_ratio": 0.96,
        "min_length_ratio": 0.75,
        "inflight_hold_seconds": 30,
    }


@lru_cache(maxsize=1)
def _clef_group_topics_index() -> dict[int, str]:
    """惰性读取，便于测试通过 monkeypatch 环境变量后 clear_cache 再加载。"""
    return _parse_clef_group_topics()


def get_clef_group_topic(chat_id: int) -> str | None:
    """返回该群的 clef 群主题；未配置时 None（不写入 state、不启用 F2 规则）。"""
    return _clef_group_topics_index().get(chat_id)


def _warn_variant_mode(warnings: list[str]) -> None:
    """无法识别的模式保持关闭，并给出提示。"""
    raw_variant_mode = os.getenv("CLEF_VARIANT_MODE")
    if raw_variant_mode is None or not str(raw_variant_mode).strip():
        return
    if str(raw_variant_mode).strip().lower() in {"off", "shadow", "enforce"}:
        return
    warnings.append(f"CLEF_VARIANT_MODE={raw_variant_mode!r} 无法识别，变体复评保持关闭。")


def validate_config() -> tuple[bool, list[str]]:
    """验证配置完整性

    检查所有必需的环境变量是否正确设置

    Returns:
        tuple[bool, list[str]]: (验证是否通过, 错误/警告消息列表)
    """
    errors = []
    warnings = []

    # 验证 BOT_TOKEN（必需）
    token_errors = _validate_bot_token(Config.BOT_TOKEN)
    errors.extend(token_errors)

    # 验证 LOG_LEVEL（可选，但检查有效性）
    valid_log_levels = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
    if Config.LOG_LEVEL.upper() not in valid_log_levels:
        warnings.append(
            f"LOG_LEVEL 值 '{Config.LOG_LEVEL}' 可能无效。" f"有效值: {', '.join(valid_log_levels)}"
        )

    # 验证 DATABASE_URL 格式（可选，但检查基本格式）
    if Config.DATABASE_URL and not (
        Config.DATABASE_URL.startswith("sqlite:")
        or Config.DATABASE_URL.startswith("postgresql:")
        or Config.DATABASE_URL.startswith("mysql:")
    ):
        warnings.append(
            f"DATABASE_URL 格式可能无效: {Config.DATABASE_URL}。"
            f"应以 sqlite:, postgresql:, 或 mysql: 开头"
        )

    # clef-flash：凭证不完整时提示
    has_cf_id = bool(Config.CLOUDFLARE_ACCOUNT_ID)
    has_cf_token = bool(Config.CLOUDFLARE_AI_TOKEN)
    if has_cf_id != has_cf_token:
        warnings.append(
            "Cloudflare clef-flash 凭证不完整：需要同时设置 "
            "CLOUDFLARE_ACCOUNT_ID 与 CLOUDFLARE_AI_TOKEN（或设置 CLEF_ENABLED=false）。"
        )
    elif Config.CLEF_ENABLED and not (has_cf_id and has_cf_token):
        warnings.append(
            "CLEF_ENABLED=true 但未配置 CLOUDFLARE_ACCOUNT_ID / CLOUDFLARE_AI_TOKEN，"
            "入群广告检测将不会生效。"
        )
    raw_threshold = os.getenv("CLEF_AUTO_KICK_THRESHOLD")
    if raw_threshold is not None and str(raw_threshold).strip():
        try:
            parsed_threshold = float(str(raw_threshold).strip())
            threshold_invalid = not (0.0 < parsed_threshold <= 1.0)
        except ValueError:
            threshold_invalid = True
        if threshold_invalid:
            warnings.append(
                f"CLEF_AUTO_KICK_THRESHOLD={raw_threshold!r} 不在 (0, 1]，已改用 0.80。"
            )

    _warn_variant_mode(warnings)

    # 合并错误和警告
    all_messages = []
    if errors:
        all_messages.extend([f"❌ 错误: {err}" for err in errors])
    if warnings:
        all_messages.extend([f"⚠️  警告: {warn}" for warn in warnings])

    # 如果有错误则验证失败，仅有警告则通过
    is_valid = len(errors) == 0

    return is_valid, all_messages
