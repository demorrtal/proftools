import os
import sqlite3
import json
import logging
from datetime import datetime
from config import DATABASE_PATH, ROLE_RENAME_MAP

logger = logging.getLogger(__name__)

def get_connection():
    """Создание соединения с базой данных SQLite"""
    db_dir = os.path.dirname(DATABASE_PATH)
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
    conn = sqlite3.connect(DATABASE_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    """Инициализация таблиц базы данных SQLite"""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA busy_timeout=5000;")
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                first_name TEXT NOT NULL,
                last_name TEXT NOT NULL,
                group_number TEXT,
                username TEXT,
                role TEXT NOT NULL,
                registered_at TEXT NOT NULL
            )
        """)

        # Автоматическая миграция: проверка наличия колонок group_number, patronymic, birth_date, phone
        cursor.execute("PRAGMA table_info(users)")
        columns = [row["name"] for row in cursor.fetchall()]
        if "group_number" not in columns:
            cursor.execute("ALTER TABLE users ADD COLUMN group_number TEXT")
        if "patronymic" not in columns:
            cursor.execute("ALTER TABLE users ADD COLUMN patronymic TEXT")
        if "birth_date" not in columns:
            cursor.execute("ALTER TABLE users ADD COLUMN birth_date TEXT")
        if "phone" not in columns:
            cursor.execute("ALTER TABLE users ADD COLUMN phone TEXT")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                creator_id INTEGER NOT NULL,
                creator_name TEXT NOT NULL,
                target_roles TEXT NOT NULL,
                deadline TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                reminded_5d INTEGER NOT NULL DEFAULT 0,
                reminded_3d INTEGER NOT NULL DEFAULT 0,
                reminded_1d INTEGER NOT NULL DEFAULT 0,
                reminded_overdue INTEGER NOT NULL DEFAULT 0,
                reminder_hours TEXT,
                reminded_hours TEXT,
                created_at TEXT NOT NULL
            )
        """)

        # Автоматическая миграция таблицы tasks: настраиваемые периоды напоминаний
        cursor.execute("PRAGMA table_info(tasks)")
        task_columns = [row["name"] for row in cursor.fetchall()]
        if "reminder_hours" not in task_columns:
            cursor.execute("ALTER TABLE tasks ADD COLUMN reminder_hours TEXT")
        if "reminded_hours" not in task_columns:
            cursor.execute("ALTER TABLE tasks ADD COLUMN reminded_hours TEXT")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS cleaning_schedule (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cleaning_date TEXT NOT NULL,
                comment TEXT,
                created_at TEXT NOT NULL
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS forum_topics (
                thread_id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS meetings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                meeting_date TEXT,
                meeting_time TEXT NOT NULL,
                meeting_place TEXT NOT NULL,
                agenda TEXT NOT NULL,
                creator_id INTEGER NOT NULL,
                creator_name TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)

        cursor.execute("PRAGMA table_info(meetings)")
        meeting_cols = [row["name"] for row in cursor.fetchall()]
        if "meeting_date" not in meeting_cols:
            cursor.execute("ALTER TABLE meetings ADD COLUMN meeting_date TEXT")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS calendar_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_date TEXT NOT NULL,
                event_time TEXT DEFAULT '',
                title TEXT NOT NULL,
                event_type TEXT NOT NULL DEFAULT 'event',
                location TEXT DEFAULT '',
                room_numbers TEXT DEFAULT '',
                address TEXT DEFAULT '',
                description TEXT DEFAULT '',
                creator_id INTEGER NOT NULL,
                creator_name TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)

        cursor.execute("PRAGMA table_info(calendar_events)")
        ce_cols = [row["name"] for row in cursor.fetchall()]
        if "room_numbers" not in ce_cols:
            cursor.execute("ALTER TABLE calendar_events ADD COLUMN room_numbers TEXT DEFAULT ''")
        if "address" not in ce_cols:
            cursor.execute("ALTER TABLE calendar_events ADD COLUMN address TEXT DEFAULT ''")

        # Идемпотентная миграция названий должностей в users и tasks
        for old_role, new_role in ROLE_RENAME_MAP.items():
            cursor.execute("UPDATE users SET role = ? WHERE role = ?", (new_role, old_role))

        task_rows = cursor.execute("SELECT id, target_roles FROM tasks").fetchall()
        for row in task_rows:
            raw_roles = row["target_roles"]
            if not raw_roles:
                continue
            try:
                parsed = json.loads(raw_roles)
            except (TypeError, ValueError):
                continue
            if isinstance(parsed, list):
                updated = [ROLE_RENAME_MAP.get(r, r) for r in parsed]
                if updated != parsed:
                    cursor.execute(
                        "UPDATE tasks SET target_roles = ? WHERE id = ?",
                        (json.dumps(updated, ensure_ascii=False), row["id"]),
                    )
        conn.commit()
    logger.info("База данных SQLite успешно инициализирована.")

