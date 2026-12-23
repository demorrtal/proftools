import io
import logging
from logging.handlers import RotatingFileHandler
import re
import signal
import sys
import telebot
from telebot import types

from config import (
    ADMIN_ROLES,
    BOT_TOKEN,
    GENERAL_CHAT_ID,
    LEADERSHIP_ROLES,
    MEMO_NOTIFY_ROLES,
    build_effective_webapp_url,
)
import database as db
import keyboards
from scheduler import start_scheduler_thread

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        RotatingFileHandler("bot.log", maxBytes=10 * 1024 * 1024, backupCount=3, encoding="utf-8"),
    ],
)
logger = logging.getLogger(__name__)

if not BOT_TOKEN:
    logger.error("ОШИБКА: BOT_TOKEN не указан в файле .env!")
    sys.exit(1)

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")


def get_live_webapp_url() -> str:
    """Возвращает актуальный URL Mini App (с учётом динамического API URL из БД/окружения)."""
    dynamic_api = db.get_setting("api_public_url")
    if dynamic_api:
        return build_effective_webapp_url(api_public_url=dynamic_api)
    return build_effective_webapp_url()


def configure_bot_miniapp_menu(webapp_url: str | None = None):
    """Настраивает минимальные команды бота и кнопку MenuButtonWebApp (без эмодзи)."""
    url = (webapp_url or get_live_webapp_url()).strip()
    try:
        bot.delete_my_commands(scope=types.BotCommandScopeAllGroupChats())
        bot.set_my_commands(
            commands=[
                types.BotCommand("start", "Открыть приложение"),
                types.BotCommand("all", "Отметить всех в чате (Руководство)"),
            ],
            scope=types.BotCommandScopeAllPrivateChats(),
        )
        if url.startswith("https://"):
            menu_btn = types.MenuButtonWebApp(
                text="Приложение",
                web_app=types.WebAppInfo(url=url),
            )
            bot.set_chat_menu_button(menu_button=menu_btn)
            # Обновляем персональную кнопку меню у всех зарегистрированных пользователей,
            # чтобы Telegram сразу сбрасывал старый кэш без необходимости вводить /start
            for u in db.get_all_users():
                try:
                    bot.set_chat_menu_button(chat_id=u["user_id"], menu_button=menu_btn)
                except Exception:
                    pass
            logger.info(f"Кнопка MenuButtonWebApp настроена для всех пользователей: {url}")
        else:
            logger.warning(f"WEBAPP_URL не начинается с https:// ({url!r}) — MenuButtonWebApp не установлен.")
    except Exception as e:
        logger.warning(f"Не удалось настроить команды/кнопку Mini App: {e}")


def format_agenda_list(raw_text: str) -> str:
    """Оформление повестки собрания в виде аккуратного нумерованного списка."""
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    if len(lines) == 1 and (";" in lines[0] or ("," in lines[0] and len(lines[0].split(",")) > 1)):
        sep = ";" if ";" in lines[0] else ","
        parts = [p.strip() for p in lines[0].split(sep) if p.strip()]
        if len(parts) > 1:
            lines = parts

    formatted_items = []
    for idx, item in enumerate(lines, 1):
        cleaned = re.sub(r"^(\d+[\.\)]\s*|[-•*]\s*)", "", item).strip()
        if cleaned:
            formatted_items.append(f"{idx}. {cleaned}")

    if not formatted_items:
        return raw_text
    return "\n".join(formatted_items)


def notify_memo_recipients(author_user_id: int, author_role: str, filename: str, doc_bytes: bytes, caption: str):
    """Отправляет копию созданной служебной записки Председателю, 1-му заместителю и Секретарю (без дублей).
    Если служебку создал сам Председатель — никому уведомления не отправляются."""
    if author_role == "Председатель":
        return
    recipients = db.get_users_by_roles(MEMO_NOTIFY_ROLES)
    notified_ids = {author_user_id}
    for u in recipients:
        uid = u["user_id"]
        if uid in notified_ids:
            continue
        notified_ids.add(uid)
        try:
            buf = io.BytesIO(doc_bytes)
            bot.send_document(
                chat_id=uid,
                document=(filename, buf),
                caption=caption,
            )
        except Exception as err:
            logger.warning(f"Не удалось отправить копию служебки пользователю {uid} ({u.get('role')}): {err}")


