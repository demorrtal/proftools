import logging
from logging.handlers import RotatingFileHandler
import os
import signal
import sys
import re
from datetime import datetime, timedelta
import telebot
from telebot import types

from config import BOT_TOKEN, ROLES, ADMIN_ROLES, CLEANING_ROLES, GENERAL_CHAT_ID, LEADERSHIP_ROLES, MEMO_NOTIFY_ROLES, PROTOCOL_ROLES
import database as db
import keyboards
import memos
import protocols
from scheduler import start_scheduler_thread, send_notification

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        RotatingFileHandler("bot.log", maxBytes=10 * 1024 * 1024, backupCount=3, encoding="utf-8")
    ]
)
logger = logging.getLogger(__name__)

if not BOT_TOKEN:
    logger.error("ОШИБКА: BOT_TOKEN не указан в файле .env!")
    sys.exit(1)

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")

def handle_shutdown_signal(signum, frame):
    """Корректная остановка бота при получении сигналов от systemd / Docker"""
    sig_name = signal.Signals(signum).name if hasattr(signal, "Signals") else str(signum)
    logger.info(f"Получен сигнал {sig_name}. Завершение работы бота...")
    try:
        bot.stop_polling()
    except Exception as e:
        logger.warning(f"Ошибка при вызове stop_polling: {e}")
    sys.exit(0)

signal.signal(signal.SIGINT, handle_shutdown_signal)
signal.signal(signal.SIGTERM, handle_shutdown_signal)

# Словарь состояний пользователей для пошагового ввода: {user_id: {"step": ..., "data": ...}}
user_states = {}

def parse_deadline(text: str) -> datetime | None:
    """Парсинг различных форматов даты и времени"""
    text = text.strip()
    now = datetime.now()
    formats = [
        ("%d.%m.%Y %H:%M", False),
        ("%d.%m.%Y %H.%M", False),
        ("%d.%m.%Y", True),
        ("%d.%m %H:%M", False),
        ("%d.%m", True),
        ("%Y-%m-%d %H:%M", False),
        ("%Y-%m-%d", True)
    ]
    for fmt, is_date_only in formats:
        try:
            dt = datetime.strptime(text, fmt)
            if "%Y" not in fmt:
                dt = dt.replace(year=now.year)
                if dt < now:
                    dt = dt.replace(year=now.year + 1)
            if is_date_only:
                dt = dt.replace(hour=23, minute=59, second=0)
            return dt
        except ValueError:
            continue
    return None

def format_agenda_list(raw_text: str) -> str:
    """Оформление повестки собрания в виде аккуратного нумерованного списка"""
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
    import io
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

def _finish_and_send_protocol(chat_id: int, user_id: int, state_data: dict, transcript: str | None = None):
    """Генерирует .docx протокола, загружает на Google Диск и отправляет пользователю."""
    import io
    user = db.get_user(user_id)
    user_role = user["role"] if user else ""
    is_admin = user_role in ADMIN_ROLES

    agenda = state_data.get("agenda", "")
    meeting_time = state_data.get("meeting_time", datetime.now().strftime("%d.%m.%Y"))
    meeting_place = state_data.get("meeting_place", "Кабинет ПРОФ.ИСПО")
    team_members = db.get_all_users()

    wait_msg = bot.send_message(
        chat_id,
        "⏳ <b>Формирую протокол собрания...</b>\n"
        "Заполняю бланк ПРОФ.ИСПО и сохраняю документ на Google Диск."
    )

    try:
        result = protocols.create_and_sync_protocol(
            agenda=agenda,
            meeting_time=meeting_time,
            meeting_place=meeting_place,
            team_members=team_members,
            transcript=transcript,
        )

        try:
            bot.delete_message(chat_id, wait_msg.message_id)
        except Exception:
            pass

        mode_label = "По расшифровке" if transcript else "Сгенерирован по повестке"
        ai_note = "" if result["ai_used"] else f"\n⚠️ <i>ИИ не использован ({result['ai_error']}) — создан базовый шаблон.</i>"
        if result["file_url"]:
            drive_info = f"🔗 <b>Google Диск:</b> {result['file_url']}"
        else:
            drive_info = f"⚠️ <i>Не удалось загрузить на Google Диск ({result.get('drive_error') or 'не настроен скрипт'}).</i>"

        caption = (
            f"✅ <b>Протокол собрания готов!</b>\n\n"
            f"⚙️ <b>Режим:</b> {mode_label}\n"
            f"{drive_info}{ai_note}"
        )

        doc_buf = io.BytesIO(result["doc_bytes"])
        bot.send_document(
            chat_id=chat_id,
            document=(result["filename"], doc_buf),
            caption=caption,
            reply_markup=keyboards.get_main_menu(is_admin, user_role),
        )
    except Exception as e:
        logger.error(f"Ошибка создания протокола: {e}", exc_info=True)
        bot.send_message(
            chat_id,
            f"⚠️ Не удалось сформировать протокол: {e}",
            reply_markup=keyboards.get_main_menu(is_admin, user_role),
        )

# ==========================================
# 1. СТАРТ И РЕГИСТРАЦИЯ
# ==========================================

@bot.message_handler(commands=["clear_menu", "hide_menu"])
def handle_clear_menu(message: types.Message):
    """Скрытие кнопок меню в группе для всех участников"""
    bot.send_message(
        message.chat.id,
        "🧹 <b>Меню и кнопки бота скрыты для всех участников этого чата.</b>\n"
        "Для работы с задачами перейдите в личные сообщения с ботом.",
        reply_markup=types.ReplyKeyboardRemove()
    )

@bot.message_handler(commands=["start"])
def handle_start(message: types.Message):
    if message.chat.type in ["group", "supergroup"]:
        bot_username = ""
        try:
            bot_username = f"@{bot.get_me().username}"
        except Exception:
            pass
        bot.send_message(
            message.chat.id,
            f"👋 Бот в группе используется только для оповещений по общим задачам.\n\n"
            f"Чтобы открыть личное меню и управлять задачами, "
            f"перейдите в личные сообщения с ботом: {bot_username}",
            reply_markup=types.ReplyKeyboardRemove()
        )
        return

    # Принудительно сбрасываем кнопку Menu слева от ввода на стандартные команды
    try:
        bot.set_chat_menu_button(chat_id=message.chat.id, menu_button=types.MenuButtonCommands())
    except Exception:
        pass

    user_id = message.from_user.id
    user = db.get_user(user_id)

    if user:
        is_admin = user["role"] in ADMIN_ROLES
        admin_note = "\n👑 У вас права Председателя по созданию и контролю задач." if is_admin else ""
        grp_note = f"\n🎓 Группа: <b>{user.get('group_number') or 'не указана'}</b>"
        bot.send_message(
            message.chat.id,
            f"👋 С возвращением, <b>{user['first_name']} {user['last_name']}</b>!\n"
            f"💼 Ваша должность: <b>{user['role']}</b>{grp_note}\n"
            f"🔗 Telegram: @{user['username'] or 'не указан'}{admin_note}\n\n"
            f"Используйте кнопки меню внизу для работы.",
            reply_markup=keyboards.get_main_menu(is_admin, user["role"])
        )
        return

    # Начинаем регистрацию
    user_states[user_id] = {"step": "waiting_first_name", "data": {}}
    bot.send_message(
        message.chat.id,
        "👋 <b>Добро пожаловать в систему управления задачами!</b>\n\n"
        "Для начала работы необходимо зарегистрироваться в базе команды.\n"
        "Пожалуйста, введите ваше <b>имя</b>:",
        reply_markup=keyboards.get_cancel_keyboard()
    )

@bot.message_handler(commands=["reregister"])
def handle_reregister(message: types.Message):
    user_id = message.from_user.id
    user_states[user_id] = {"step": "waiting_first_name", "data": {}}
    bot.send_message(
        message.chat.id,
        "🔄 <b>Перерегистрация профиля</b>\n\nВведите ваше <b>имя</b>:",
        reply_markup=keyboards.get_cancel_keyboard()
    )

# ==========================================
# 2. ОСНОВНЫЕ КОМАНДЫ И МЕНЮ
# ==========================================

@bot.message_handler(func=lambda msg: msg.text == "📌 Мои задачи" or msg.text == "/my_tasks")
def handle_my_tasks(message: types.Message):
    user = db.get_user(message.from_user.id)
    if not user:
        bot.send_message(message.chat.id, "Вы еще не зарегистрированы. Отправьте /start для регистрации.")
        return

    tasks = db.get_user_tasks(user["role"])
    if not tasks:
        bot.send_message(
            message.chat.id,
            f"🎉 <b>У вас нет активных задач!</b>\nВсе задачи по вашей должности (<b>{user['role']}</b>) выполнены."
        )
        return

    bot.send_message(
        message.chat.id,
        f"📌 <b>Ваши активные задачи ({len(tasks)}):</b>"
    )
    now = datetime.now()
    for t in tasks:
        try:
            dt = datetime.fromisoformat(t["deadline"])
            deadline_str = dt.strftime("%d.%m.%Y в %H:%M")
            is_overdue = dt < now
        except Exception:
            deadline_str = t["deadline"]
            is_overdue = False

        status_icon = "🔴 ПРОСРОЧЕНА" if is_overdue else "🟡 В работе"
        target_display = "ВСЕ" if (t["target_roles"] == "ALL" or "ALL" in t["target_roles"]) else ", ".join(t["target_roles"])

        msg_text = (
            f"📌 <b>Задача #{t['id']}</b> [{status_icon}]\n\n"
            f"📝 <b>Суть:</b> {t['title']}\n"
            f"👥 <b>Назначено:</b> {target_display}\n"
            f"⏰ <b>Дедлайн:</b> {deadline_str}\n"
            f"👤 <b>Поставил:</b> {t['creator_name']}"
        )
        bot.send_message(message.chat.id, msg_text)

@bot.message_handler(func=lambda msg: msg.text == "✅ Выполненные задачи" or msg.text == "/completed_tasks")
def handle_completed_tasks(message: types.Message):
    user = db.get_user(message.from_user.id)
    if not user or user["role"] not in ADMIN_ROLES:
        bot.send_message(message.chat.id, "⛔ Просматривать архив выполненных задач может только Председатель.")
        return

    tasks = db.get_completed_tasks(limit=30)
    if not tasks:
        bot.send_message(message.chat.id, "Пока нет выполненных задач.")
        return

    bot.send_message(message.chat.id, f"✅ <b>Архив выполненных задач (последние {len(tasks)}):</b>")
    for t in tasks:
        try:
            dt = datetime.fromisoformat(t["deadline"])
            deadline_str = dt.strftime("%d.%m.%Y в %H:%M")
        except Exception:
            deadline_str = t["deadline"]

        target_display = "ВСЕ" if (t["target_roles"] == "ALL" or "ALL" in t["target_roles"]) else ", ".join(t["target_roles"])

        msg_text = (
            f"✅ <b>Задача (ВЫПОЛНЕНА)</b>\n\n"
            f"📝 <b>Суть:</b> {t['title']}\n"
            f"👥 <b>Было назначено:</b> {target_display}\n"
            f"⏰ <b>Дедлайн был:</b> {deadline_str}\n"
            f"👤 <b>Создал:</b> {t['creator_name']}"
        )
        bot.send_message(message.chat.id, msg_text)

@bot.message_handler(func=lambda msg: msg.text == "🗑️ Снять с должности" or msg.text == "/remove_user")
def handle_remove_user_menu(message: types.Message):
    user = db.get_user(message.from_user.id)
    if not user or user["role"] not in ADMIN_ROLES:
        bot.send_message(message.chat.id, "⛔ Снимать сотрудников с должности может только Председатель.")
        return

    users = db.get_all_users()
    other_users = [u for u in users if u["user_id"] != message.from_user.id]

    if not other_users:
        bot.send_message(message.chat.id, "В базе пока нет других зарегистрированных сотрудников.")
        return

    bot.send_message(
        message.chat.id,
        "🗑️ <b>Снятие сотрудника с должности</b>\n\n"
        "Выберите человека из списка ниже, которого нужно снять с должности:\n"
        "<i>(Его профиль будет удален, а доступ сброшен)</i>",
        reply_markup=keyboards.get_remove_user_keyboard(users, message.from_user.id)
    )

