import asyncio
import datetime

from telegram import Message, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from config import Config
from database.models import DatabaseManager
from handlers.admin_handler import AdminHandler
from handlers.clef_handler import ClefHandler
from handlers.guest_bot_handler import GuestBotHandler
from services.clef_client import clef_client
from utils.guest_bot_message import guest_bot_reply_filter
from utils.logger import logger
from utils.telegram_identity import is_service_user_id, ordinary_user

# 只接收新消息。不订阅 edited_message / channel_post，
# 变体复评不会作用到编辑历史或频道帖。
POLLED_UPDATE_TYPES = ("message", "callback_query", "chat_member", "my_chat_member")


class BanhammerBot:
    """Banhammer Bot 主类（clef 置信度封禁 + 管理员呼叫）。"""

    def __init__(self):
        self.token = Config.BOT_TOKEN
        self.db = None
        self.clef_handler = None
        self.guest_bot_handler = GuestBotHandler(client=clef_client)
        self.admin_handler = AdminHandler()
        self.application = None

        if not self.token:
            raise ValueError("BOT_TOKEN 未设置，请在 .env 文件中配置")

        try:
            self.db = DatabaseManager()
            logger.info("数据库初始化成功")
            self.clef_handler = ClefHandler(db=self.db)
        except Exception as e:
            logger.error(f"Bot初始化失败: {e}", exc_info=True)
            raise RuntimeError(f"无法初始化Bot: {e}") from e

    def start(self):
        """启动 Bot"""
        logger.info("正在启动 Banhammer Bot...")

        self.application = Application.builder().token(self.token).build()
        self._register_handlers(self.application)

        if self.application.job_queue:
            cleanup_config = Config.DATABASE_CLEANUP_CONFIG
            if cleanup_config.get("enabled", True):
                cleanup_hour = cleanup_config.get("hour", 3)
                cleanup_minute = cleanup_config.get("minute", 0)

                self.application.job_queue.run_daily(
                    callback=self._cleanup_database,
                    time=datetime.time(hour=cleanup_hour, minute=cleanup_minute),
                )
                logger.info(
                    f"已启动变体样本定期清理（每天 {cleanup_hour:02d}:{cleanup_minute:02d} 执行）"
                )

        logger.info("Banhammer Bot 启动成功！")

        try:
            self.application.run_polling(allowed_updates=list(POLLED_UPDATE_TYPES))
        except Exception as e:
            logger.error(f"Bot 运行出错: {e}", exc_info=True)
            raise

    def stop(self):
        """停止 Bot 并清理资源"""

        def _handle_task_result(task):
            try:
                if not task.cancelled():
                    exc = task.exception()
                    if exc:
                        logger.error(f"异步停止任务出错: {exc}", exc_info=exc)
            except Exception as e:
                logger.error(f"处理任务结果时出错: {e}", exc_info=True)

        try:
            try:
                asyncio.get_running_loop()
                logger.warning(
                    "检测到运行中的事件循环，创建后台任务进行清理。"
                    "注意：stop()应该在事件循环外调用以确保完全清理。"
                )
                task = asyncio.create_task(self._async_stop())
                task.add_done_callback(_handle_task_result)
            except RuntimeError:
                asyncio.run(self._async_stop())
        except Exception as e:
            logger.error(f"停止 Bot 时出错: {e}", exc_info=True)

    async def _async_stop(self):
        if self.application:
            await self.application.stop()
            await self.application.shutdown()
            logger.info("Banhammer Bot 已停止")

    def _register_handlers(self, application: Application):
        application.add_handler(
            MessageHandler(
                filters.ChatType.GROUPS & guest_bot_reply_filter,
                self._handle_guest_bot_reply,
            ),
            group=-1,
        )

        application.add_handler(CommandHandler("start", self._handle_start))
        application.add_handler(CommandHandler("help", self._handle_help))
        application.add_handler(CommandHandler("admin", self.admin_handler.handle_admin_command))

        application.add_handler(
            MessageHandler(
                filters.TEXT & filters.ChatType.GROUPS & ~filters.COMMAND, self._handle_message
            )
        )
        application.add_handler(
            MessageHandler(filters.Sticker.ALL & filters.ChatType.GROUPS, self._handle_message)
        )
        application.add_handler(
            MessageHandler(filters.ANIMATION & filters.ChatType.GROUPS, self._handle_message)
        )
        application.add_handler(
            MessageHandler(filters.ViaBot() & filters.ChatType.GROUPS, self._handle_message)
        )
        application.add_handler(
            MessageHandler(
                filters.Caption() & filters.ChatType.GROUPS & ~filters.COMMAND,
                self._handle_message,
            )
        )
        application.add_handler(
            MessageHandler(
                filters.ATTACHMENT & filters.ChatType.GROUPS & ~filters.COMMAND,
                self._handle_message,
            )
        )

        application.add_handler(
            ChatMemberHandler(
                self.clef_handler.handle_chat_member,
                chat_member_types=ChatMemberHandler.CHAT_MEMBER,
            )
        )

        application.add_error_handler(self._error_handler)
        logger.info("处理器注册完成")

    async def _handle_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        message = update.message
        if not message:
            return

        threshold = Config.CLEF_AUTO_KICK_THRESHOLD

        if message.chat.type == "private":
            welcome_text = (
                "🤖 <b>Banhammer Bot</b>\n\n"
                "基于 Cloudflare clef-flash 的群组入群与首条消息广告检测。\n\n"
                "🔧 <b>群组命令:</b>\n"
                "/help - 查看帮助\n"
                "/admin - 呼叫管理员\n\n"
                "💡 在群组中使用 /help 查看详细说明"
            )
        else:
            welcome_text = (
                "🤖 <b>Banhammer Bot</b>\n\n"
                "🔧 <b>主要功能:</b>\n"
                f"• clef 入群 / 首条消息评分（默认阈值 {threshold:.2f}）\n"
                "• 命中后删除消息并本群封禁\n"
                "• 文本 @admin 与 /admin 呼叫管理员\n\n"
                "📋 <b>命令:</b>\n"
                "/help - 查看帮助\n"
                "/admin - 呼叫管理员"
            )

        await context.bot.send_message(
            chat_id=message.chat.id, text=welcome_text, parse_mode=ParseMode.HTML
        )

    async def _handle_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        message = update.message
        if not message:
            return

        threshold = Config.CLEF_AUTO_KICK_THRESHOLD
        variant_mode = Config.VARIANT_REVIEW_CONFIG.get("mode", "off")

        help_text = (
            "📋 <b>Banhammer Bot 帮助</b>\n\n"
            "🔧 <b>命令:</b>\n"
            "/admin - 列出群组管理员\n\n"
            "⚡ <b>clef 检测:</b>\n"
            "• 新成员入群资料评分\n"
            "• 成员首条消息（含说明、贴纸包标题等）评分\n"
            f"• 自动封禁阈值: {threshold:.2f}\n"
            f"• 慢变体复评模式: <code>{variant_mode}</code>（默认关闭）\n\n"
            "👮 <b>管理员呼叫:</b>\n"
            "• 在消息中包含 <code>@admin</code>（不区分大小写）\n"
            "• 或使用 <code>/admin</code>\n\n"
            "🛡️ <b>豁免:</b>\n"
            "• 群组管理员与群主消息不检测\n"
            "• 频道代发、匿名管理员等服务身份不评分、不封禁\n"
            "• clef 调用失败时放行（fail-open）"
        )

        await context.bot.send_message(
            chat_id=message.chat.id, text=help_text, parse_mode=ParseMode.HTML
        )

    async def _handle_guest_bot_reply(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """优先于命令与其它消息 handler，拦截含 `/` 的 guest 回复。"""
        message = update.message
        if message is None:
            return
        await self.guest_bot_handler.handle(message, context)
        raise ApplicationHandlerStop()

    async def _handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        message = update.message
        if not message:
            return

        bot_sender = message.from_user
        if bot_sender is not None and bot_sender.is_bot:
            if not is_service_user_id(bot_sender.id):
                logger.debug(
                    f"跳过非 guest 的 bot 消息: bot_id={bot_sender.id} chat_id={message.chat.id}"
                )
                return

        if getattr(Config, "LOG_LEVEL", "").upper() == "DEBUG":
            msg_info = {
                "chat_id": message.chat.id if message.chat else None,
                "user_id": (
                    sender_for_log.id
                    if (sender_for_log := ordinary_user(message)) is not None
                    else (
                        bot_sender.id if bot_sender is not None and not bot_sender.is_bot else None
                    )
                ),
                "has_text": bool(message.text),
                "has_sticker": bool(message.sticker),
                "has_animation": bool(message.animation),
                "has_via_bot": bool(message.via_bot),
            }
            logger.debug(f"处理消息: {msg_info}")

        sender = ordinary_user(message)
        if sender is not None:
            if await self._is_admin_or_creator(message):
                logger.info(f"管理员消息，跳过检测: {sender.username} (ID: {sender.id})")
                return
        else:
            logger.debug("消息没有普通用户身份，继续 clef 检测")

        if self.clef_handler and await self.clef_handler.check_contact_message(message, context):
            return

        if self.clef_handler and await self.clef_handler.check_first_message(message, context):
            return

        if message.text:
            await self.admin_handler.handle_admin_call(update, context)

    async def _error_handler(self, update: object, context: ContextTypes.DEFAULT_TYPE):
        logger.error(
            f"处理更新时发生错误 - Update: {update}, Error: {context.error}", exc_info=context.error
        )
        return None

    async def _is_admin_or_creator(self, message: Message) -> bool:
        try:
            chat_member = await message.chat.get_member(message.from_user.id)
            return chat_member.status in ["administrator", "creator"]
        except Exception as e:
            logger.error(f"检查用户权限失败: {e}", exc_info=True)
            return False

    async def _cleanup_database(self, context: ContextTypes.DEFAULT_TYPE):
        try:
            variant_result = self.db.cleanup_variant_tracking()
            logger.info(f"变体样本清理完成: {variant_result['samples']} 条")
        except Exception as e:
            logger.error(f"清理数据库时出错: {e}", exc_info=True)


def main():
    from config import validate_config

    is_valid, messages = validate_config()

    for msg in messages:
        if msg.startswith("❌"):
            logger.error(msg)
        elif msg.startswith("⚠️"):
            logger.warning(msg)

    if not is_valid:
        logger.error("配置验证失败，程序无法启动。请检查环境变量设置。")
        raise SystemExit(1)

    try:
        bot = BanhammerBot()
        bot.start()
    except Exception as e:
        logger.error(f"启动 Bot 失败: {e}", exc_info=True)
        raise


if __name__ == "__main__":
    main()