def _send_miniapp_launcher(chat_id: int, user_id: int):
    """Убирает старую клавиатуру и отправляет чистую кнопку запуска Mini App (без эмодзи)."""
    url = get_live_webapp_url()

    try:
        tmp = bot.send_message(chat_id, "...", reply_markup=types.ReplyKeyboardRemove(), disable_notification=True)
        bot.delete_message(chat_id, tmp.message_id)
    except Exception:
        pass

    if url.startswith("https://"):
        try:
            bot.set_chat_menu_button(
                chat_id=chat_id,
                menu_button=types.MenuButtonWebApp(
                    text="Приложение",
                    web_app=types.WebAppInfo(url=url),
                ),
            )
        except Exception:
            pass

    user = db.get_user(user_id)
    if user:
        greeting = (
            f"<b>{user['first_name']} {user['last_name']}</b> ({user['role']})\n\n"
            f"Все задачи, документы, собрания, график уборки и состав команды находятся в мини-приложении.\n"
            f"Напоминания о дедлайнах и уведомления продолжат приходить сюда."
        )
    else:
        greeting = (
            "<b>Добро пожаловать в ПРОФ.ИСПО</b>\n\n"
            "Нажмите кнопку ниже, чтобы открыть мини-приложение и пройти регистрацию."
        )

    inline_kb = keyboards.get_miniapp_inline_keyboard(url) if url.startswith("https://") else None
    if not inline_kb:
        greeting += "\n\n<i>URL мини-приложения ещё не настроен на сервере.</i>"

    bot.send_message(chat_id, greeting, reply_markup=inline_kb)


# ==========================================
# 1. СТАРТ И MINI APP
# ==========================================

@bot.message_handler(commands=["start", "app", "menu"])
def handle_start(message: types.Message):
    if message.chat.type in ["group", "supergroup"]:
        bot_username = ""
        try:
            bot_username = f"@{bot.get_me().username}"
        except Exception:
            pass
        bot.send_message(
            message.chat.id,
            f"Бот в группе используется для оповещений, напоминаний и команды <code>/all</code>.\n\n"
            f"Чтобы открыть мини-приложение ПРОФ.ИСПО, перейдите в личные сообщения с ботом: {bot_username}",
            reply_markup=types.ReplyKeyboardRemove(),
        )
        return

    _send_miniapp_launcher(message.chat.id, message.from_user.id)


@bot.message_handler(commands=["clear_menu", "hide_menu"])
def handle_clear_menu(message: types.Message):
    """Скрытие кнопок меню в чате."""
    bot.send_message(
        message.chat.id,
        "<b>Кнопки меню скрыты.</b>",
        reply_markup=types.ReplyKeyboardRemove(),
    )


# ==========================================
# 2. КОМАНДА /all (ОТМЕТКА ВСЕХ В ЧАТЕ)
# ==========================================