@bot.message_handler(func=lambda msg: msg.text == "➕ Добавить в группу" or msg.text == "/add_to_group")
def handle_add_to_group(message: types.Message):
    user = db.get_user(message.from_user.id)
    if not user or user["role"] not in ADMIN_ROLES:
        bot.send_message(message.chat.id, "⛔ Добавлять бота в группу разрешено только Председателю.")
        return

    try:
        me = bot.get_me()
        bot_username = me.username
    except Exception:
        bot_username = ""

    bot.send_message(
        message.chat.id,
        "👥 <b>Добавление бота в общий рабочий чат команды</b>\n\n"
        "1. Нажмите кнопку ниже и выберите группу команды.\n"
        "2. Назначьте бота <b>администратором</b> группы (чтобы он мог свободно отправлять сообщения).\n"
        "3. Отправьте в эту группу команду:\n"
        "👉 <code>/set_group</code>\n\n"
        "После этого все задачи и напоминания с назначением <b>'ВСЕ'</b> будут автоматически приходить в эту группу!",
        reply_markup=keyboards.get_add_to_group_keyboard(bot_username)
    )

@bot.message_handler(func=lambda msg: msg.text == "🧹 График уборки" or msg.text == "/cleaning")
def handle_cleaning_schedule(message: types.Message):
    user = db.get_user(message.from_user.id)
    can_manage = bool(user and user["role"] in CLEANING_ROLES)
    dates = db.get_cleaning_schedule()

    if not dates:
        text = "🧹 <b>График уборки кабинета:</b>\n\nНа данный момент даты уборки не запланированы."
    else:
        text = "🧹 <b>График уборки кабинета:</b>\n\n"
        for idx, d in enumerate(dates, 1):
            comment = f" — {d['comment']}" if d.get("comment") else ""
            text += f"{idx}. 📅 <b>{d['cleaning_date']}</b>{comment}\n"

    bot.send_message(
        message.chat.id,
        text,
        reply_markup=keyboards.get_cleaning_menu_keyboard(can_manage, bool(dates))
    )

@bot.message_handler(func=lambda msg: msg.text == "📊 План работы профбюро" or msg.text == "/workplan")
def handle_workplan(message: types.Message):
    bot.send_message(
        message.chat.id,
        "📊 <b>План работы профбюро</b>\n\n"
        "Нажмите на кнопку ниже, чтобы перейти к Google Таблице с актуальным планом работы:",
        reply_markup=keyboards.get_workplan_keyboard()
    )

@bot.message_handler(func=lambda msg: msg.text == "📝 Служебная записка" or msg.text == "/memo")
def handle_memo_menu(message: types.Message):
    if message.chat.type in ["group", "supergroup"]:
        bot.send_message(
            message.chat.id,
            "⚠️ Создавать служебные записки необходимо в личных сообщениях с ботом.",
            reply_markup=types.ReplyKeyboardRemove()
        )
        return

    user = db.get_user(message.from_user.id)
    if not user:
        bot.send_message(message.chat.id, "Вы еще не зарегистрированы. Отправьте /start для регистрации.")
        return

    bot.send_message(
        message.chat.id,
        "📝 <b>Создание служебной записки</b>\n\n"
        "Выберите нужный шаблон ниже:\n"
        "• <b>Пустой шаблон</b> — вы сами вводите текст, а бот оформит готовый документ Word (<code>.docx</code>)\n"
        "• <b>Бронь кабинета</b> — пошаговое заполнение служебки на предоставление доступа к аудитории",
        reply_markup=keyboards.get_memo_templates_keyboard()
    )

@bot.message_handler(func=lambda msg: msg.text == "📑 Протокол собрания" or msg.text == "/protocol")
def handle_protocol_menu(message: types.Message):
    if message.chat.type in ["group", "supergroup"]:
        bot.send_message(
            message.chat.id,
            "⚠️ Создавать протоколы собраний необходимо в личных сообщениях с ботом.",
            reply_markup=types.ReplyKeyboardRemove()
        )
        return

    user = db.get_user(message.from_user.id)
    if not user or user["role"] not in PROTOCOL_ROLES:
        bot.send_message(
            message.chat.id,
            "⛔ Создавать протоколы собраний могут только <b>Председатель</b> и <b>Секретарь</b>."
        )
        return

    latest = db.get_latest_meeting()
    if latest:
        preview = (
            f"\n\n📌 <b>Последнее собрание в базе:</b>\n"
            f"— Время: {latest['meeting_time']}\n"
            f"— Место: {latest['meeting_place']}\n"
            f"— Повестка:\n{latest['agenda']}"
        )
    else:
        preview = "\n\n<i>Пока нет сохранённых собраний из команды /meeting — введите повестку вручную.</i>"

    bot.send_message(
        message.chat.id,
        f"📑 <b>Создание протокола собрания профбюро</b>\n\n"
        f"<b>Шаг 1 из 2: Повестка собрания</b>{preview}",
        reply_markup=keyboards.get_protocol_agenda_keyboard(has_last_meeting=bool(latest))
    )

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
                        "⛔ <b>Ошибка доступа!</b>\n\n"
                        "Добавлять бота в групповые чаты разрешено только <b>Председателю</b>.\n"
                        "Бот автоматически покидает этот чат."
                    )
                    bot.leave_chat(message.chat.id)
                    return

                bot.send_message(
                    message.chat.id,
                    "👋 <b>Всем привет!</b> Я бот для управления задачами и контроля дедлайнов команды.\n\n"
                    "Чтобы привязать этот чат как рабочий для оповещений по задачам <b>'ВСЕ'</b>, "
                    "<b>Председатель</b> должен отправить в этот чат команду:\n"
                    "👉 <code>/set_group</code>"
                )
                break
    except Exception as e:
        logger.error(f"Ошибка при обработке добавления в чат: {e}")

@bot.message_handler(func=lambda msg: msg.text == "👤 Мой профиль" or msg.text == "/profile")
def handle_profile(message: types.Message):
    user = db.get_user(message.from_user.id)
    if not user:
        bot.send_message(message.chat.id, "Вы еще не зарегистрированы. Отправьте /start для регистрации.")
        return

    is_admin = user["role"] in ADMIN_ROLES
    role_note = " (Права Председателя)" if is_admin else ""
    grp = user.get("group_number") or "не указана"
    bot.send_message(
        message.chat.id,
        f"👤 <b>Ваш рабочий профиль</b>\n\n"
        f"🔹 <b>ФИО:</b> {user['first_name']} {user['last_name']}\n"
        f"🎓 <b>Группа:</b> {grp}\n"
        f"💼 <b>Должность:</b> {user['role']}{role_note}\n"
        f"🔗 <b>Telegram:</b> @{user['username'] or 'не указан'}\n"
        f"🆔 <b>ID пользователя:</b> <code>{user['user_id']}</code>\n\n"
        f"<i>Для изменения данных введите /reregister</i>",
        reply_markup=keyboards.get_main_menu(is_admin, user["role"])
    )

@bot.message_handler(func=lambda msg: msg.text == "👥 Список команды" or msg.text == "/team")
def handle_team(message: types.Message):
    users = db.get_all_users()
    if not users:
        bot.send_message(message.chat.id, "В базе пока нет зарегистрированных участников.")
        return

    lines = ["👥 <b>Зарегистрированная команда:</b>\n"]
    for idx, u in enumerate(users, 1):
        uname = f"(@{u['username']})" if u.get("username") else ""
        grp = f" [Гр. {u['group_number']}]" if u.get("group_number") else ""
        lines.append(f"{idx}. <b>{u['role']}</b>: {u['first_name']} {u['last_name']}{grp} {uname}")

    bot.send_message(message.chat.id, "\n".join(lines))

@bot.message_handler(commands=["set_group"])
def handle_set_group(message: types.Message):
    if message.chat.type not in ["group", "supergroup"]:
        bot.send_message(
            message.chat.id,
            "⚠️ Команду <code>/set_group</code> нужно отправлять <b>внутри общего чата вашей команды</b>, "
            "куда добавлен бот."
        )
        return

    user = db.get_user(message.from_user.id)
    if not user or user["role"] not in ADMIN_ROLES:
        bot.send_message(message.chat.id, "⛔ Привязать общий чат может только Председатель.", reply_markup=types.ReplyKeyboardRemove())
        return

    chat_id = str(message.chat.id)
    chat_title = message.chat.title or "Общий чат"
    db.set_setting("general_chat_id", chat_id)

    thread_id = getattr(message, "message_thread_id", None)
    if thread_id:
        db.set_setting("general_topic_id", str(thread_id))
        db.save_forum_topic(thread_id, "Основная тема", chat_id)
        topic_info = f"\n📌 <b>Тема форума:</b> ID <code>{thread_id}</code> (задачи будут отправляться прямо сюда!)"
    else:
        topic_info = "\n📌 <b>Тема форума:</b> Основной раздел (без темы)."

    bot.send_message(
        message.chat.id,
        f"✅ <b>Группа успешно привязана!</b>\n\n"
        f"👥 Чат: <b>{chat_title}</b> (ID: <code>{chat_id}</code>){topic_info}\n\n"
        f"Теперь все задачи и дедлайны с назначением <b>'ВСЕ'</b> будут автоматически приходить сюда.\n"
        f"<i>💡 Чтобы назначить конкретную тему форума, отправьте <code>/set_topic [Название]</code> внутри нужной ветки.</i>",
        message_thread_id=thread_id,
        reply_markup=types.ReplyKeyboardRemove()
    )

@bot.message_handler(commands=["set_topic"])
def handle_set_topic(message: types.Message):
    """Привязка конкретной темы форума для задач 'ВСЕ'"""
    if message.chat.type not in ["group", "supergroup"]:
        bot.send_message(
            message.chat.id,
            "⚠️ Команду <code>/set_topic</code> нужно отправлять <b>внутри группы команды (в нужной теме форума)</b>."
        )
        return

    user = db.get_user(message.from_user.id)
    if not user or user["role"] not in ADMIN_ROLES:
        bot.send_message(message.chat.id, "⛔ Настраивать тему задач может только Председатель.", reply_markup=types.ReplyKeyboardRemove())
        return

    chat_id = str(message.chat.id)
    chat_title = message.chat.title or "Общий чат"
    db.set_setting("general_chat_id", chat_id)

    thread_id = getattr(message, "message_thread_id", None)

    # Извлекаем кастомное название темы (если введено /set_topic Задачи)
    parts = message.text.split(maxsplit=1)
    custom_title = parts[1].strip() if len(parts) > 1 else ""

    if thread_id:
        topic_title = custom_title if custom_title else f"Тема #{thread_id}"
        db.save_forum_topic(thread_id, topic_title, chat_id)
        db.set_setting("general_topic_id", str(thread_id))

        bot.send_message(
            message.chat.id,
            f"✅ <b>Тема для задач 'ВСЕ' успешно установлена!</b>\n\n"
            f"📌 Название темы: <b>{topic_title}</b>\n"
            f"🔢 ID темы: <code>{thread_id}</code>\n"
            f"👥 Группа: <b>{chat_title}</b>\n\n"
            f"Теперь все задачи для всей команды (<b>'ВСЕ'</b>) и напоминания по ним будут публиковаться прямо в эту ветку форума.\n\n"
            f"<i>Для сброса привязки отправьте команду /reset_topic</i>",
            message_thread_id=thread_id,
            reply_markup=types.ReplyKeyboardRemove()
        )
    else:
        db.set_setting("general_topic_id", "")
        bot.send_message(
            message.chat.id,
            f"ℹ️ Команда вызвана в основном разделе группы <b>{chat_title}</b> (без темы).\n\n"
            f"Задачи для <b>'ВСЕ'</b> будут отправляться в общий раздел группы.\n"
            f"Если в группе включены темы, зайдите в нужный топик (ветку) и отправьте команду <code>/set_topic [Название]</code> там.",
            reply_markup=types.ReplyKeyboardRemove()
        )