# --- Пользователи ---

def get_user(user_id: int):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        row = cursor.fetchone()
        return dict(row) if row else None

def save_user(
    user_id: int,
    first_name: str,
    last_name: str,
    group_number: str,
    username: str | None,
    role: str,
    patronymic: str | None = None,
    birth_date: str | None = None,
    phone: str | None = None,
):
    now = datetime.now().isoformat()
    with get_connection() as conn:
        cursor = conn.cursor()
        existing = cursor.execute("SELECT patronymic, birth_date, phone FROM users WHERE user_id = ?", (user_id,)).fetchone()
        final_patr = patronymic.strip() if patronymic is not None else (existing["patronymic"] if existing else "")
        final_bd = birth_date.strip() if birth_date is not None else (existing["birth_date"] if existing else "")
        final_phone = phone.strip() if phone is not None else (existing["phone"] if existing else "")

        cursor.execute("""
            INSERT INTO users (user_id, first_name, last_name, patronymic, group_number, birth_date, phone, username, role, registered_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                first_name=excluded.first_name,
                last_name=excluded.last_name,
                patronymic=excluded.patronymic,
                group_number=excluded.group_number,
                birth_date=excluded.birth_date,
                phone=excluded.phone,
                username=excluded.username,
                role=excluded.role
        """, (user_id, first_name, last_name, final_patr, group_number, final_bd, final_phone, username, role, now))
        conn.commit()

def get_taken_roles(exclude_user_id: int | None = None) -> set[str]:
    """Получить множество уже занятых должностей"""
    with get_connection() as conn:
        cursor = conn.cursor()
        if exclude_user_id:
            cursor.execute("SELECT role FROM users WHERE user_id != ?", (exclude_user_id,))
        else:
            cursor.execute("SELECT role FROM users")
        rows = cursor.fetchall()
        return {row["role"] for row in rows}

def get_users_by_role(role: str):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM users WHERE role = ?", (role,))
        rows = cursor.fetchall()
        return [dict(row) for row in rows]

def get_users_by_roles(roles: list[str]):
    if not roles:
        return []
    placeholders = ",".join("?" for _ in roles)
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(f"SELECT * FROM users WHERE role IN ({placeholders})", roles)
        rows = cursor.fetchall()
        return [dict(row) for row in rows]

def get_all_users():
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM users ORDER BY registered_at ASC")
        rows = cursor.fetchall()
        return [dict(row) for row in rows]

def delete_user(user_id: int):
    """Удаление пользователя из базы данных (снятие с должности)"""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM users WHERE user_id = ?", (user_id,))
        conn.commit()


def update_user_patronymic(user_id: int, patronymic: str):
    """Сохранение отчества пользователя в базе данных"""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE users SET patronymic = ? WHERE user_id = ?", (patronymic.strip(), user_id))
        conn.commit()

# --- Задачи ---

DEFAULT_REMINDER_HOURS = [120, 72, 24]  # 5 дней, 3 дня, 1 день


