"""测试辅助函数。"""


def configure_clef_config_mock(cfg) -> None:
    """patch Config 时补齐 clef 相关字段，避免 MagicMock 进入评分逻辑。"""
    from config import Config as RealConfig

    cfg.CLEF_ENABLED = True
    cfg.CLEF_NEW_MEMBER_WINDOW_HOURS = RealConfig.CLEF_NEW_MEMBER_WINDOW_HOURS
    cfg.CLEF_NEW_MEMBER_MAX_MESSAGES = RealConfig.CLEF_NEW_MEMBER_MAX_MESSAGES
    cfg.VARIANT_REVIEW_CONFIG = RealConfig.VARIANT_REVIEW_CONFIG