@bot.message_handler(commands=["reset_topic"])
def handle_reset_topic(message: types.Message):
    """Сброс темы форума для задач 'ВСЕ'"""
    user = db.get_user(message.from_user.id)
    if not user or user["role"] not in ADMIN_ROLES:
        bot.send_message(message.chat.id, "⛔ Сбросить тему может только Председатель.")
        return

    db.set_setting("general_topic_id", "")
    bot.send_message(
        message.chat.id,
        "🔄 <b>Привязка к теме форума сброшена.</b>\n"
        "Задачи для всей команды ('ВСЕ') теперь будут приходить в общий чат группы (без выбора конкретной темы).",
        reply_markup=types.ReplyKeyboardRemove()
    )

@bot.message_handler(func=lambda msg: msg.text == "📌 Тема в группе (ВСЕ)" or msg.text == "/topics")
def handle_topics_menu(message: types.Message):
    """Меню выбора активной темы для Председателя"""
    user = db.get_user(message.from_user.id)
    if not user or user["role"] not in ADMIN_ROLES:
        bot.send_message(message.chat.id, "⛔ Управление темами группы доступно только Председателю.")
        return

    chat_id = db.get_setting("general_chat_id")
    current_topic_id = db.get_setting("general_topic_id")
    topics = db.get_forum_topics()

    active_title = "Основной чат (без темы)"
    if current_topic_id and str(current_topic_id).strip() != "":
        current_obj = db.get_forum_topic(int(current_topic_id)) if str(current_topic_id).isdigit() else None
        active_title = f"{current_obj['title']} (ID: {current_topic_id})" if current_obj else f"ID {current_topic_id}"

    chat_info = f"<code>{chat_id}</code>" if chat_id else "<i>не привязана (используйте /set_group в группе)</i>"

    bot.send_message(
        message.chat.id,
        f"📌 <b>Выбор темы в группе для задач 'ВСЕ'</b>\n\n"
        f"👥 <b>Привязанная группа:</b> {chat_info}\n"
        f"🎯 <b>Текущая активная тема:</b> <b>{active_title}</b>\n\n"
        f"Выберите тему из списка ниже нажатием кнопки (отмечена галочкой ✅), либо добавьте новую прямо из группы:",
        reply_markup=keyboards.get_topics_keyboard(topics, current_topic_id)
    )

@bot.message_handler(func=lambda msg: msg.text == "❓ Помощь" or msg.text == "/help")
def handle_help(message: types.Message):
    user = db.get_user(message.from_user.id)
    user_role = user["role"] if user else ""
    is_admin = user_role in ADMIN_ROLES
    can_lead = user_role in LEADERSHIP_ROLES

    leadership_help = ""
    if can_lead:
        leadership_help = (
            "\n<b>Команды руководства (Председатель и 1-й зам):</b>\n"
            "📢 <code>/meeting</code> — назначить собрание (время, место, повестка списком)\n"
            "👥 <code>/all [сообщение]</code> — отметить всех участников команды в чате\n"
        )

    admin_help = ""
    if is_admin:
        admin_help = (
            "\n<b>Команды Председателя:</b>\n"
            "➕ <code>/new_task</code> — создать задачу с выбором должностей и дедлайна\n"
            "📋 <code>/tasks</code> — список активных задач (кнопки 'Выполнено' и 'Продлить')\n"
            "✅ <code>/completed_tasks</code> — архив выполненных задач\n"
            "🧹 <code>/cleaning</code> — график уборки кабинета (добавление/удаление дат)\n"
            "🗑️ <code>/remove_user</code> — снять человека с должности\n"
            "👥 <code>/set_group</code> — привязать группу (отправьте в чате группы)\n"
            "📌 <code>/set_topic [Название]</code> — привязать тему форума (отправьте в топике)\n"
            "🔄 <code>/reset_topic</code> — сбросить тему (слать в общий чат)\n"
            "⚙️ <code>/topics</code> — выбор активной темы форума для задач ВСЕ\n"
        )
    bot.send_message(
        message.chat.id,
        "🤖 <b>Справка по боту управления задачами</b>\n\n"
        "<b>Как работает бот:</b>\n"
        "1. Каждый участник при первом входе выбирает свою должность из 11 доступных.\n"
        "2. Председатель ставит задачи конкретным должностям или ВСЕМ.\n"
        "3. Бот автоматически напоминает о дедлайнах за 5, 3 и 1 день, а при просрочке срочно оповещает исполнителя и Председателя.\n"
        f"{leadership_help}"
        f"{admin_help}\n"
        "<b>Общие команды:</b>\n"
        "📌 <code>/my_tasks</code> — просмотр ваших личных задач\n"
        "📝 <code>/memo</code> — создать служебную записку по шаблону (.docx)\n"
        "🧹 <code>/cleaning</code> — график уборки кабинета\n"
        "📊 <code>/workplan</code> — ссылка на план работы профбюро (Google Таблица)\n"
        "👤 <code>/profile</code> — ваш профиль и должность\n"
        "👥 <code>/team</code> — список всей команды\n"
        "➕ <code>/add_to_group</code> — ссылка для добавления бота в группу\n"
        "🔄 <code>/reregister</code> — сменить имя/должность\n"
        "❓ <code>/help</code> — эта справка",
        reply_markup=keyboards.get_main_menu(is_admin, user_role)
    )

# ==========================================
# 2.1 НАЗНАЧЕНИЕ СОБРАНИЯ И ОТМЕТКА ВСЕХ (/all)
# ==========================================

@bot.message_handler(func=lambda msg: msg.text in ["📢 Собрание", "Собрание", "/meeting", "/sobranie"])
def handle_meeting_start(message: types.Message):
    if message.chat.type in ["group", "supergroup"]:
        bot.send_message(
            message.chat.id,
            "⚠️ Назначать собрание необходимо в личных сообщениях с ботом, чтобы пошагово заполнить все данные.",
            reply_markup=types.ReplyKeyboardRemove()
        )
        return

    user_id = message.from_user.id
    user = db.get_user(user_id)

    if not user or user["role"] not in LEADERSHIP_ROLES:
        bot.send_message(
            message.chat.id,
            "⛔ Назначать собрания могут только <b>Председатель</b> и <b>1-й заместитель</b>."
        )
        return

    user_states[user_id] = {
        "step": "waiting_meeting_time",
        "data": {}
    }
    bot.send_message(
        message.chat.id,
        "<b>Назначение общего собрания команды</b>\n\n"
        "— <b>Шаг 1 из 3: Время и дата собрания</b>\n\n"
        "Укажите, когда состоится собрание.\n"
        "<i>Например:\n"
        "• Завтра в 18:00\n"
        "• 05.11 (среда) в 17:30\n"
        "• Сегодня в 16:00</i>",
        reply_markup=keyboards.get_cancel_keyboard()
    )

@bot.message_handler(commands=["all", "tagall", "everyone", "все"])
def handle_mention_all(message: types.Message):
    """Отметка всех участников команды в чате (только Председатель и 1-й заместитель)"""
    user_id = message.from_user.id
    user = db.get_user(user_id)

    if not user or user["role"] not in LEADERSHIP_ROLES:
        bot.reply_to(
            message,
            "⛔ Команду отметки всех участников (<code>/all</code>) могут использовать только <b>Председатель</b> и <b>1-й заместитель</b>."
        )
        return

    users = db.get_all_users()
    if not users:
        bot.reply_to(message, "⚠️ В базе бота пока нет зарегистрированных участников команды.")
        return

    parts = message.text.split(maxsplit=1)
    custom_text = parts[1].strip() if len(parts) > 1 else ""

    mentions = []
    for u in users:
        if u.get("username"):
            mention_link = f"@{u['username']}"
        else:
            mention_link = f"<a href=\"tg://user?id={u['user_id']}\">{u['first_name']}</a>"
        mentions.append(f"• <b>{u['role']}:</b> {mention_link}")

    sender_name = f"{user['first_name']} {user['last_name']} ({user['role']})"
    header_text = f"📢 <b>ВНИМАНИЕ ВСЕЙ КОМАНДЕ!</b>\n👤 <i>От: {sender_name}</i>\n"
    body_text = f"\n💬 <b>Сообщение:</b>\n{custom_text}\n" if custom_text else ""
    mentions_block = "\n👥 <b>Отметка участников:</b>\n" + "\n".join(mentions)

    full_message = f"{header_text}{body_text}{mentions_block}"

    if message.chat.type in ["group", "supergroup"]:
        reply_to_id = message.reply_to_message.message_id if message.reply_to_message else None
        thread_id = getattr(message, "message_thread_id", None)
        try:
            bot.send_message(
                chat_id=message.chat.id,
                text=full_message,
                reply_to_message_id=reply_to_id,
                message_thread_id=thread_id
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
                    message_thread_id=thread_id
                )
                bot.send_message(
                    message.chat.id,
                    "✅ <b>Сообщение с отметкой всей команды успешно отправлено в общую группу!</b>",
                    reply_markup=keyboards.get_main_menu(user["role"] in ADMIN_ROLES, user["role"])
                )
            except Exception as e:
                bot.send_message(message.chat.id, f"⚠️ Не удалось отправить в группу: {e}")
        else:
            bot.send_message(
                message.chat.id,
                "ℹ️ Команда <code>/all</code> предназначена для использования <b>внутри группы команды</b>.\n"
                "Чтобы привязать группу, отправьте команду <code>/set_group</code> в нужном чате."
            )

# ==========================================
# 3. ДОБАВЛЕНИЕ ЗАДАЧИ (Только Председатель)
# ==========================================

@bot.message_handler(func=lambda msg: msg.text == "➕ Новая задача" or msg.text == "/new_task")
def handle_new_task(message: types.Message):
    user = db.get_user(message.from_user.id)
    if not user or user["role"] not in ADMIN_ROLES:
        bot.send_message(
            message.chat.id,
            "⛔ <b>Доступ запрещен.</b>\nДобавлять задачи может только Председатель."
        )
        return

    user_states[message.from_user.id] = {
        "step": "waiting_task_text",
        "data": {"selected_roles": []}
    }
    bot.send_message(
        message.chat.id,
        "📝 <b>Шаг 1 из 3: Текст задачи</b>\n\n"
        "Опишите суть задачи, что именно необходимо сделать:",
        reply_markup=keyboards.get_cancel_keyboard()
    )

# ==========================================
# 4. СПИСОК ЗАДАЧ И УПРАВЛЕНИЕ
# ==========================================

@bot.message_handler(func=lambda msg: msg.text == "📋 Список задач" or msg.text == "/tasks")
def handle_tasks_list(message: types.Message):
    user = db.get_user(message.from_user.id)
    if not user or user["role"] not in ADMIN_ROLES:
        bot.send_message(
            message.chat.id,
            "⛔ <b>Доступ ограничен.</b>\nПросматривать общий список задач и управлять ими может только Председатель."
        )
        return

    tasks = db.get_active_tasks()
    if not tasks:
        bot.send_message(message.chat.id, "🎉 <b>Активных задач нет!</b> Все задачи выполнены.")
        return

    bot.send_message(
        message.chat.id,
        f"📋 <b>Список активных задач ({len(tasks)}):</b>\n"
        "Под каждой задачей есть кнопки отметки о выполнении или продления дедлайна."
    )

    now = datetime.now()
    for task in tasks:
        task_id = task["id"]
        title = task["title"]
        target = task["target_roles"]
        target_display = "ВСЕ" if ("ALL" in target or target == "ALL") else ", ".join(target)

        try:
            dt = datetime.fromisoformat(task["deadline"])
            deadline_str = dt.strftime("%d.%m.%Y в %H:%M")
            is_overdue = dt < now
        except Exception:
            deadline_str = task["deadline"]
            is_overdue = False

        status_icon = "🔴 ПРОСРОЧЕНА" if is_overdue else "🟡 В работе"

        msg_text = (
            f"📌 <b>Задача #{task_id}</b> [{status_icon}]\n\n"
            f"📝 <b>Суть:</b> {title}\n"
            f"👥 <b>Назначено:</b> {target_display}\n"
            f"⏰ <b>Дедлайн:</b> {deadline_str}\n"
            f"👤 <b>Поставил:</b> {task['creator_name']}"
        )

        bot.send_message(
            message.chat.id,
            msg_text,
            reply_markup=keyboards.get_task_actions_keyboard(task_id)
        )