def _hydrate_task_row(row) -> dict:
    data = dict(row)
    data["target_roles"] = json.loads(data["target_roles"])

    raw_rh = data.get("reminder_hours")
    if raw_rh is not None and str(raw_rh).strip() != "":
        try:
            rh = [int(x) for x in json.loads(raw_rh) if int(x) > 0]
            data["reminder_hours"] = sorted(set(rh), reverse=True)
        except Exception:
            data["reminder_hours"] = list(DEFAULT_REMINDER_HOURS)
    else:
        data["reminder_hours"] = list(DEFAULT_REMINDER_HOURS)

    raw_sent = data.get("reminded_hours")
    if raw_sent is not None and str(raw_sent).strip() != "":
        try:
            data["reminded_hours"] = sorted({int(x) for x in json.loads(raw_sent)})
        except Exception:
            data["reminded_hours"] = []
    else:
        sent = []
        if data.get("reminded_5d"):
            sent.append(120)
        if data.get("reminded_3d"):
            sent.append(72)
        if data.get("reminded_1d"):
            sent.append(24)
        data["reminded_hours"] = sorted(set(sent))
    return data


def create_task(
    title: str,
    creator_id: int,
    creator_name: str,
    target_roles: list[str] | str,
    deadline_iso: str,
    reminder_hours: list[int] | None = None,
) -> int:
    now = datetime.now().isoformat()
    target_json = json.dumps(target_roles, ensure_ascii=False)
    if reminder_hours is None:
        clean_hours = list(DEFAULT_REMINDER_HOURS)
    else:
        clean_hours = sorted({int(h) for h in reminder_hours if int(h) > 0}, reverse=True)
    rh_json = json.dumps(clean_hours)
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO tasks (title, creator_id, creator_name, target_roles, deadline, status, reminder_hours, reminded_hours, created_at)
            VALUES (?, ?, ?, ?, ?, 'active', ?, '[]', ?)
        """, (title, creator_id, creator_name, target_json, deadline_iso, rh_json, now))
        conn.commit()
        return cursor.lastrowid

def get_task(task_id: int):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM tasks WHERE id = ?", (task_id,))
        row = cursor.fetchone()
        if not row:
            return None
        return _hydrate_task_row(row)

def get_active_tasks():
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT * FROM tasks 
            WHERE status != 'completed' 
            ORDER BY deadline ASC
        """)
        return [_hydrate_task_row(row) for row in cursor.fetchall()]

def get_user_tasks(role: str):
    """Получить активные задачи, назначенные конкретной роли или ВСЕМ"""
    all_active = get_active_tasks()
    user_tasks = []
    for t in all_active:
        target = t["target_roles"]
        if target == "ALL" or "ALL" in target or role in target:
            user_tasks.append(t)
    return user_tasks

