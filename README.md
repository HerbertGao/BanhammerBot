# Banhammer Bot 🤖

基于 [python-telegram-bot](https://github.com/python-telegram-bot/python-telegram-bot) 的群组 Bot：**Cloudflare clef-flash 入群/首条广告检测**与**管理员呼叫**。旧版黑名单、举报与记录频道等功能已移除。

## 功能特性

### clef 置信度封禁

- **入群评分**：新成员入群时根据昵称 + 简介调用 clef-flash；`is_ad ≥ CLEF_AUTO_KICK_THRESHOLD`（默认 **0.80**）时删服务消息（若有）并**永久**本群封禁。
- **首条消息评分**：成员首条文本/说明；无字但贴纸带 `set_name` 时，用贴纸包标题（可附带 `set_name`）作正文，不识图。
- **慢变体复评**（默认关闭，`CLEF_VARIANT_MODE=off`）：已对首条评过分的用户，在证据足够时对**当前消息**再问模型；`enforce` 模式下达标则删当前消息并封禁，`shadow` 只记录 would 动作。
- **fail-open**：clef API 失败时放行，且不写入「已评分」标记。
- **豁免**：群主/管理员消息不检测；频道代发、匿名管理员、Telegram 服务身份（如 `777000`）不评分、不封禁。

封禁通过 Telegram `ban_chat_member`（**不传解封时间，即永久封禁**）完成，并写入本库 `ban_records` / `action_logs`。群主/管理员可在 Telegram 中手动解封；本 Bot **不提供** `/unban`。**不再**维护本群或通用黑名单，clef 命中后**不会**把用户 ID 写入任何黑名单表。

### 管理员呼叫

- 群消息中含 `@admin`（不区分大小写）时回复管理员列表（排除机器人）。
- `/admin` 查看当前群管理员列表。

### 命令

| 命令 | 说明 |
|------|------|
| `/start` | 欢迎与功能概览 |
| `/help` | 帮助（clef、变体模式、管理员呼叫） |
| `/admin` | 列出群组管理员 |

## 安装和配置

### 1. 克隆与依赖

```bash
git clone https://github.com/HerbertGao/BanhammerBot
cd BanhammerBot
pip install -r requirements.txt
```

### 2. 环境变量

```bash
cp env.example .env
```

必填与常用项（完整列表见 `env.example`）：

```env
BOT_TOKEN=your_bot_token_here
LOG_LEVEL=INFO
DATABASE_URL=sqlite:///data/banhammer_bot.db

# clef（Account ID + Token 齐备时默认开启；可设 CLEF_ENABLED=false 关闭）
CLOUDFLARE_ACCOUNT_ID=
CLOUDFLARE_AI_TOKEN=
CLEF_AUTO_KICK_THRESHOLD=0.80
CLEF_TIMEOUT=15
# 可选：JSON，键为群 chat_id，值为 clef 群主题说明。仅配置的群启用 F2「与本群主题无关的推广」。
# 未配置的群保持 v4.2。示例：
# CLEF_GROUP_TOPICS={"-1001188553671":"高考倒计时（高考、备考复习、志愿填报等高考相关话题）"}
# CLEF_NEW_MEMBER_WINDOW_HOURS=72
# CLEF_NEW_MEMBER_MAX_MESSAGES=10

# 慢变体复评：off | shadow | enforce（默认 off）
# CLEF_VARIANT_MODE=off
# CLEF_VARIANT_CHAT_IDS=
```

Token **不要**提交到仓库。Bot 需在 `run_polling` 中接收 `chat_member` 与 `message` 更新（代码已配置）。

### 3. 获取 Bot Token

在 [@BotFather](https://t.me/BotFather) 创建 Bot，将 Token 写入 `.env` 的 `BOT_TOKEN`。

### 4. 运行

```bash
python main.py
```

Docker 部署见 [DOCKER.md](DOCKER.md)。

## clef 行为说明（摘要）

- **新成员窗口**：仅当完成**入群资料** clef 后写入 `join_profile_scored_at` 的用户，在 `CLEF_NEW_MEMBER_WINDOW_HOURS`（默认 72）内每条可评分消息都会送 clef，直至 `CLEF_NEW_MEMBER_MAX_MESSAGES`（默认 10，含首条；设为 `0` 表示窗口内不限条数）。窗口已过期但首条消息尚未评分时仍会评首条。无 `join_profile_scored_at` 的老成员仍只评首条。`CLEF_NEW_MEMBER_WINDOW_HOURS=0` 时退回仅评首条。
- 贴纸包标题按 `set_name` 进程内缓存（TTL + LRU）。
- 变体复评不替代首条路径，不降低 0.80；`risk` 不参与封禁判定。摘录与骨架仅短期存库，不进普通日志。
- **解封后再入群**：若 `clef_scored_users` 中仍有 `join_scored_at` / `message_scored_at`，不会再次跑入群/首条 clef，且无 user 黑名单兜底——需在 Telegram 侧管理封禁与成员资格。

## 升级：旧黑名单数据备份与清理

从带黑名单的版本升级时，**首次** `DatabaseManager.init_database()` 会执行一次性迁移（`database.blacklist_purge`）：

1. 将以下表的数据导出为 **与数据库同目录** 的 JSON：  
   `{数据库路径}.blacklist_backup.{UTC时间}.json`  
   涉及表：`group_blacklists`、`global_blacklists`、`group_settings`、`text_report_counts`
2. 删除上述四张表，并在 `schema_migrations` 记录 `blacklist_purge_v1`

**不清理**：`clef_scored_users`、变体复评相关表、`ban_records`、`action_logs`。

### 回滚迁移（维护窗口内自行操作）

在停机维护、**已备份 JSON** 的前提下，于 Python 中执行：

```python
from database.blacklist_purge import restore_blacklist_backup

restore_blacklist_backup("/path/to/banhammer_bot.db", "/path/to/banhammer_bot.db.blacklist_backup.20251218T120000Z.json")
```

成功后会重建四张表并写回备份数据，并清除迁移标记。**回滚只恢复黑名单相关表**；若需完整回到旧版代码，还须检出升级前的程序版本。本仓库当前分支已不再包含黑名单业务逻辑。

升级前请自行备份整个数据库文件；生产环境请在测试库验证后再操作。

## 权限说明

- **群主/管理员**：群消息跳过 clef 检测；可在群内使用 `/admin` 等命令。
- **Bot**：需要**删除消息**与**封禁用户**权限。

## 项目结构

```
BanhammerBot/
├── main.py                 # 程序入口
├── src/
│   ├── bot.py              # Bot 主类与路由
│   ├── config.py           # 配置
│   ├── database/
│   │   ├── models.py       # SQLite（clef、封禁日志、变体）
│   │   └── blacklist_purge.py  # 旧黑名单备份/清理/回滚
│   ├── handlers/
│   │   ├── clef_handler.py
│   │   └── admin_handler.py
│   └── services/           # clef 客户端、变体复评等
├── tests/
├── env.example
└── pyproject.toml
```

开发说明见 [README_DEV.md](README_DEV.md)。

## 注意事项

1. 定期备份 `banhammer_bot.db`（及升级时生成的 `*.blacklist_backup.*.json`）。
2. 查看日志：`logs/banhammer_bot.log`（路径因部署方式而异）。
3. clef 凭证缺失或不完整时，入群/首条检测不会生效（配置校验会给出警告）。

## 许可证

MIT

## 贡献

欢迎 Issue 与 Pull Request。