# ==========================================
# 5. ОБРАБОТКА ТЕКСТОВЫХ СОСТОЯНИЙ (FSM)
# ==========================================

@bot.message_handler(content_types=["text"])
def handle_text_messages(message: types.Message):
    if message.chat.type in ["group", "supergroup"]:
        # В группах игнорируем обычный текстовый чат, не шлем меню
        return

    user_id = message.from_user.id
    text = message.text.strip()

    # Проверка на отмену
    if text == "❌ Отмена":
        user_states.pop(user_id, None)
        user = db.get_user(user_id)
        user_role = user["role"] if user else ""
        is_admin = user_role in ADMIN_ROLES
        bot.send_message(message.chat.id, "Действие отменено.", reply_markup=keyboards.get_main_menu(is_admin, user_role))
        return

    state_info = user_states.get(user_id)
    if not state_info:
        return

    step = state_info.get("step")
    data = state_info.get("data", {})

    # Шаг регистрации: Имя
    if step == "waiting_first_name":
        if len(text) < 2 or len(text) > 40:
            bot.send_message(message.chat.id, "⚠️ Имя должно содержать от 2 до 40 символов. Попробуйте еще раз:")
            return
        data["first_name"] = text
        user_states[user_id] = {"step": "waiting_last_name", "data": data}
        bot.send_message(
            message.chat.id,
            f"Принято, {text}!\nТеперь введите вашу <b>фамилию</b>:",
            reply_markup=keyboards.get_cancel_keyboard()
        )
        return

    # Шаг регистрации: Фамилия
    elif step == "waiting_last_name":
        if len(text) < 2 or len(text) > 40:
            bot.send_message(message.chat.id, "⚠️ Фамилия должна содержать от 2 до 40 символов. Попробуйте еще раз:")
            return
        data["last_name"] = text
        user_states[user_id] = {"step": "waiting_group_number", "data": data}
        bot.send_message(
            message.chat.id,
            "Отлично!\nТеперь введите номер вашей <b>учебной группы</b> (например: <code>ИУ9-51Б</code> или <code>211-321</code>):",
            reply_markup=keyboards.get_cancel_keyboard()
        )
        return

    # Шаг регистрации: Номер группы
    elif step == "waiting_group_number":
        if len(text) < 1 or len(text) > 30:
            bot.send_message(message.chat.id, "⚠️ Номер группы должен содержать от 1 до 30 символов. Попробуйте еще раз:")
            return
        data["group_number"] = text
        user_states[user_id] = {"step": "waiting_role", "data": data}

        taken_roles = db.get_taken_roles(exclude_user_id=user_id)
        role_kb = keyboards.get_registration_roles_keyboard(taken_roles)

        if not role_kb.keyboard:
            bot.send_message(
                message.chat.id,
                "⚠️ <b>Внимание!</b>\nВсе доступные должности в команде на данный момент уже заняты.\n"
                "Обратитесь к Председателю для освобождения нужной должности."
            )
            return

        bot.send_message(
            message.chat.id,
            "Отлично! Теперь выберите вашу <b>должность</b> из свободных вакансий ниже:\n"
            "<i>(Занятые должности автоматически скрыты из списка)</i>",
            reply_markup=role_kb
        )
        return

    # Шаг создания задачи: Текст задачи
    elif step == "waiting_task_text":
        if len(text) < 3:
            bot.send_message(message.chat.id, "⚠️ Описание задачи слишком короткое. Опишите подробнее:")
            return
        data["task_text"] = text
        data["selected_roles"] = []
        user_states[user_id] = {"step": "waiting_roles", "data": data}
        bot.send_message(
            message.chat.id,
            "👥 <b>Шаг 2 из 3: Для кого эта задача?</b>\n\n"
            "Отметьте нужные должности кнопками ниже (можно выбрать несколько).\n"
            "Или нажмите <b>'ВСЕ'</b> для всей команды.\n\n"
            "После выбора нажмите зеленую кнопку <b>'Готово / Далее'</b>:",
            reply_markup=keyboards.get_target_roles_keyboard([])
        )
        return

    # Шаг создания задачи: Дедлайн
    elif step == "waiting_deadline":
        dt = parse_deadline(text)
        if not dt:
            bot.send_message(
                message.chat.id,
                "⚠️ <b>Неверный формат даты.</b>\n"
                "Введите дату в формате <code>ДД.ММ.ГГГГ ЧЧ:ММ</code> (например: <code>25.11.2026 18:00</code>):"
            )
            return

        now = datetime.now()
        if dt <= now:
            bot.send_message(message.chat.id, "⚠️ <b>Дедлайн не может быть в прошлом!</b> Укажите будущую дату:")
            return

        task_text = data.get("task_text")
        selected_roles = data.get("selected_roles", [])
        creator = db.get_user(user_id)
        creator_name = f"{creator['first_name']} {creator['last_name']}" if creator else message.from_user.full_name
        creator_role = creator["role"] if creator else "Руководитель"

        deadline_iso = dt.strftime("%Y-%m-%d %H:%M:%S")
        deadline_display = dt.strftime("%d.%m.%Y в %H:%M")

        task_id = db.create_task(
            title=task_text,
            creator_id=user_id,
            creator_name=f"{creator_name} ({creator_role})",
            target_roles=selected_roles,
            deadline_iso=deadline_iso
        )

        user_states.pop(user_id, None)
        is_admin = creator["role"] in ADMIN_ROLES if creator else True
        target_display = "ВСЕ" if ("ALL" in selected_roles or selected_roles == "ALL") else ", ".join(selected_roles)
        target_confirm = target_display
        if "ALL" in selected_roles or selected_roles == "ALL":
            topic_id = db.get_setting("general_topic_id")
            topic_obj = db.get_forum_topic(int(topic_id)) if (topic_id and str(topic_id).isdigit()) else None
            top_name = f"<b>{topic_obj['title']}</b>" if topic_obj else (f"ID <code>{topic_id}</code>" if topic_id else "Основной чат")
            target_confirm = f"ВСЕ <i>(опубликовано в: {top_name})</i>"

        bot.send_message(
            message.chat.id,
            f"✅ <b>Задача успешно создана!</b>\n\n"
            f"📝 <b>Задача:</b> {task_text}\n"
            f"👥 <b>Кому:</b> {target_confirm}\n"
            f"⏰ <b>Дедлайн:</b> {deadline_display}",
            reply_markup=keyboards.get_main_menu(is_admin, creator_role)
        )

        # Рассылка оповещения о новой задаче
        notify_msg = (
            f"🆕 <b>НОВАЯ ЗАДАЧА</b>\n\n"
            f"📝 {task_text}\n\n"
            f"👥 <b>Кому:</b> {target_display}\n"
            f"⏰ <b>Дедлайн:</b> {deadline_display}\n"
            f"👤 <b>Поставил:</b> {creator_name} ({creator_role})"
        )
        send_notification(bot, selected_roles, notify_msg)
        return

    # Шаг добавления даты уборки
    elif step == "waiting_cleaning_date":
        raw_text = text
        if "-" in raw_text:
            parts = [p.strip() for p in raw_text.split("-", 1)]
            date_part = parts[0]
            comment_part = parts[1]
        else:
            date_part = raw_text
            comment_part = ""

        db.add_cleaning_date(date_part, comment_part)
        user_states.pop(user_id, None)

        user = db.get_user(user_id)
        is_admin = bool(user and user["role"] in ADMIN_ROLES)
        comment_display = f" ({comment_part})" if comment_part else ""
        bot.send_message(
            message.chat.id,
            f"✅ Дата уборки <b>{date_part}</b>{comment_display} успешно добавлена в график!",
            reply_markup=keyboards.get_main_menu(is_admin=is_admin, role=user["role"] if user else "")
        )
        return

    # Шаг продления дедлайна
    elif step == "waiting_new_deadline":
        dt = parse_deadline(text)
        if not dt:
            bot.send_message(
                message.chat.id,
                "⚠️ <b>Неверный формат даты.</b>\nВведите дату в формате <code>ДД.ММ.ГГГГ ЧЧ:ММ</code>:"
            )
            return

        now = datetime.now()
        if dt <= now:
            bot.send_message(message.chat.id, "⚠️ Новый дедлайн должен быть в будущем! Попробуйте снова:")
            return

        task_id = data.get("task_id")
        task = db.get_task(task_id)
        if not task:
            user_states.pop(user_id, None)
            bot.send_message(message.chat.id, "Ошибка: задача не найдена.")
            return

        delta = dt - now
        reset_flags = {
            "reminded_overdue": 0,
            "reminded_1d": 1 if delta <= timedelta(days=1) else 0,
            "reminded_3d": 1 if delta <= timedelta(days=3) else 0,
            "reminded_5d": 1 if delta <= timedelta(days=5) else 0,
        }

        new_deadline_iso = dt.strftime("%Y-%m-%d %H:%M:%S")
        new_deadline_display = dt.strftime("%d.%m.%Y в %H:%M")

        db.extend_task_deadline(task_id, new_deadline_iso, reset_flags)
        user_states.pop(user_id, None)

        user = db.get_user(user_id)
        is_admin = user["role"] in ADMIN_ROLES if user else True
        admin_name = f"{user['first_name']} {user['last_name']}" if user else message.from_user.full_name
        admin_role = user["role"] if user else "Руководитель"

        bot.send_message(
            message.chat.id,
            f"✅ <b>Дедлайн по задаче #{task_id} успешно продлен!</b>\n\n"
            f"⏰ Новый дедлайн: <b>{new_deadline_display}</b>",
            reply_markup=keyboards.get_main_menu(is_admin, admin_role)
        )

        extend_msg = (
            f"⏳ <b>ПРОДЛЕНИЕ ДЕДЛАЙНА ПО ЗАДАЧЕ #{task_id}</b>\n\n"
            f"📝 <b>Задача:</b> {task['title']}\n"
            f"⏰ <b>Новый дедлайн:</b> {new_deadline_display}\n"
            f"👤 <b>Продлил:</b> {admin_name} ({admin_role})"
        )
        send_notification(bot, task["target_roles"], extend_msg)
        return

    # Шаг 1 создания собрания: Время
    elif step == "waiting_meeting_time":
        if len(text) < 2:
            bot.send_message(message.chat.id, "⚠️ Время и дата не могут быть пустыми. Попробуйте еще раз:")
            return
        data["meeting_time"] = text
        user_states[user_id] = {"step": "waiting_meeting_place", "data": data}
        bot.send_message(
            message.chat.id,
            f"Принято: <b>{text}</b>\n\n"
            "— <b>Шаг 2 из 3: Место проведения</b>\n\n"
            "Укажите место проведения собрания.\n"
            "<i>Например:\n"
            "• Кабинет профбюро (ауд. 320)\n"
            "• Ауд. 502л\n"
            "• Онлайн в Discord / Telegram</i>",
            reply_markup=keyboards.get_cancel_keyboard()
        )
        return

    # Шаг 2 создания собрания: Место
    elif step == "waiting_meeting_place":
        if len(text) < 2:
            bot.send_message(message.chat.id, "⚠️ Место проведения не может быть пустым. Попробуйте еще раз:")
            return
        data["meeting_place"] = text
        user_states[user_id] = {"step": "waiting_meeting_agenda", "data": data}
        bot.send_message(
            message.chat.id,
            f"Принято: <b>{text}</b>\n\n"
            "— <b>Шаг 3 из 3: Повестка собрания</b>\n\n"
            "Перечислите вопросы повестки (можно каждый пункт с новой строки или через точку с запятой / запятую).\n"
            "Бот автоматически оформит их в аккуратный нумерованный список.\n\n"
            "<i>Например:\n"
            "1. Подготовка ко Дню первокурсника\n"
            "2. Утверждение плана мероприятий\n"
            "3. Разное</i>",
            reply_markup=keyboards.get_cancel_keyboard()
        )
        return

    # Шаг 3 создания собрания: Повестка дня
    elif step == "waiting_meeting_agenda":
        if len(text) < 2:
            bot.send_message(message.chat.id, "⚠️ Повестка не может быть пустой. Напишите вопросы повестки:")
            return

        agenda_list = format_agenda_list(text)
        creator = db.get_user(user_id)
        creator_name = f"{creator['first_name']} {creator['last_name']}" if creator else message.from_user.full_name
        creator_role = creator["role"] if creator else "Руководство"
        is_admin = creator["role"] in ADMIN_ROLES if creator else False

        meeting_msg = (
            "<b>ОБЩЕЕ СОБРАНИЕ КОМАНДЫ</b>\n\n"
            f"— <b>Время:</b> {data['meeting_time']}\n"
            f"— <b>Место:</b> {data['meeting_place']}\n\n"
            "<b>Повестка дня:</b>\n"
            f"{agenda_list}\n\n"
            f"— <b>Организатор:</b> {creator_name} ({creator_role})"
        )

        user_states.pop(user_id, None)

        # Сохраняем собрание в базу, чтобы потом подтягивать повестку в протокол
        try:
            db.save_meeting(
                meeting_time=data["meeting_time"],
                meeting_place=data["meeting_place"],
                agenda=agenda_list,
                creator_id=user_id,
                creator_name=f"{creator_name} ({creator_role})",
            )
        except Exception as m_err:
            logger.warning(f"Не удалось сохранить собрание в БД: {m_err}")

        # Рассылка оповещения в группу команды и всем участникам в ЛС
        send_notification(bot, "ALL", meeting_msg)

        bot.send_message(
            message.chat.id,
            "<b>Собрание успешно назначено и опубликовано!</b>\n\n"
            f"— <b>Время:</b> {data['meeting_time']}\n"
            f"— <b>Место:</b> {data['meeting_place']}\n\n"
            "<b>Повестка дня:</b>\n"
            f"{agenda_list}\n\n"
            "— Информация отправлена в группу команды и всем участникам в личные сообщения.",
            reply_markup=keyboards.get_main_menu(is_admin, creator_role)
        )
        return

    # Шаг 1 создания служебной записки (пустой шаблон): На что (тема для таблицы и имени файла)
    elif step == "waiting_memo_purpose":
        if len(text) < 2:
            bot.send_message(message.chat.id, "⚠️ Укажите краткое название/назначение служебной записки (от 2 символов):")
            return
        data["purpose"] = text
        user_states[user_id] = {"step": "waiting_memo_target_date", "data": data}
        bot.send_message(
            message.chat.id,
            "📅 <b>Шаг 2 из 3: На какую дату служебная записка?</b>\n\n"
            "Укажите дату, на которую составляется служебная записка (пойдёт в столбец <b>«на Дата»</b> таблицы).\n"
            "<i>Например: <code>15.12.2026</code> (или отправьте <code>-</code>, если дата не требуется)</i>",
            reply_markup=keyboards.get_cancel_keyboard()
        )
        return

    # Шаг 2 создания служебной записки (пустой шаблон): На какую дату
    elif step == "waiting_memo_target_date":
        data["target_date"] = "" if text == "-" else text
        user_states[user_id] = {"step": "waiting_memo_body", "data": data}
        bot.send_message(
            message.chat.id,
            "📝 <b>Шаг 3 из 3: Основной текст служебной записки</b>\n\n"
            "Напишите текст служебной записки одним сообщением — бот вставит его в фирменный бланк "
            "сразу после обращения <i>«Уважаемый Роман Анатольевич!»</i>, присвоит следующий номер из таблицы, "
            "загрузит файл на Google Диск и добавит ссылку в таблицу:",
            reply_markup=keyboards.get_cancel_keyboard()
        )
        return

    # Шаг 3 создания служебной записки (пустой шаблон): Основной текст
    elif step == "waiting_memo_body":
        if len(text) < 3:
            bot.send_message(message.chat.id, "⚠️ Текст служебной записки слишком короткий. Введите подробнее:")
            return

        user = db.get_user(user_id)
        sender_first_name = user["first_name"] if user else (message.from_user.first_name or "")
        sender_last_name = user["last_name"] if user else (message.from_user.last_name or "")
        sender_role = user["role"] if user else ""
        is_admin = sender_role in ADMIN_ROLES

        purpose = data.get("purpose", "Служебная записка")
        target_date = data.get("target_date", "")
        user_states.pop(user_id, None)

        wait_msg = bot.send_message(
            message.chat.id,
            "⏳ <b>Формирую служебную записку...</b>\nПолучаю номер из таблицы и загружаю документ на Google Диск."
        )

        try:
            import io
            result = memos.create_and_sync_empty_memo(
                purpose=purpose,
                target_date=target_date,
                body_text=text,
                sender_first_name=sender_first_name,
                sender_last_name=sender_last_name,
                sender_role=sender_role,
                room="",
            )

            try:
                bot.delete_message(message.chat.id, wait_msg.message_id)
            except Exception:
                pass

            num_part = f" №{result['memo_number']}" if result["memo_number"] is not None else ""
            if result["google_synced"] and result["file_url"]:
                sync_info = (
                    f"📊 <b>Записано в Google Таблицу</b> (номер: <code>{result['memo_number']}</code>)\n"
                    f"🔗 <b>Google Диск:</b> {result['file_url']}"
                )
            else:
                err_note = result.get("google_error") or "Google Apps Script не подключён"
                sync_info = (
                    f"⚠️ <i>Документ создан локально, но не синхронизирован с Google ({err_note}).</i>"
                )

            target_date_line = f"🗓 <b>На дату:</b> {target_date}\n" if target_date else ""
            caption = (
                f"✅ <b>Служебная записка{num_part} готова!</b>\n\n"
                f"📌 <b>На что:</b> {purpose}\n"
                f"📅 <b>От даты:</b> {result['date_str']}\n"
                f"{target_date_line}"
                f"{sync_info}"
            )

            doc_buf = io.BytesIO(result["doc_bytes"])
            bot.send_document(
                chat_id=message.chat.id,
                document=(result["filename"], doc_buf),
                caption=caption,
                reply_markup=keyboards.get_main_menu(is_admin, sender_role),
            )

            # Отправляем копию Председателю, 1-му заместителю и Секретарю
            creator_full = f"{sender_first_name} {sender_last_name}".strip()
            notify_caption = (
                f"📄 <b>Создана новая служебная записка{num_part}</b>\n\n"
                f"👤 <b>Автор:</b> {creator_full} ({sender_role})\n"
                f"📌 <b>На что:</b> {purpose}\n"
                f"📅 <b>От даты:</b> {result['date_str']}\n"
                f"{target_date_line}"
                f"{sync_info}"
            )
            notify_memo_recipients(user_id, sender_role, result["filename"], result["doc_bytes"], notify_caption)
        except Exception as e:
            logger.error(f"Ошибка генерации служебной записки: {e}", exc_info=True)
            bot.send_message(
                message.chat.id,
                f"⚠️ Не удалось сформировать документ: {e}",
                reply_markup=keyboards.get_main_menu(is_admin, sender_role),
            )
        return

    # --- Бронь кабинета (пошаговое заполнение) ---

    # Одноразовый запрос отчества (если его ещё нет в базе участников)
    elif step == "waiting_room_patronymic":
        if len(text) < 2 or len(text) > 40:
            bot.send_message(message.chat.id, "⚠️ Отчество должно содержать от 2 до 40 символов. Попробуйте ещё раз:")
            return
        db.update_user_patronymic(user_id, text)
        user = db.get_user(user_id)
        first_name = user["first_name"] if user else (message.from_user.first_name or "")
        last_name = user["last_name"] if user else (message.from_user.last_name or "")
        fio_full = f"{last_name} {first_name} {text}".strip()
        data["fio_full"] = fio_full
        user_states[user_id] = {"step": "waiting_room_title", "data": data}
        bot.send_message(
            message.chat.id,
            f"✅ Отчество сохранено! Ваше ФИО: <b>{fio_full}</b>\n\n"
            "📌 <b>Шаг 1 из 6: Название служебной записки</b>\n\n"
            "Введите краткое название — оно пойдёт в столбец <b>«На что»</b> Google Таблицы и в имя файла.\n"
            "<i>Например: <code>Собрание ивента</code> или <code>Собрание ЛГ</code></i>",
            reply_markup=keyboards.get_cancel_keyboard()
        )
        return

    # Шаг 1 из 6: Название служебной записки (для таблицы и имени файла)
    elif step == "waiting_room_title":
        if len(text) < 2:
            bot.send_message(message.chat.id, "⚠️ Введите краткое название служебной записки (от 2 символов):")
            return
        data["title"] = text
        user_states[user_id] = {"step": "waiting_room_number", "data": data}
        bot.send_message(
            message.chat.id,
            "🏫 <b>Шаг 2 из 6: Номер кабинета / аудитории</b>\n\n"
            "Укажите номер аудитории (или несколько через запятую) — он пойдёт в текст и в столбец <b>«кабинет»</b> таблицы.\n"
            "<i>Например: <code>257</code> или <code>110, 255</code></i>",
            reply_markup=keyboards.get_cancel_keyboard()
        )
        return

    # Шаг 2 из 6: Номер кабинета
    elif step == "waiting_room_number":
        if len(text) < 1:
            bot.send_message(message.chat.id, "⚠️ Укажите номер кабинета:")
            return
        data["room"] = text
        user_states[user_id] = {"step": "waiting_room_address", "data": data}
        bot.send_message(
            message.chat.id,
            "📍 <b>Шаг 3 из 6: Адрес корпуса</b>\n\n"
            "Нажмите кнопку ниже для стандартного адреса или введите другой адрес вручную:",
            reply_markup=keyboards.get_memo_address_keyboard()
        )
        return

    # Шаг 3 из 6: Адрес корпуса (ввод вручную)
    elif step == "waiting_room_address":
        if len(text) < 3:
            bot.send_message(message.chat.id, "⚠️ Укажите корректный адрес корпуса:")
            return
        data["address"] = text
        user_states[user_id] = {"step": "waiting_room_date", "data": data}
        bot.send_message(
            message.chat.id,
            "📅 <b>Шаг 4 из 6: На какую дату бронь?</b>\n\n"
            "Введите дату, на которую нужен кабинет (пойдёт в текст и в столбец <b>«на Дата»</b> таблицы).\n"
            "<i>Например: <code>15.12.2026</code></i>",
            reply_markup=keyboards.get_cancel_keyboard()
        )
        return

    # Шаг 4 из 6: Дата бронирования
    elif step == "waiting_room_date":
        if len(text) < 4:
            bot.send_message(message.chat.id, "⚠️ Укажите дату (например: <code>15.12.2026</code>):")
            return
        data["target_date"] = text
        user_states[user_id] = {"step": "waiting_room_time", "data": data}
        bot.send_message(
            message.chat.id,
            "⏰ <b>Шаг 5 из 6: Время бронирования</b>\n\n"
            "Укажите интервал времени.\n"
            "<i>Например: <code>17:00-20:00</code> или <code>с 16:30 до 20:00</code></i>",
            reply_markup=keyboards.get_cancel_keyboard()
        )
        return

    # Шаг 5 из 6: Время бронирования
    elif step == "waiting_room_time":
        if len(text) < 3:
            bot.send_message(message.chat.id, "⚠️ Укажите время (например: <code>17:00-20:00</code>):")
            return
        data["time_range"] = text
        user_states[user_id] = {"step": "waiting_room_purpose", "data": data}
        bot.send_message(
            message.chat.id,
            "📝 <b>Шаг 6 из 6: Цель для текста служебной записки</b>\n\n"
            "Напишите, для чего нужен кабинет — это пойдёт <b>только в текст документа</b> (<i>«Для проведения ...»</i>).\n"
            "<i>Например: <code>собрания ивент-отдела</code> или <code>собрания Лидеров Групп ИСПО</code></i>",
            reply_markup=keyboards.get_cancel_keyboard()
        )
        return

    # Шаг 6 из 6: Цель для текста -> генерация и отправка
    elif step == "waiting_room_purpose":
        if len(text) < 2:
            bot.send_message(message.chat.id, "⚠️ Опишите цель бронирования подробнее:")
            return

        user = db.get_user(user_id)
        sender_first_name = user["first_name"] if user else (message.from_user.first_name or "")
        sender_last_name = user["last_name"] if user else (message.from_user.last_name or "")
        sender_role = user["role"] if user else ""
        is_admin = sender_role in ADMIN_ROLES

        title = data.get("title", text)
        fio_full = data.get("fio_full", f"{sender_last_name} {sender_first_name}".strip())
        room = data.get("room", "")
        address = data.get("address", "пр. Энгельса, 23")
        target_date = data.get("target_date", "")
        time_range = data.get("time_range", "")
        purpose = text
        user_states.pop(user_id, None)

        wait_msg = bot.send_message(
            message.chat.id,
            "⏳ <b>Формирую служебную записку на бронь кабинета...</b>\n"
            "Получаю номер из таблицы и загружаю документ на Google Диск."
        )

        try:
            import io
            result = memos.create_and_sync_room_memo(
                title=title,
                fio_full=fio_full,
                room=room,
                address=address,
                target_date=target_date,
                time_range=time_range,
                purpose=purpose,
                sender_first_name=sender_first_name,
                sender_last_name=sender_last_name,
                sender_role=sender_role,
            )

            try:
                bot.delete_message(message.chat.id, wait_msg.message_id)
            except Exception:
                pass

            num_part = f" №{result['memo_number']}" if result["memo_number"] is not None else ""
            if result["google_synced"] and result["file_url"]:
                sync_info = (
                    f"📊 <b>Записано в Google Таблицу</b> (номер: <code>{result['memo_number']}</code>)\n"
                    f"🔗 <b>Google Диск:</b> {result['file_url']}"
                )
            else:
                err_note = result.get("google_error") or "Google Apps Script не подключён"
                sync_info = (
                    f"⚠️ <i>Документ создан локально, но не синхронизирован с Google ({err_note}).</i>"
                )

            caption = (
                f"✅ <b>Служебная записка{num_part} (бронь кабинета) готова!</b>\n\n"
                f"📌 <b>Название (в таблице):</b> {title}\n"
                f"🏫 <b>Кабинет:</b> {room} ({address})\n"
                f"📅 <b>От даты:</b> {result['date_str']}\n"
                f"🗓 <b>На дату:</b> {target_date} ({memos.format_time_range(time_range)})\n"
                f"{sync_info}"
            )

            doc_buf = io.BytesIO(result["doc_bytes"])
            bot.send_document(
                chat_id=message.chat.id,
                document=(result["filename"], doc_buf),
                caption=caption,
                reply_markup=keyboards.get_main_menu(is_admin, sender_role),
            )

            # Отправляем копию Председателю, 1-му заместителю и Секретарю
            notify_caption = (
                f"📄 <b>Создана новая служебная записка{num_part} (бронь кабинета)</b>\n\n"
                f"👤 <b>Автор:</b> {fio_full} ({sender_role})\n"
                f"📌 <b>Название (в таблице):</b> {title}\n"
                f"🏫 <b>Кабинет:</b> {room} ({address})\n"
                f"📅 <b>От даты:</b> {result['date_str']}\n"
                f"🗓 <b>На дату:</b> {target_date} ({memos.format_time_range(time_range)})\n"
                f"{sync_info}"
            )
            notify_memo_recipients(user_id, sender_role, result["filename"], result["doc_bytes"], notify_caption)
        except Exception as e:
            logger.error(f"Ошибка генерации служебной записки на бронь кабинета: {e}", exc_info=True)
            bot.send_message(
                message.chat.id,
                f"⚠️ Не удалось сформировать документ: {e}",
                reply_markup=keyboards.get_main_menu(is_admin, sender_role),
            )
        return

    # --- Протокол собрания ---

    # Ручной ввод повестки собрания
    elif step == "waiting_protocol_agenda":
        if len(text) < 3:
            bot.send_message(message.chat.id, "⚠️ Введите пункты повестки собрания:")
            return
        agenda_formatted = format_agenda_list(text)
        data["agenda"] = agenda_formatted
        data.setdefault("meeting_time", datetime.now().strftime("%d.%m.%Y"))
        data.setdefault("meeting_place", "Кабинет ПРОФ.ИСПО")
        user_states[user_id] = {"step": "waiting_protocol_mode", "data": data}
        bot.send_message(
            message.chat.id,
            f"✅ <b>Повестка принята:</b>\n{agenda_formatted}\n\n"
            "<b>Шаг 2 из 2: Как заполнить протокол?</b>\n"
            "• <b>🤖 Сгенерировать по повестке (ИИ)</b> — бот сам оформит ход обсуждения и решения\n"
            "• <b>🎙️ По аудиозаписи или расшифровке</b> — отправьте голосовое, аудиофайл или текст расшифровки",
            reply_markup=keyboards.get_protocol_mode_keyboard()
        )
        return

    # Получение текстовой расшифровки собрания
    elif step == "waiting_protocol_source":
        if len(text) < 10:
            bot.send_message(
                message.chat.id,
                "⚠️ Расшифровка слишком короткая. Отправьте голосовое сообщение, аудиофайл, .txt/.docx файл или текст расшифровки:"
            )
            return
        state_data = dict(data)
        user_states.pop(user_id, None)
        _finish_and_send_protocol(message.chat.id, user_id, state_data, transcript=text)
        return