@bot.message_handler(commands=["all", "tagall", "everyone", "все"])
def handle_mention_all(message: types.Message):
    """Отметка всех участников команды в чате (только Председатель и 1-й заместитель)."""
    user_id = message.from_user.id
    user = db.get_user(user_id)

    if not user or user["role"] not in LEADERSHIP_ROLES:
        bot.reply_to(
            message,
            "Команду отметки всех участников (<code>/all</code>) могут использовать только <b>Председатель</b> и <b>1-й заместитель</b>.",
        )
        return

    users = db.get_all_users()
    if not users:
        bot.reply_to(message, "В базе бота пока нет зарегистрированных участников команды.")
        return

    parts = (message.text or "").split(maxsplit=1)
    custom_text = parts[1].strip() if len(parts) > 1 else ""

    mentions = []
    for u in users:
        if u.get("username"):
            mention_link = f"@{u['username']}"
        else:
            mention_link = f'<a href="tg://user?id={u["user_id"]}">{u["first_name"]}</a>'
        mentions.append(f"🟢 <b>{u['role']}:</b> {mention_link}")

    sender_name = f"{user['first_name']} {user['last_name']} ({user['role']})"
    header_text = f"🟩 <b>ВНИМАНИЕ ВСЕЙ КОМАНДЕ</b>\n<i>От: {sender_name}</i>\n"
    body_text = f"\n<b>Сообщение:</b>\n{custom_text}\n" if custom_text else ""
    mentions_block = "\n<b>Отметка участников:</b>\n" + "\n".join(mentions)
    full_message = f"{header_text}{body_text}{mentions_block}"

    if message.chat.type in ["group", "supergroup"]:
        reply_to_id = message.reply_to_message.message_id if message.reply_to_message else None
        thread_id = getattr(message, "message_thread_id", None)
        try:
            bot.send_message(
                chat_id=message.chat.id,
                text=full_message,
                reply_to_message_id=reply_to_id,
                message_thread_id=thread_id,
            )
        except Exception as e:
            logger.error(f"Ошибка отправки /all в группе: {e}")
            bot.send_message(message.chat.id, full_message)
    else:
        chat_id_db = db.get_setting("general_chat_id")
        target_chat_id = chat_id_db or GENERAL_CHAT_ID
        if target_chat_id:
            topic_id_db = db.get_setting("general_topic_id")
            thread_id = None
            if topic_id_db and str(topic_id_db).strip().isdigit():
                thread_id = int(str(topic_id_db).strip())

            try:
                bot.send_message(
                    chat_id=int(target_chat_id),
                    text=full_message,
                    message_thread_id=thread_id,
                )
                bot.send_message(
                    message.chat.id,
                    "<b>Сообщение с отметкой всей команды отправлено в общую группу.</b>",
                )
            except Exception as e:
                bot.send_message(message.chat.id, f"Не удалось отправить в группу: {e}")
        else:
            bot.send_message(
                message.chat.id,
                "Команда <code>/all</code> предназначена для использования <b>внутри группы команды</b>.\n"
                "Чтобы привязать группу, отправьте команду <code>/set_group</code> в нужном чате.",
            )


# ==========================================
# 3. ПРИВЯЗКА ГРУППЫ И ТЕМ ФОРУМА
# ==========================================

@bot.message_handler(content_types=["new_chat_members"])
def handle_new_chat_member(message: types.Message):
    try:
        bot_id = bot.get_me().id
        for member in message.new_chat_members:
            if member.id == bot_id:
                adder = db.get_user(message.from_user.id)
                if not adder or adder["role"] not in ADMIN_ROLES:
                    bot.send_message(
                        message.chat.id,
                        "<b>Ошибка доступа.</b>\n\n"
                        "Добавлять бота в групповые чаты разрешено только <b>Председателю</b>.\n"
                        "Бот автоматически покидает этот чат.",
                    )
                    bot.leave_chat(message.chat.id)
                    return

                bot.send_message(
                    message.chat.id,
                    "Бот ПРОФ.ИСПО подключён для управления задачами и напоминаний.\n\n"
                    "Чтобы привязать этот чат для оповещений по задачам <b>«ВСЕ»</b>, "
                    "<b>Председатель</b> должен отправить сюда команду: <code>/set_group</code>",
                )
                break
    except Exception as e:
        logger.error(f"Ошибка при обработке добавления в чат: {e}")