def get_completed_tasks(limit: int = 50):
    """Получить список выполненных задач"""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT * FROM tasks 
            WHERE status = 'completed' 
            ORDER BY id DESC LIMIT ?
        """, (limit,))
        return [_hydrate_task_row(row) for row in cursor.fetchall()]

def complete_task(task_id: int):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE tasks SET status = 'completed' WHERE id = ?", (task_id,))
        conn.commit()

def extend_task_deadline(
    task_id: int,
    new_deadline_iso: str,
    reset_reminders: dict,
    reminder_hours: list[int] | None = None,
    reminded_hours: list[int] | None = None,
):
    with get_connection() as conn:
        cursor = conn.cursor()
        if reminder_hours is not None:
            clean_rh = sorted({int(h) for h in reminder_hours if int(h) > 0}, reverse=True)
            rh_json = json.dumps(clean_rh)
            sent_json = json.dumps(sorted({int(h) for h in (reminded_hours or [])}))
            cursor.execute("""
                UPDATE tasks 
                SET deadline = ?,
                    status = 'active',
                    reminded_5d = ?,
                    reminded_3d = ?,
                    reminded_1d = ?,
                    reminded_overdue = ?,
                    reminder_hours = ?,
                    reminded_hours = ?
                WHERE id = ?
            """, (
                new_deadline_iso,
                reset_reminders.get("reminded_5d", 0),
                reset_reminders.get("reminded_3d", 0),
                reset_reminders.get("reminded_1d", 0),
                reset_reminders.get("reminded_overdue", 0),
                rh_json,
                sent_json,
                task_id
            ))
        else:
            sent_json = json.dumps(sorted({int(h) for h in (reminded_hours or [])}))
            cursor.execute("""
                UPDATE tasks 
                SET deadline = ?,
                    status = 'active',
                    reminded_5d = ?,
                    reminded_3d = ?,
                    reminded_1d = ?,
                    reminded_overdue = ?,
                    reminded_hours = ?
                WHERE id = ?
            """, (
                new_deadline_iso,
                reset_reminders.get("reminded_5d", 0),
                reset_reminders.get("reminded_3d", 0),
                reset_reminders.get("reminded_1d", 0),
                reset_reminders.get("reminded_overdue", 0),
                sent_json,
                task_id
            ))
        conn.commit()

def update_task_reminders(
    task_id: int,
    reminded_5d: int,
    reminded_3d: int,
    reminded_1d: int,
    reminded_overdue: int,
    status: str = None,
    reminded_hours: list[int] | None = None,
):
    sent_json = json.dumps(sorted({int(h) for h in (reminded_hours or [])})) if reminded_hours is not None else None
    with get_connection() as conn:
        cursor = conn.cursor()
        if status and sent_json is not None:
            cursor.execute("""
                UPDATE tasks 
                SET reminded_5d = ?, reminded_3d = ?, reminded_1d = ?, reminded_overdue = ?, status = ?, reminded_hours = ?
                WHERE id = ?
            """, (reminded_5d, reminded_3d, reminded_1d, reminded_overdue, status, sent_json, task_id))
        elif status:
            cursor.execute("""
                UPDATE tasks 
                SET reminded_5d = ?, reminded_3d = ?, reminded_1d = ?, reminded_overdue = ?, status = ?
                WHERE id = ?
            """, (reminded_5d, reminded_3d, reminded_1d, reminded_overdue, status, task_id))
        elif sent_json is not None:
            cursor.execute("""
                UPDATE tasks 
                SET reminded_5d = ?, reminded_3d = ?, reminded_1d = ?, reminded_overdue = ?, reminded_hours = ?
                WHERE id = ?
            """, (reminded_5d, reminded_3d, reminded_1d, reminded_overdue, sent_json, task_id))
        else:
            cursor.execute("""
                UPDATE tasks 
                SET reminded_5d = ?, reminded_3d = ?, reminded_1d = ?, reminded_overdue = ?
                WHERE id = ?
            """, (reminded_5d, reminded_3d, reminded_1d, reminded_overdue, task_id))
        conn.commit()

# --- Настройки ---

def set_setting(key: str, value: str):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """, (key, value))
        conn.commit()

def get_setting(key: str, default: str | None = None):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = cursor.fetchone()
        return row[0] if row else default

# --- График уборки кабинета ---

def add_cleaning_date(cleaning_date: str, comment: str = "") -> int:
    """Добавить дату уборки в график"""
    now = datetime.now().isoformat()
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO cleaning_schedule (cleaning_date, comment, created_at)
            VALUES (?, ?, ?)
        """, (cleaning_date, comment, now))
        conn.commit()
        return cursor.lastrowid

def get_cleaning_schedule():
    """Получить все запланированные даты уборки"""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM cleaning_schedule ORDER BY id ASC")
        rows = cursor.fetchall()
        return [dict(row) for row in rows]

def delete_cleaning_date(schedule_id: int):
    """Удалить дату уборки из графика"""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM cleaning_schedule WHERE id = ?", (schedule_id,))
        conn.commit()

# --- Темы (топики) супергруппы для задач ВСЕ ---

def save_forum_topic(thread_id: int, title: str, chat_id: str):
    """Сохранить или обновить тему форума"""
    now = datetime.now().isoformat()
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO forum_topics (thread_id, title, chat_id, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(thread_id) DO UPDATE SET title = excluded.title, chat_id = excluded.chat_id
        """, (thread_id, title, str(chat_id), now))
        conn.commit()

