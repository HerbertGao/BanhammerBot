"""群主题 F2 拼接所需的 is_ad 固定锚点（与外置 TOML 的 is_ad 节对应）。"""

IS_AD_AFTER_RULE_4 = (
    "4. 硬广服务号：昵称、简介或消息像业务广告牌/服务菜单，在卖灰产服务或实物灰市。"
    "包括整段罗列灰产服务（域名防红、谷歌防红、爆红、美国实卡接码、接码、打码、代申诉、抗投诉），"
    "以及实物灰市销售：抵押车、走私车、水车、天津港半价车、走私电子产品、免税手机等。"
    "业务招牌式昵称（如「…专卖」「…批发」）再配半价/走私/抵押/水车话术，"
    "或短招牌本身（如「抵押车专卖🔥」）就是硬广，不必有长文案、价格表或链接\n"
)
IS_AD_NEG_FIRST_BULLET = "- 正常聊天、自我介绍、介绍自己的开源项目或 Bot\n"


def is_ad_group_topic_composable(base: str) -> bool:
    """外置 is_ad 若改掉锚点，则无法自动插入 rule_5，应降级或整段覆盖。"""
    return IS_AD_AFTER_RULE_4 in base and IS_AD_NEG_FIRST_BULLET in base