@bot.message_handler(content_types=["voice", "audio", "document"])
def handle_protocol_media(message: types.Message):
    """Принимает голосовое сообщение, аудиофайл или документ с расшифровкой для протокола."""
    if message.chat.type in ["group", "supergroup"]:
        return

    user_id = message.from_user.id
    state_info = user_states.get(user_id)
    if not state_info or state_info.get("step") != "waiting_protocol_source":
        return

    state_data = dict(state_info.get("data", {}))
    user = db.get_user(user_id)
    user_role = user["role"] if user else ""
    is_admin = user_role in ADMIN_ROLES

    try:
        file_id = None
        mime_type = "audio/ogg"
        is_audio = False
        file_name = ""

        if message.voice:
            file_id = message.voice.file_id
            mime_type = message.voice.mime_type or "audio/ogg"
            is_audio = True
        elif message.audio:
            file_id = message.audio.file_id
            mime_type = message.audio.mime_type or "audio/mpeg"
            is_audio = True
        elif message.document:
            file_id = message.document.file_id
            file_name = (message.document.file_name or "").lower()
            mime_type = message.document.mime_type or ""
            if mime_type.startswith("audio/") or file_name.endswith((".mp3", ".ogg", ".oga", ".wav", ".m4a", ".aac", ".flac")):
                is_audio = True
                if not mime_type:
                    ext_map = {
                        ".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4",
                        ".ogg": "audio/ogg", ".oga": "audio/ogg", ".aac": "audio/aac", ".flac": "audio/flac",
                    }
                    for ext, mt in ext_map.items():
                        if file_name.endswith(ext):
                            mime_type = mt
                            break
            elif not file_name.endswith((".txt", ".docx")):
                bot.send_message(
                    message.chat.id,
                    "⚠️ Поддерживаются голосовые, аудиофайлы (`.mp3`, `.m4a`, `.ogg`, `.wav`), а также текстовые файлы `.txt` и `.docx`."
                )
                return

        if not file_id:
            return

        user_states.pop(user_id, None)
        file_info = bot.get_file(file_id)
        downloaded = bot.download_file(file_info.file_path)

        transcript_text = ""
        if is_audio:
            trans_msg = bot.send_message(
                message.chat.id,
                "🎙️ <b>Аудио получено!</b> Расшифровываю запись через Google AI Studio (Gemini)..."
            )
            transcript_text = protocols.transcribe_audio_with_gemini(downloaded, mime_type=mime_type)
            try:
                bot.delete_message(message.chat.id, trans_msg.message_id)
            except Exception:
                pass

            # Отправляем саму расшифровку файлом .txt, чтобы можно было сохранить/проверить
            import io
            txt_buf = io.BytesIO(transcript_text.encode("utf-8"))
            bot.send_document(
                chat_id=message.chat.id,
                document=(f"Расшифровка_{datetime.now().strftime('%d.%m.%Y')}.txt", txt_buf),
                caption="📝 <b>Расшифровка аудио готова!</b> Теперь заполняю протокол..."
            )
        elif file_name.endswith(".docx"):
            import io
            from docx import Document
            doc_in = Document(io.BytesIO(downloaded))
            transcript_text = "\n".join(p.text for p in doc_in.paragraphs if p.text.strip())
        else:
            transcript_text = downloaded.decode("utf-8", errors="replace").strip()

        if not transcript_text:
            bot.send_message(
                message.chat.id,
                "⚠️ Не удалось извлечь текст из файла.",
                reply_markup=keyboards.get_main_menu(is_admin, user_role)
            )
            return

        _finish_and_send_protocol(message.chat.id, user_id, state_data, transcript=transcript_text)
    except Exception as e:
        logger.error(f"Ошибка обработки медиа для протокола: {e}", exc_info=True)
        bot.send_message(
            message.chat.id,
            f"⚠️ Ошибка при обработке файла/аудио: {e}",
            reply_markup=keyboards.get_main_menu(is_admin, user_role)
        )