@bot.message_handler(commands=["set_group"])
def handle_set_group(message: types.Message):
    if message.chat.type not in ["group", "supergroup"]:
        bot.send_message(
            message.chat.id,
            "Команду <code>/set_group</code> нужно отправлять <b>внутри общего чата вашей команды</b>.",
        )
        return

    user = db.get_user(message.from_user.id)
    if not user or user["role"] not in ADMIN_ROLES:
        bot.send_message(
            message.chat.id,
            "Привязать общий чат может только Председатель.",
            reply_markup=types.ReplyKeyboardRemove(),
        )
        return

    chat_id = str(message.chat.id)
    chat_title = message.chat.title or "Общий чат"
    db.set_setting("general_chat_id", chat_id)

    thread_id = getattr(message, "message_thread_id", None)
    if thread_id:
        db.set_setting("general_topic_id", str(thread_id))
        db.save_forum_topic(thread_id, "Основная тема", chat_id)
        topic_info = f"\nТема форума: ID <code>{thread_id}</code>"
    else:
        topic_info = "\nТема форума: Основной раздел (без темы)."

    bot.send_message(
        message.chat.id,
        f"<b>Группа успешно привязана.</b>\n\n"
        f"Чат: <b>{chat_title}</b> (ID: <code>{chat_id}</code>){topic_info}\n\n"
        f"<i>Чтобы назначить конкретную тему форума, отправьте <code>/set_topic [Название]</code> внутри нужной ветки.</i>",
        message_thread_id=thread_id,
        reply_markup=types.ReplyKeyboardRemove(),
    )


@bot.message_handler(commands=["set_topic"])
def handle_set_topic(message: types.Message):
    if message.chat.type not in ["group", "supergroup"]:
        bot.send_message(
            message.chat.id,
            "Команду <code>/set_topic</code> нужно отправлять <b>внутри группы команды (в нужной теме форума)</b>.",
        )
        return

    user = db.get_user(message.from_user.id)
    if not user or user["role"] not in ADMIN_ROLES:
        bot.send_message(
            message.chat.id,
            "Настраивать тему задач может только Председатель.",
            reply_markup=types.ReplyKeyboardRemove(),
        )
        return

    chat_id = str(message.chat.id)
    chat_title = message.chat.title or "Общий чат"
    db.set_setting("general_chat_id", chat_id)

    thread_id = getattr(message, "message_thread_id", None)
    parts = (message.text or "").split(maxsplit=1)
    custom_title = parts[1].strip() if len(parts) > 1 else ""

    if thread_id:
        topic_title = custom_title if custom_title else f"Тема #{thread_id}"
        db.save_forum_topic(thread_id, topic_title, chat_id)
        db.set_setting("general_topic_id", str(thread_id))
        bot.send_message(
            message.chat.id,
            f"<b>Тема для задач «ВСЕ» установлена:</b> {topic_title} (ID: <code>{thread_id}</code>)",
            message_thread_id=thread_id,
            reply_markup=types.ReplyKeyboardRemove(),
        )
    else:
        db.set_setting("general_topic_id", "")
        bot.send_message(
            message.chat.id,
            f"Задачи для <b>«ВСЕ»</b> будут отправляться в основной раздел группы <b>{chat_title}</b>.",
            reply_markup=types.ReplyKeyboardRemove(),
        )


@bot.message_handler(commands=["reset_topic"])
def handle_reset_topic(message: types.Message):
    user = db.get_user(message.from_user.id)
    if not user or user["role"] not in ADMIN_ROLES:
        bot.send_message(message.chat.id, "Сбросить тему может только Председатель.")
        return
    db.set_setting("general_topic_id", "")
    bot.send_message(
        message.chat.id,
        "<b>Привязка к теме форума сброшена.</b> Задачи «ВСЕ» будут приходить в общий чат группы.",
        reply_markup=types.ReplyKeyboardRemove(),
    )


# ==========================================
# 4. ПРОЧИЕ СООБЩЕНИЯ В ЛС -> КНОПКА MINI APP
# ==========================================

@bot.message_handler(func=lambda m: m.chat.type == "private", content_types=["text"])
def handle_private_fallback(message: types.Message):
    """Любое сообщение в ЛС переводит в Mini App и очищает старое меню."""
    _send_miniapp_launcher(message.chat.id, message.from_user.id)


if __name__ == "__main__":
    def handle_shutdown_signal(signum, frame):
        try:
            bot.stop_polling()
        except Exception:
            pass
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_shutdown_signal)
    signal.signal(signal.SIGTERM, handle_shutdown_signal)

    db.init_db()
    configure_bot_miniapp_menu()
    start_scheduler_thread(bot)
    logger.info("Бот запущен в режиме Mini App (без встроенного API). Для API запускайте run.py.")
    bot.infinity_polling(timeout=20, long_polling_timeout=20)