def get_forum_topics():
    """Получить список всех зарегистрированных тем"""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM forum_topics ORDER BY created_at ASC")
        rows = cursor.fetchall()
        return [dict(row) for row in rows]

def get_forum_topic(thread_id: int):
    """Получить информацию о конкретной теме"""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM forum_topics WHERE thread_id = ?", (thread_id,))
        row = cursor.fetchone()
        return dict(row) if row else None

def delete_forum_topic(thread_id: int):
    """Удалить тему из списка"""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM forum_topics WHERE thread_id = ?", (thread_id,))
        conn.commit()

# --- Собрания профбюро (для подтягивания повестки в протокол и отображения в календаре) ---

def save_meeting(
    meeting_time: str,
    meeting_place: str,
    agenda: str,
    creator_id: int,
    creator_name: str,
    meeting_date: str | None = None,
) -> int:
    """Сохранить назначенное собрание и его повестку в базу"""
    now = datetime.now().isoformat()
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO meetings (meeting_date, meeting_time, meeting_place, agenda, creator_id, creator_name, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (meeting_date or "", meeting_time, meeting_place, agenda, creator_id, creator_name, now))
        conn.commit()
        return cursor.lastrowid

def get_latest_meeting():
    """Получить последнее назначенное собрание (для подтягивания повестки в протокол)"""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM meetings ORDER BY id DESC LIMIT 1")
        row = cursor.fetchone()
        return dict(row) if row else None


def get_recent_meetings(limit: int = 50):
    """Получить назначенные собрания"""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM meetings ORDER BY id DESC LIMIT ?", (limit,))
        rows = cursor.fetchall()
        return [dict(row) for row in rows]


def delete_meeting(meeting_id: int):
    """Удалить собрание из базы"""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM meetings WHERE id = ?", (meeting_id,))
        conn.commit()


# --- Календарь событий (ручные события и авто-брони из служебных записок) ---

def add_calendar_event(
    event_date: str,
    title: str,
    event_type: str = "event",
    event_time: str = "",
    location: str = "",
    room_numbers: str = "",
    address: str = "",
    description: str = "",
    creator_id: int = 0,
    creator_name: str = "",
) -> int:
    now = datetime.now().isoformat()
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO calendar_events (event_date, event_time, title, event_type, location, room_numbers, address, description, creator_id, creator_name, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (event_date, event_time, title, event_type, location, room_numbers, address, description, creator_id, creator_name, now))
        conn.commit()
        return cursor.lastrowid


def get_bookings_by_date(event_date: str):
    """Получить все брони кабинетов на указанную дату (YYYY-MM-DD)"""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT * FROM calendar_events
            WHERE event_date = ? AND event_type = 'booking'
            ORDER BY id ASC
        """, (event_date,))
        return [dict(r) for r in cursor.fetchall()]


def get_calendar_events_in_range(start_date: str | None = None, end_date: str | None = None):
    with get_connection() as conn:
        cursor = conn.cursor()
        if start_date and end_date:
            cursor.execute("""
                SELECT * FROM calendar_events
                WHERE event_date >= ? AND event_date <= ?
                ORDER BY event_date ASC, event_time ASC, id ASC
            """, (start_date, end_date))
        else:
            cursor.execute("SELECT * FROM calendar_events ORDER BY event_date ASC, event_time ASC, id ASC")
        return [dict(r) for r in cursor.fetchall()]


def get_calendar_event(event_id: int):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM calendar_events WHERE id = ?", (event_id,))
        row = cursor.fetchone()
        return dict(row) if row else None


def delete_calendar_event(event_id: int):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM calendar_events WHERE id = ?", (event_id,))
        conn.commit()