# ==========================================
# 6. ИНЛАЙН КНОПКИ (CALLBACKS)
# ==========================================

@bot.callback_query_handler(func=lambda call: True)
def handle_callbacks(call: types.CallbackQuery):
    user_id = call.from_user.id
    data_str = call.data

    # Выбор должности при регистрации
    if data_str.startswith("reg_role:"):
        role_idx = int(data_str.split(":")[1])
        selected_role = ROLES[role_idx]

        # Проверка: не занята ли должность другим участником
        taken_roles = db.get_taken_roles(exclude_user_id=user_id)
        if selected_role in taken_roles:
            bot.answer_callback_query(call.id, "⚠️ Эта должность уже занята! Пожалуйста, выберите другую.", show_alert=True)
            try:
                bot.edit_message_reply_markup(
                    call.message.chat.id,
                    call.message.message_id,
                    reply_markup=keyboards.get_registration_roles_keyboard(taken_roles)
                )
            except Exception:
                pass
            return

        state_info = user_states.get(user_id, {})
        u_data = state_info.get("data", {})
        first_name = u_data.get("first_name", call.from_user.first_name)
        last_name = u_data.get("last_name", call.from_user.last_name or "")
        group_number = u_data.get("group_number", "не указана")
        username = call.from_user.username

        db.save_user(
            user_id=user_id,
            first_name=first_name,
            last_name=last_name,
            group_number=group_number,
            username=username,
            role=selected_role
        )

        user_states.pop(user_id, None)
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass

        is_admin = selected_role in ADMIN_ROLES
        perks = "\n👑 <b>Вам доступны функции Председателя по созданию и контролю задач!</b>" if is_admin else ""

        bot.send_message(
            call.message.chat.id,
            f"🎉 <b>Регистрация успешно завершена!</b>\n\n"
            f"👤 <b>ФИО:</b> {first_name} {last_name}\n"
            f"🎓 <b>Группа:</b> {group_number}\n"
            f"💼 <b>Должность:</b> {selected_role}\n"
            f"🔗 <b>Telegram:</b> @{username or 'нет'}\n"
            f"{perks}\n\n"
            f"Бот будет напоминать вам о дедлайнах за 5, 3 и 1 день, а также в случае просрочки.",
            reply_markup=keyboards.get_main_menu(is_admin, selected_role)
        )
        bot.answer_callback_query(call.id, "Регистрация завершена!")
        return

    # Выбор ролей при создании задачи
    if data_str.startswith("target:"):
        action = data_str.split(":")[1]
        state_info = user_states.get(user_id)
        if not state_info or state_info.get("step") != "waiting_roles":
            bot.answer_callback_query(call.id, "Создание задачи не активно.")
            return

        selected_roles = state_info["data"].get("selected_roles", [])

        if action == "CANCEL":
            user_states.pop(user_id, None)
            try:
                bot.delete_message(call.message.chat.id, call.message.message_id)
            except Exception:
                pass
            user = db.get_user(user_id)
            user_role = user["role"] if user else ""
            is_admin = user_role in ADMIN_ROLES
            bot.send_message(call.message.chat.id, "Создание задачи отменено.", reply_markup=keyboards.get_main_menu(is_admin, user_role))
            bot.answer_callback_query(call.id)
            return

        elif action == "DONE":
            if not selected_roles:
                bot.answer_callback_query(call.id, "⚠️ Выберите хотя бы одну должность или вариант 'ВСЕ'!", show_alert=True)
                return

            state_info["step"] = "waiting_deadline"
            try:
                bot.delete_message(call.message.chat.id, call.message.message_id)
            except Exception:
                pass

            if "ALL" in selected_roles or selected_roles == "ALL":
                topic_id = db.get_setting("general_topic_id")
                topic_obj = db.get_forum_topic(int(topic_id)) if (topic_id and str(topic_id).isdigit()) else None
                top_name = f"<b>{topic_obj['title']}</b>" if topic_obj else (f"ID <code>{topic_id}</code>" if topic_id else "Основной раздел (без темы)")
                roles_display = f"ВСЕ <i>(будет опубликовано в: {top_name})</i>"
            else:
                roles_display = ", ".join(selected_roles)

            bot.send_message(
                call.message.chat.id,
                f"🎯 Выбрано: {roles_display}\n\n"
                "⏰ <b>Шаг 3 из 3: Дедлайн задачи</b>\n\n"
                "Введите дату и время дедлайна в формате:\n"
                "• <code>25.11.2026 18:00</code> (дата и время)\n"
                "• <code>25.11.2026</code> (дедлайн до конца дня 23:59)\n"
                "• <code>25.11 15:00</code> (текущий год)",
                reply_markup=keyboards.get_cancel_keyboard()
            )
            bot.answer_callback_query(call.id)
            return

        elif action == "ALL":
            if "ALL" in selected_roles:
                selected_roles = []
            else:
                selected_roles = ["ALL"]
        else:
            if "ALL" in selected_roles:
                selected_roles = []
            try:
                role_idx = int(action)
                role_name = ROLES[role_idx]
                if role_name in selected_roles:
                    selected_roles.remove(role_name)
                else:
                    selected_roles.append(role_name)
            except Exception:
                pass

        state_info["data"]["selected_roles"] = selected_roles
        try:
            bot.edit_message_reply_markup(
                call.message.chat.id,
                call.message.message_id,
                reply_markup=keyboards.get_target_roles_keyboard(selected_roles)
            )
        except Exception:
            pass
        bot.answer_callback_query(call.id)
        return

    # Завершение задачи
    if data_str.startswith("done:"):
        user = db.get_user(user_id)
        if not user or user["role"] not in ADMIN_ROLES:
            bot.answer_callback_query(call.id, "⛔ Только Председатель может закрывать задачи.", show_alert=True)
            return

        task_id = int(data_str.split(":")[1])
        task = db.get_task(task_id)
        if not task:
            bot.answer_callback_query(call.id, "Задача не найдена.")
            return

        db.complete_task(task_id)
        done_time = datetime.now().strftime("%d.%m.%Y %H:%M")
        try:
            new_text = call.message.html_text + f"\n\n✅ <b>ВЫПОЛНЕНО ({done_time})</b>"
            bot.edit_message_text(new_text, call.message.chat.id, call.message.message_id, reply_markup=None)
        except Exception:
            pass

        bot.answer_callback_query(call.id, "Задача отмечена как выполненная!")

        # Оповещаем исполнителей
        done_msg = (
            f"✅ <b>ЗАДАЧА ВЫПОЛНЕНА!</b>\n\n"
            f"📝 {task['title']}\n\n"
            f"🎉 Председатель отметил задачу как успешно закрытую."
        )
        send_notification(bot, task["target_roles"], done_msg)
        return

    # Продление дедлайна
    if data_str.startswith("extend:"):
        user = db.get_user(user_id)
        if not user or user["role"] not in ADMIN_ROLES:
            bot.answer_callback_query(call.id, "⛔ Только Председатель может продлевать дедлайн.", show_alert=True)
            return

        task_id = int(data_str.split(":")[1])
        task = db.get_task(task_id)
        if not task:
            bot.answer_callback_query(call.id, "Задача не найдена.")
            return

        user_states[user_id] = {
            "step": "waiting_new_deadline",
            "data": {"task_id": task_id}
        }

        dt_str = task["deadline"]
        try:
            dt = datetime.fromisoformat(dt_str)
            dt_str = dt.strftime("%d.%m.%Y в %H:%M")
        except Exception:
            pass

        bot.send_message(
            call.message.chat.id,
            f"⏳ <b>Продление дедлайна по задаче #{task_id}</b>\n\n"
            f"📝 <b>Задача:</b> {task['title']}\n"
            f"⏰ <b>Текущий дедлайн:</b> {dt_str}\n\n"
            "Введите <b>новую дату и время</b> дедлайна:\n"
            "Например: <code>30.11.2026 19:00</code> или <code>30.11.2026</code>",
            reply_markup=keyboards.get_cancel_keyboard()
        )
        bot.answer_callback_query(call.id)
        return

    # Выбор пользователя для снятия с должности (Председатель)
    if data_str.startswith("rm_usr:"):
        user = db.get_user(user_id)
        if not user or user["role"] not in ADMIN_ROLES:
            bot.answer_callback_query(call.id, "⛔ Доступно только Председателю.", show_alert=True)
            return

        target_id = int(data_str.split(":")[1])
        target_user = db.get_user(target_id)
        if not target_user:
            bot.answer_callback_query(call.id, "Пользователь не найден в базе.", show_alert=True)
            return

        bot.edit_message_text(
            f"⚠️ <b>Подтверждение действия</b>\n\n"
            f"Вы действительно хотите снять сотрудника <b>{target_user['first_name']} {target_user['last_name']}</b> "
            f"с должности <b>{target_user['role']}</b>?\n\n"
            "Его профиль будет удален из базы, а доступ сброшен.",
            call.message.chat.id,
            call.message.message_id,
            reply_markup=keyboards.get_confirm_remove_keyboard(target_id)
        )
        bot.answer_callback_query(call.id)
        return

    # Подтверждение снятия с должности
    if data_str.startswith("conf_rm:"):
        user = db.get_user(user_id)
        if not user or user["role"] not in ADMIN_ROLES:
            bot.answer_callback_query(call.id, "⛔ Доступно только Председателю.", show_alert=True)
            return

        target_id = int(data_str.split(":")[1])
        target_user = db.get_user(target_id)
        if target_user:
            db.delete_user(target_id)
            bot.edit_message_text(
                f"✅ Сотрудник <b>{target_user['first_name']} {target_user['last_name']}</b> "
                f"успешно снят с должности <b>{target_user['role']}</b>.",
                call.message.chat.id,
                call.message.message_id
            )
            bot.answer_callback_query(call.id, "Сотрудник снят с должности!")

            # Оповещаем самого сотрудника
            try:
                bot.send_message(
                    target_id,
                    f"⚠️ <b>Внимание!</b>\n\n"
                    f"Председатель снял вас с должности <b>{target_user['role']}</b>.\n"
                    f"Ваш профиль в боте был сброшен. Чтобы зарегистрироваться заново, отправьте команду /start."
                )
            except Exception:
                pass
        else:
            bot.answer_callback_query(call.id, "Пользователь уже удален.")
        return

    # Отмена удаления
    if data_str == "rm_cancel":
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        bot.answer_callback_query(call.id, "Отменено.")
        return

    # Добавление даты уборки (Председатель и Завхоз)
    if data_str == "clean:add":
        user = db.get_user(user_id)
        if not user or user["role"] not in CLEANING_ROLES:
            bot.answer_callback_query(call.id, "⛔ Доступно только Председателю и Завхозу.", show_alert=True)
            return

        user_states[user_id] = {"step": "waiting_cleaning_date", "data": {}}
        bot.send_message(
            call.message.chat.id,
            "📅 <b>Добавление даты уборки кабинета</b>\n\n"
            "Введите дату уборки (и при желании комментарий через дефис).\n"
            "Например:\n"
            "• <code>10.11.2026</code>\n"
            "• <code>15.11.2026 - Генеральная уборка</code>\n"
            "• <code>20.11 в 18:00</code>",
            reply_markup=keyboards.get_cancel_keyboard()
        )
        bot.answer_callback_query(call.id)
        return

    # Меню удаления даты уборки (Председатель и Завхоз)
    if data_str == "clean:del_menu":
        user = db.get_user(user_id)
        if not user or user["role"] not in CLEANING_ROLES:
            bot.answer_callback_query(call.id, "⛔ Доступно только Председателю и Завхозу.", show_alert=True)
            return

        dates = db.get_cleaning_schedule()
        if not dates:
            bot.answer_callback_query(call.id, "В графике нет дат для удаления.", show_alert=True)
            return

        bot.edit_message_text(
            "🗑️ <b>Выберите дату, которую нужно удалить из графика:</b>",
            call.message.chat.id,
            call.message.message_id,
            reply_markup=keyboards.get_delete_cleaning_keyboard(dates)
        )
        bot.answer_callback_query(call.id)
        return

    # Удаление конкретной даты уборки
    if data_str.startswith("clean:del:"):
        user = db.get_user(user_id)
        if not user or user["role"] not in CLEANING_ROLES:
            bot.answer_callback_query(call.id, "⛔ Доступно только Председателю и Завхозу.", show_alert=True)
            return

        schedule_id = int(data_str.split(":")[2])
        db.delete_cleaning_date(schedule_id)
        bot.edit_message_text(
            "✅ Дата уборки успешно удалена из графика.",
            call.message.chat.id,
            call.message.message_id
        )
        bot.answer_callback_query(call.id, "Удалено!")
        return

    # Отмена в меню уборки
    if data_str == "clean:cancel":
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        bot.answer_callback_query(call.id, "Отменено.")
        return

    # Выбор активной темы для задач ВСЕ
    if data_str.startswith("set_active_topic:"):
        user = db.get_user(user_id)
        if not user or user["role"] not in ADMIN_ROLES:
            bot.answer_callback_query(call.id, "⛔ Доступно только Председателю.", show_alert=True)
            return

        choice = data_str.split(":")[1]
        if choice == "none":
            db.set_setting("general_topic_id", "")
            bot.answer_callback_query(call.id, "Выбран Основной чат (без темы)")
        else:
            db.set_setting("general_topic_id", choice)
            top_obj = db.get_forum_topic(int(choice)) if choice.isdigit() else None
            top_name = top_obj["title"] if top_obj else f"ID {choice}"
            bot.answer_callback_query(call.id, f"Выбрана тема: {top_name}")

        # Обновляем инлайн-кнопки
        chat_id = db.get_setting("general_chat_id")
        current_topic_id = db.get_setting("general_topic_id")
        topics = db.get_forum_topics()

        active_title = "Основной чат (без темы)"
        if current_topic_id and str(current_topic_id).strip() != "":
            current_obj = db.get_forum_topic(int(current_topic_id)) if str(current_topic_id).isdigit() else None
            active_title = f"{current_obj['title']} (ID: {current_topic_id})" if current_obj else f"ID {current_topic_id}"

        chat_info = f"<code>{chat_id}</code>" if chat_id else "<i>не привязана</i>"
        try:
            bot.edit_message_text(
                f"📌 <b>Выбор темы в группе для задач 'ВСЕ'</b>\n\n"
                f"👥 <b>Привязанная группа:</b> {chat_info}\n"
                f"🎯 <b>Текущая активная тема:</b> <b>{active_title}</b>\n\n"
                f"Выберите тему из списка ниже нажатием кнопки (отмечена галочкой ✅), либо добавьте новую прямо из группы:",
                call.message.chat.id,
                call.message.message_id,
                reply_markup=keyboards.get_topics_keyboard(topics, current_topic_id)
            )
        except Exception:
            pass
        return

    # Справка по добавлению темы
    if data_str == "topic:help":
        bot.answer_callback_query(call.id)
        bot.send_message(
            call.message.chat.id,
            "💡 <b>Как добавить тему (топик) форума в этот список:</b>\n\n"
            "1. Зайдите в супергруппу вашей команды.\n"
            "2. Откройте нужную ветку/топик (например, 'Задачи' или 'Дедлайны').\n"
            "3. Отправьте прямо в эту ветку команду:\n"
            "👉 <code>/set_topic Название темы</code>\n\n"
            "Бот автоматически считает ID этой ветки, сохранит её с указанным названием и добавит в кнопки быстрого выбора!"
        )
        return

    # Выбор шаблона служебной записки
    if data_str.startswith("memo:"):
        memo_type = data_str.split(":", 1)[1]

        if memo_type == "cancel":
            user_states.pop(user_id, None)
            try:
                bot.delete_message(call.message.chat.id, call.message.message_id)
            except Exception:
                pass
            bot.answer_callback_query(call.id, "Отменено.")
            return

        if memo_type == "room":
            user = db.get_user(user_id)
            if not user:
                bot.answer_callback_query(call.id, "Сначала зарегистрируйтесь через /start.", show_alert=True)
                return

            try:
                bot.delete_message(call.message.chat.id, call.message.message_id)
            except Exception:
                pass

            patronymic = (user.get("patronymic") or "").strip()
            if not patronymic:
                user_states[user_id] = {"step": "waiting_room_patronymic", "data": {"template": "room"}}
                bot.send_message(
                    call.message.chat.id,
                    "🏫 <b>Служебная записка — Бронь кабинета</b>\n\n"
                    f"👤 В профиле указано: <b>{user['last_name']} {user['first_name']}</b>.\n"
                    "Для оформления служебной записки введите ваше <b>отчество</b> — бот запишет его в базу и больше не будет спрашивать:\n"
                    "<i>Например: <code>Андреевич</code></i>",
                    reply_markup=keyboards.get_cancel_keyboard()
                )
            else:
                fio_full = f"{user['last_name']} {user['first_name']} {patronymic}".strip()
                user_states[user_id] = {"step": "waiting_room_title", "data": {"template": "room", "fio_full": fio_full}}
                bot.send_message(
                    call.message.chat.id,
                    "🏫 <b>Служебная записка — Бронь кабинета</b>\n"
                    f"👤 ФИО из профиля: <b>{fio_full}</b>\n\n"
                    "📌 <b>Шаг 1 из 6: Название служебной записки</b>\n"
                    "Введите краткое название — оно пойдёт в столбец <b>«На что»</b> Google Таблицы и в имя файла.\n"
                    "<i>Например: <code>Собрание ивента</code> или <code>Собрание ЛГ</code></i>",
                    reply_markup=keyboards.get_cancel_keyboard()
                )
            bot.answer_callback_query(call.id)
            return

        if memo_type == "empty":
            user = db.get_user(user_id)
            if not user:
                bot.answer_callback_query(call.id, "Сначала зарегистрируйтесь через /start.", show_alert=True)
                return

            user_states[user_id] = {"step": "waiting_memo_purpose", "data": {"template": "empty"}}
            try:
                bot.delete_message(call.message.chat.id, call.message.message_id)
            except Exception:
                pass
            bot.send_message(
                call.message.chat.id,
                "📄 <b>Служебная записка (пустой шаблон)</b>\n\n"
                "📌 <b>Шаг 1 из 3: На что служебная записка?</b>\n"
                "Напишите краткую тему/назначение — она пойдёт в столбец <b>«На что»</b> Google Таблицы и в название файла.\n"
                "<i>Например: Собрание ивента, Согласование мероприятия</i>",
                reply_markup=keyboards.get_cancel_keyboard()
            )
            bot.answer_callback_query(call.id)
            return

    # Быстрый выбор адреса корпуса для брони кабинета
    if data_str.startswith("memo_addr:"):
        state_info = user_states.get(user_id)
        if not state_info or state_info.get("step") != "waiting_room_address":
            bot.answer_callback_query(call.id, "Заполнение служебной записки не активно.")
            return

        addr_code = data_str.split(":", 1)[1]
        addr_map = {
            "engels23": "пр. Энгельса, 23",
            "primorsky63": "пр. Приморский, 63",
        }
        address = addr_map.get(addr_code, addr_code)
        state_info["data"]["address"] = address
        state_info["step"] = "waiting_room_date"

        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass

        bot.send_message(
            call.message.chat.id,
            f"📍 Адрес: <b>{address}</b>\n\n"
            "📅 <b>Шаг 4 из 6: На какую дату бронь?</b>\n\n"
            "Введите дату, на которую нужен кабинет (пойдёт в текст и в столбец <b>«на Дата»</b> таблицы).\n"
            "<i>Например: <code>15.12.2026</code></i>",
            reply_markup=keyboards.get_cancel_keyboard()
        )
        bot.answer_callback_query(call.id)
        return

    # Колбэки создания протокола собрания
    if data_str.startswith("proto:"):
        action = data_str.split(":", 1)[1]
        user = db.get_user(user_id)
        if not user or user["role"] not in PROTOCOL_ROLES:
            bot.answer_callback_query(call.id, "⛔ Доступно только Председателю и Секретарю.", show_alert=True)
            return

        if action == "cancel":
            user_states.pop(user_id, None)
            try:
                bot.delete_message(call.message.chat.id, call.message.message_id)
            except Exception:
                pass
            bot.answer_callback_query(call.id, "Отменено.")
            return

        if action == "agenda_last":
            latest = db.get_latest_meeting()
            if not latest:
                bot.answer_callback_query(call.id, "В базе нет сохранённых собраний. Введите повестку вручную.", show_alert=True)
                return

            user_states[user_id] = {
                "step": "waiting_protocol_mode",
                "data": {
                    "agenda": latest["agenda"],
                    "meeting_time": latest["meeting_time"],
                    "meeting_place": latest["meeting_place"],
                }
            }
            try:
                bot.delete_message(call.message.chat.id, call.message.message_id)
            except Exception:
                pass
            bot.send_message(
                call.message.chat.id,
                f"📋 <b>Подтянута повестка последнего собрания:</b>\n"
                f"— Время: {latest['meeting_time']}\n"
                f"— Место: {latest['meeting_place']}\n\n"
                f"{latest['agenda']}\n\n"
                "<b>Шаг 2 из 2: Как заполнить протокол?</b>",
                reply_markup=keyboards.get_protocol_mode_keyboard()
            )
            bot.answer_callback_query(call.id)
            return

        if action == "agenda_manual":
            user_states[user_id] = {"step": "waiting_protocol_agenda", "data": {}}
            try:
                bot.delete_message(call.message.chat.id, call.message.message_id)
            except Exception:
                pass
            bot.send_message(
                call.message.chat.id,
                "✏️ <b>Введите пункты повестки собрания</b> (каждый пункт с новой строки или через точку с запятой):",
                reply_markup=keyboards.get_cancel_keyboard()
            )
            bot.answer_callback_query(call.id)
            return

        if action == "mode_ai":
            state_info = user_states.get(user_id)
            if not state_info or not state_info.get("data", {}).get("agenda"):
                bot.answer_callback_query(call.id, "Сначала выберите или введите повестку.", show_alert=True)
                return
            state_data = dict(state_info["data"])
            user_states.pop(user_id, None)
            try:
                bot.delete_message(call.message.chat.id, call.message.message_id)
            except Exception:
                pass
            bot.answer_callback_query(call.id, "Генерирую протокол...")
            _finish_and_send_protocol(call.message.chat.id, user_id, state_data, transcript=None)
            return

        if action == "mode_transcript":
            state_info = user_states.get(user_id)
            if not state_info or not state_info.get("data", {}).get("agenda"):
                bot.answer_callback_query(call.id, "Сначала выберите или введите повестку.", show_alert=True)
                return
            state_info["step"] = "waiting_protocol_source"
            try:
                bot.delete_message(call.message.chat.id, call.message.message_id)
            except Exception:
                pass
            bot.send_message(
                call.message.chat.id,
                "🎙️ <b>Отправьте аудиозапись или расшифровку собрания</b>\n\n"
                "Вы можете прислать:\n"
                "• <b>Голосовое сообщение</b> или <b>аудиофайл</b> (<code>.mp3</code>, <code>.m4a</code>, <code>.ogg</code>, <code>.wav</code>) — бот сам расшифрует аудио и заполнит протокол;\n"
                "• <b>Текст расшифровки</b> сообщением или файлом <code>.txt</code> / <code>.docx</code>.",
                reply_markup=keyboards.get_cancel_keyboard()
            )
            bot.answer_callback_query(call.id)
            return

# ==========================================
# ТОЧКА ВХОДА
# ==========================================
if __name__ == "__main__":
    logger.info("Запуск Telegram-бота...")
    db.init_db()

    # Отключаем отображение команд бота в группах, настраиваем только для ЛС
    try:
        bot.delete_my_commands(scope=types.BotCommandScopeAllGroupChats())
        bot.set_my_commands(
            commands=[
                types.BotCommand("start", "Главное меню"),
                types.BotCommand("my_tasks", "Мои задачи"),
                types.BotCommand("memo", "Создать служебную записку"),
                types.BotCommand("protocol", "Протокол собрания (Председатель/Секретарь)"),
                types.BotCommand("meeting", "Назначить собрание (Руководство)"),
                types.BotCommand("all", "Отметить всех в чате (Руководство)"),
                types.BotCommand("tasks", "Список задач (Председатель)"),
                types.BotCommand("new_task", "Новая задача (Председатель)"),
                types.BotCommand("topics", "Тема в группе (Председатель)"),
                types.BotCommand("cleaning", "График уборки"),
                types.BotCommand("workplan", "План работы профбюро"),
                types.BotCommand("profile", "Мой профиль"),
                types.BotCommand("team", "Список команды"),
                types.BotCommand("help", "Справка")
            ],
            scope=types.BotCommandScopeAllPrivateChats()
        )
        logger.info("Команды бота настроены исключительно для личных диалогов.")

        # Сбрасываем кнопку меню слева от ввода сообщения на стандартное меню команд ("Меню")
        bot.set_chat_menu_button(menu_button=types.MenuButtonCommands())
        logger.info("Кнопка меню чата (Menu Button) успешно сброшена на стандартные команды.")
    except Exception as e:
        logger.warning(f"Не удалось настроить scopes/menu_button: {e}")

    # Запускаем фоновый поток контроля дедлайнов (каждые 45 сек)
    start_scheduler_thread(bot)

    logger.info("Бот успешно запущен и ожидает сообщений!")
    bot.infinity_polling(timeout=20, long_polling_timeout=20)
