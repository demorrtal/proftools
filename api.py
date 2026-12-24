import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import time
from calendar import monthrange
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, quote

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from config import (
    ADMIN_ROLES,
    BOT_TOKEN,
    CLEANING_ROLES,
    GENERAL_CHAT_ID,
    LEADERSHIP_ROLES,
    PROTOCOL_ROLES,
    ROLES,
    WEBAPP_VERSION,
    WORKPLAN_URL,
)
import database as db
import memos
import protocols
from bot import bot, format_agenda_list, notify_memo_recipients
from scheduler import format_reminder_period, send_notification

logger = logging.getLogger("webapp_api")

app = FastAPI(title="ПРОФ.ИСПО Mini App API", version="2.0.0")

# Разрешаем CORS (в том числе с GitHub Pages https://demorrtal.github.io)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)


@app.middleware("http")
async def disable_static_cache(request: Request, call_next):
    resp = await call_next(request)
    p = request.url.path
    if p == "/" or p.endswith((".html", ".css", ".js", ".json")):
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        resp.headers["Pragma"] = "no-cache"
    return resp

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DOCS_DIR = os.path.join(BASE_DIR, "docs")

# Кэш имени бота
_cached_bot_username: str | None = None

# Временный кэш сгенерированных .docx файлов для скачивания из Mini App
# {token: {"user_id": int, "filename": str, "bytes": bytes, "ts": float}}
_doc_cache: dict[str, dict] = {}
DOC_CACHE_TTL_SEC = 1800
DOC_CACHE_MAX_ITEMS = 30


def _get_bot_username() -> str:
    global _cached_bot_username
    if _cached_bot_username is None:
        try:
            _cached_bot_username = bot.get_me().username or ""
        except Exception:
            _cached_bot_username = ""
    return _cached_bot_username


def _store_temp_doc(user_id: int, filename: str, doc_bytes: bytes) -> str:
    now = time.time()
    expired = [k for k, v in _doc_cache.items() if now - v["ts"] > DOC_CACHE_TTL_SEC]
    for k in expired:
        _doc_cache.pop(k, None)
    if len(_doc_cache) >= DOC_CACHE_MAX_ITEMS:
        oldest_key = min(_doc_cache.keys(), key=lambda k: _doc_cache[k]["ts"])
        _doc_cache.pop(oldest_key, None)
    token = secrets.token_urlsafe(18)
    _doc_cache[token] = {
        "user_id": user_id,
        "filename": filename,
        "bytes": doc_bytes,
        "ts": now,
    }
    return token


# ==========================================
# АУТЕНТИФИКАЦИЯ TELEGRAM WEBAPP (initData)
# ==========================================

def validate_telegram_init_data(init_data: str) -> dict:
    """Проверяет криптографическую подпись Telegram WebApp initData (HMAC-SHA256)."""
    if not init_data:
        raise HTTPException(
            status_code=401,
            detail="Откройте приложение через Telegram-бота (отсутствует initData).",
        )
    if not BOT_TOKEN:
        raise HTTPException(status_code=500, detail="BOT_TOKEN не настроен на сервере.")

    parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = parsed.pop("hash", None)
    if not received_hash:
        raise HTTPException(status_code=401, detail="Некорректная подпись Telegram (нет hash).")

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected_hash, received_hash):
        raise HTTPException(status_code=401, detail="Ошибка проверки подписи Telegram initData.")

    # Проверка свежести сессии (до 24 часов)
    auth_date_str = parsed.get("auth_date", "0")
    try:
        auth_date = int(auth_date_str)
    except ValueError:
        auth_date = 0
    if auth_date and (time.time() - auth_date) > 86400:
        raise HTTPException(status_code=401, detail="Сессия Telegram устарела. Закройте и откройте приложение заново.")

    user_raw = parsed.get("user")
    if not user_raw:
        raise HTTPException(status_code=401, detail="В initData отсутствуют данные пользователя Telegram.")

    try:
        tg_user = json.loads(user_raw)
    except Exception:
        raise HTTPException(status_code=401, detail="Не удалось разобрать данные пользователя Telegram.")

    if not tg_user.get("id"):
        raise HTTPException(status_code=401, detail="Некорректный ID пользователя Telegram.")
    return tg_user


def get_tg_user(
    x_telegram_init_data: str | None = Header(default=None, alias="X-Telegram-Init-Data"),
) -> dict:
    return validate_telegram_init_data(x_telegram_init_data or "")


def _require_registered(tg_user: dict) -> dict:
    user = db.get_user(int(tg_user["id"]))
    if not user:
        raise HTTPException(status_code=403, detail="Сначала завершите регистрацию в профиле.")
    return user


def _require_roles(tg_user: dict, allowed_roles: list[str], error_msg: str) -> dict:
    user = _require_registered(tg_user)
    if user["role"] not in allowed_roles:
        raise HTTPException(status_code=403, detail=error_msg)
    return user


def _parse_deadline_any(raw: str) -> datetime:
    text = (raw or "").strip()
    if not text:
        raise ValueError("Пустой дедлайн")
    # ISO форматы (включая datetime-local: YYYY-MM-DDTHH:MM)
    try:
        return datetime.fromisoformat(text.replace("Z", ""))
    except ValueError:
        pass
    for fmt, date_only in [
        ("%d.%m.%Y %H:%M", False),
        ("%d.%m.%Y %H.%M", False),
        ("%d.%m.%Y", True),
        ("%Y-%m-%d %H:%M", False),
        ("%Y-%m-%d", True),
    ]:
        try:
            dt = datetime.strptime(text, fmt)
            if date_only:
                dt = dt.replace(hour=23, minute=59, second=0)
            return dt
        except ValueError:
            continue
    raise ValueError("Неверный формат даты и времени")


# ==========================================
# PYDANTIC МОДЕЛИ
# ==========================================

class RegisterRequest(BaseModel):
    first_name: str
    last_name: str
    patronymic: str = ""
    group_number: str = ""
    birth_date: str = ""
    phone: str = ""
    role: str


class CreateTaskRequest(BaseModel):
    title: str
    target_roles: list[str] | str
    deadline: str
    reminder_hours: list[int] | None = None


class ExtendDeadlineRequest(BaseModel):
    new_deadline: str
    reminder_hours: list[int] | None = None


class CleaningDateRequest(BaseModel):
    cleaning_date: str
    comment: str = ""


class RemoveMemberRequest(BaseModel):
    target_user_id: int


class SetActiveTopicRequest(BaseModel):
    thread_id: str | int | None = None


class CreateMeetingRequest(BaseModel):
    meeting_date: str = ""
    meeting_time: str
    meeting_place: str
    agenda: str


class CreateCalendarEventRequest(BaseModel):
    event_date: str
    event_time: str = ""
    title: str
    location: str = ""
    description: str = ""


class EmptyMemoRequest(BaseModel):
    purpose: str
    target_date: str = ""
    body_text: str


class RoomMemoRequest(BaseModel):
    title: str
    event_name: str = ""
    fio_full: str = ""
    patronymic: str = ""
    room: str
    address: str
    target_date: str
    time_range: str
    purpose: str


class ProtocolVoteModel(BaseModel):
    enabled: bool = True
    question: str = ""
    votes_for: int = 0
    votes_against: int = 0
    votes_abstained: int = 0


class ProtocolItemModel(BaseModel):
    agenda_title: str
    speaker: str = ""
    body: str = ""
    vote: ProtocolVoteModel | None = None


class ProtocolManualRequest(BaseModel):
    protocol_number: str = ""
    meeting_date: str = ""
    present_user_ids: list[int] | None = None
    extra_attendees: list[str] = []
    items: list[ProtocolItemModel]
    closing_votes: ProtocolVoteModel | None = None


class ProtocolAgendaAiRequest(BaseModel):
    action: str = "generate"
    protocol_number: str = ""
    meeting_date: str = ""
    present_user_ids: list[int] | None = None
    extra_attendees: list[str] = []
    agenda: str


# ==========================================
# HEALTH & ПРОФИЛЬ
# ==========================================

@app.get("/api/health")
def health_check():
    return {
        "ok": True,
        "service": "proftools-miniapp",
        "ui_version": WEBAPP_VERSION,
        "time": datetime.now().isoformat(),
    }


@app.get("/api/me")
def get_me(tg_user: dict = Depends(get_tg_user)):
    uid = int(tg_user["id"])
    user = db.get_user(uid)
    taken_roles = list(db.get_taken_roles(exclude_user_id=uid if user else None))
    bot_username = _get_bot_username()

    if not user:
        return {
            "registered": False,
            "ui_version": WEBAPP_VERSION,
            "tg_user": {
                "id": uid,
                "first_name": tg_user.get("first_name", ""),
                "last_name": tg_user.get("last_name", ""),
                "username": tg_user.get("username", ""),
            },
            "roles": ROLES,
            "taken_roles": taken_roles,
            "permissions": {
                "is_admin": False,
                "can_clean": False,
                "can_lead": False,
                "can_protocol": False,
            },
            "workplan_url": WORKPLAN_URL,
            "bot_username": bot_username,
        }

    role = user["role"]
    return {
        "registered": True,
        "ui_version": WEBAPP_VERSION,
        "user": user,
        "roles": ROLES,
        "taken_roles": taken_roles,
        "permissions": {
            "is_admin": role in ADMIN_ROLES,
            "can_clean": role in CLEANING_ROLES,
            "can_lead": role in LEADERSHIP_ROLES,
            "can_protocol": role in PROTOCOL_ROLES,
        },
        "workplan_url": WORKPLAN_URL,
        "bot_username": bot_username,
    }


@app.post("/api/register")
def register_or_update_profile(data: RegisterRequest, tg_user: dict = Depends(get_tg_user)):
    uid = int(tg_user["id"])
    first_name = data.first_name.strip()
    last_name = data.last_name.strip()
    patronymic = data.patronymic.strip()
    group_number = data.group_number.strip()
    birth_date = data.birth_date.strip()
    phone = data.phone.strip().lstrip("'")
    role = data.role.strip()

    if len(first_name) < 2 or len(first_name) > 40:
        raise HTTPException(status_code=400, detail="Имя должно содержать от 2 до 40 символов.")
    if len(last_name) < 2 or len(last_name) > 40:
        raise HTTPException(status_code=400, detail="Фамилия должна содержать от 2 до 40 символов.")
    if len(patronymic) < 2 or len(patronymic) > 40:
        raise HTTPException(status_code=400, detail="Укажите отчество (от 2 до 40 символов).")
    if len(group_number) < 1 or len(group_number) > 30:
        raise HTTPException(status_code=400, detail="Укажите номер учебной группы (от 1 до 30 символов).")
    if len(birth_date) < 6 or len(birth_date) > 20:
        raise HTTPException(status_code=400, detail="Укажите дату рождения (например: 09.10.2007).")
    if len(phone) < 7 or len(phone) > 25:
        raise HTTPException(status_code=400, detail="Укажите корректный номер телефона (например: +7(911)846-88-17).")
    if role not in ROLES:
        raise HTTPException(status_code=400, detail="Выбрана некорректная должность.")

    taken = db.get_taken_roles(exclude_user_id=uid)
    if role in taken:
        raise HTTPException(status_code=400, detail=f"Должность «{role}» уже занята другим участником.")

    db.save_user(
        user_id=uid,
        first_name=first_name,
        last_name=last_name,
        patronymic=patronymic,
        group_number=group_number,
        birth_date=birth_date,
        phone=phone,
        username=tg_user.get("username"),
        role=role,
    )
    return {"ok": True, "user": db.get_user(uid)}


# ==========================================
# ЗАДАЧИ
# ==========================================

@app.get("/api/tasks")
def get_tasks(
    filter_type: str = Query("my"),
    tg_user: dict = Depends(get_tg_user),
):
    user = _require_registered(tg_user)
    is_admin = user["role"] in ADMIN_ROLES

    if filter_type == "completed":
        if not is_admin:
            raise HTTPException(status_code=403, detail="Архив выполненных задач доступен только Председателю.")
        tasks = db.get_completed_tasks(limit=100)
    elif filter_type == "active":
        if not is_admin:
            tasks = db.get_user_tasks(user["role"])
        else:
            tasks = db.get_active_tasks()
    else:
        tasks = db.get_user_tasks(user["role"])

    now = datetime.now()
    formatted = []
    for t in tasks:
        item = dict(t)
        try:
            dl_dt = datetime.fromisoformat(item["deadline"])
            item["formatted_deadline"] = dl_dt.strftime("%d.%m.%Y в %H:%M")
            item["deadline_input"] = dl_dt.strftime("%Y-%m-%dT%H:%M")
            if item.get("status") == "completed":
                item["badge_type"] = "completed"
                item["badge_text"] = "Выполнено"
            elif dl_dt < now:
                item["badge_type"] = "overdue"
                item["badge_text"] = "Просрочено"
            else:
                diff = dl_dt - now
                if diff.days == 0:
                    hours = max(1, diff.seconds // 3600)
                    item["badge_type"] = "urgent"
                    item["badge_text"] = f"Осталось {hours} ч"
                elif diff.days <= 3:
                    item["badge_type"] = "soon"
                    item["badge_text"] = f"Осталось {diff.days} д"
                else:
                    item["badge_type"] = "active"
                    item["badge_text"] = f"Осталось {diff.days} д"
        except Exception:
            item["formatted_deadline"] = item["deadline"]
            item["deadline_input"] = ""
            item["badge_type"] = item.get("status", "active")
            item["badge_text"] = "В работе"

        target = item["target_roles"]
        if isinstance(target, list):
            item["target_roles_display"] = "ВСЕ" if ("ALL" in target) else ", ".join(target)
        else:
            item["target_roles_display"] = "ВСЕ" if target == "ALL" else str(target)

        rh = item.get("reminder_hours") or []
        item["reminders_display"] = ", ".join(format_reminder_period(h) for h in rh) if rh else "без напоминаний"
        formatted.append(item)

    return {"tasks": formatted, "is_admin": is_admin}


@app.post("/api/tasks")
def create_task(data: CreateTaskRequest, tg_user: dict = Depends(get_tg_user)):
    creator = _require_roles(tg_user, ADMIN_ROLES, "Добавлять задачи может только Председатель.")

    title = data.title.strip()
    if len(title) < 3:
        raise HTTPException(status_code=400, detail="Описание задачи слишком короткое.")

    roles_val = data.target_roles
    if isinstance(roles_val, str):
        roles_val = [roles_val]
    if not roles_val:
        raise HTTPException(status_code=400, detail="Выберите хотя бы одну должность или «ВСЕ».")

    try:
        dt = _parse_deadline_any(data.deadline)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if dt <= datetime.now():
        raise HTTPException(status_code=400, detail="Дедлайн не может быть в прошлом.")

    deadline_iso = dt.strftime("%Y-%m-%d %H:%M:%S")
    deadline_display = dt.strftime("%d.%m.%Y в %H:%M")
    creator_name = f"{creator['first_name']} {creator['last_name']}"
    creator_role = creator["role"]

    clean_reminders = (
        sorted({int(h) for h in data.reminder_hours if int(h) > 0}, reverse=True)
        if data.reminder_hours is not None
        else list(db.DEFAULT_REMINDER_HOURS)
    )

    task_id = db.create_task(
        title=title,
        creator_id=int(tg_user["id"]),
        creator_name=f"{creator_name} ({creator_role})",
        target_roles=roles_val,
        deadline_iso=deadline_iso,
        reminder_hours=clean_reminders,
    )

    is_all = "ALL" in roles_val
    target_display = "ВСЕ" if is_all else ", ".join(roles_val)
    rem_display = ", ".join(format_reminder_period(h) for h in clean_reminders) if clean_reminders else "без напоминаний"

    notify_msg = (
        f"🟩 <b>НОВАЯ ЗАДАЧА</b>\n\n"
        f"{title}\n\n"
        f"🟢 <b>Кому:</b> {target_display}\n"
        f"🟢 <b>Дедлайн:</b> {deadline_display}\n"
        f"🟢 <b>Напоминания:</b> {rem_display}\n"
        f"🟢 <b>Поставил:</b> {creator_name} ({creator_role})"
    )
    send_notification(bot, roles_val, notify_msg)

    return {"ok": True, "task_id": task_id}


@app.post("/api/tasks/{task_id}/complete")
def complete_task(task_id: int, tg_user: dict = Depends(get_tg_user)):
    _require_roles(tg_user, ADMIN_ROLES, "Закрывать задачи может только Председатель.")
    task = db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Задача не найдена.")

    db.complete_task(task_id)
    done_msg = (
        f"🟩 <b>ЗАДАЧА ВЫПОЛНЕНА</b>\n\n"
        f"🟢 {task['title']}\n\n"
        f"Председатель отметил задачу как успешно закрытую."
    )
    send_notification(bot, task["target_roles"], done_msg)
    return {"ok": True}


@app.post("/api/tasks/{task_id}/extend")
def extend_task(task_id: int, data: ExtendDeadlineRequest, tg_user: dict = Depends(get_tg_user)):
    admin = _require_roles(tg_user, ADMIN_ROLES, "Продлевать дедлайны может только Председатель.")
    task = db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Задача не найдена.")

    try:
        new_dt = _parse_deadline_any(data.new_deadline)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    now = datetime.now()
    if new_dt <= now:
        raise HTTPException(status_code=400, detail="Новый дедлайн должен быть в будущем.")

    delta = new_dt - now
    effective_rh = (
        sorted({int(h) for h in data.reminder_hours if int(h) > 0}, reverse=True)
        if data.reminder_hours is not None
        else (task.get("reminder_hours") or list(db.DEFAULT_REMINDER_HOURS))
    )
    already_passed = [h for h in effective_rh if delta <= timedelta(hours=h)]
    reset_flags = {
        "reminded_overdue": 0,
        "reminded_1d": 1 if delta <= timedelta(days=1) else 0,
        "reminded_3d": 1 if delta <= timedelta(days=3) else 0,
        "reminded_5d": 1 if delta <= timedelta(days=5) else 0,
    }
    new_deadline_iso = dt_iso = new_dt.strftime("%Y-%m-%d %H:%M:%S")
    new_deadline_display = new_dt.strftime("%d.%m.%Y в %H:%M")

    db.extend_task_deadline(
        task_id,
        new_deadline_iso,
        reset_flags,
        reminder_hours=effective_rh,
        reminded_hours=already_passed,
    )

    extend_msg = (
        f"🟩 <b>ПРОДЛЕНИЕ ДЕДЛАЙНА ПО ЗАДАЧЕ #{task_id}</b>\n\n"
        f"🟢 <b>Задача:</b> {task['title']}\n"
        f"🟢 <b>Новый дедлайн:</b> {new_deadline_display}\n"
        f"🟢 <b>Продлил:</b> {admin['first_name']} {admin['last_name']} ({admin['role']})"
    )
    send_notification(bot, task["target_roles"], extend_msg)
    return {"ok": True, "formatted_deadline": new_deadline_display}


# ==========================================
# СОБРАНИЯ И КАЛЕНДАРЬ СОБЫТИЙ
# ==========================================

def _extract_iso_date(raw: str | None, fallback_year: int | None = None) -> str | None:
    """Извлекает дату YYYY-MM-DD из строк вида '2026-12-25', '25.12.2026', '25.12.26', '25.12'."""
    text = (raw or "").strip()
    if not text:
        return None
    m_iso = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    if m_iso:
        try:
            dt = datetime(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            pass
    m_ru = re.search(r"(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?", text)
    if m_ru:
        day, mon = int(m_ru.group(1)), int(m_ru.group(2))
        yr_raw = m_ru.group(3)
        if yr_raw:
            yr = int(yr_raw)
            if yr < 100:
                yr += 2000
        else:
            yr = fallback_year or datetime.now().year
        try:
            dt = datetime(yr, mon, day)
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def _format_ru_date(iso_date: str) -> str:
    try:
        return datetime.strptime(iso_date, "%Y-%m-%d").strftime("%d.%m.%Y")
    except ValueError:
        return iso_date


@app.get("/api/calendar")
def get_calendar_month(
    year: int = Query(default=0),
    month: int = Query(default=0),
    tg_user: dict = Depends(get_tg_user),
):
    user = _require_registered(tg_user)
    uid = int(tg_user["id"])
    role = user["role"]
    is_admin = role in ADMIN_ROLES
    can_lead = role in LEADERSHIP_ROLES
    can_clean = role in CLEANING_ROLES

    now = datetime.now()
    y = year if 2020 <= year <= 2100 else now.year
    m = month if 1 <= month <= 12 else now.month
    last_day = monthrange(y, m)[1]
    start_iso = f"{y:04d}-{m:02d}-01"
    end_iso = f"{y:04d}-{m:02d}-{last_day:02d}"

    events = []

    # 1. События из calendar_events (ручные и авто-брони из служебок)
    for ev in db.get_calendar_events_in_range(start_iso, end_iso):
        ev_type = ev.get("event_type") or "event"
        type_label = "Бронь кабинета" if ev_type == "booking" else "Событие"
        events.append({
            "uid": f"ce:{ev['id']}",
            "source_id": ev["id"],
            "source": "calendar_event",
            "date": ev["event_date"],
            "time": ev.get("event_time") or "",
            "title": ev["title"],
            "type": ev_type,
            "type_label": type_label,
            "location": ev.get("location") or "",
            "description": ev.get("description") or "",
            "creator_name": ev.get("creator_name") or "",
            "can_delete": is_admin or int(ev.get("creator_id") or 0) == uid,
        })

    # 2. Собрания профбюро
    for mt in db.get_recent_meetings(limit=200):
        mt_date = _extract_iso_date(mt.get("meeting_date") or mt.get("meeting_time"))
        if not mt_date:
            mt_date = _extract_iso_date(mt.get("created_at"))
        if mt_date and start_iso <= mt_date <= end_iso:
            events.append({
                "uid": f"mt:{mt['id']}",
                "source_id": mt["id"],
                "source": "meeting",
                "date": mt_date,
                "time": mt.get("meeting_time") or "",
                "title": "Собрание профбюро",
                "type": "meeting",
                "type_label": "Собрание",
                "location": mt.get("meeting_place") or "",
                "description": mt.get("agenda") or "",
                "creator_name": mt.get("creator_name") or "",
                "can_delete": can_lead,
            })

    # 3. График уборки
    for cl in db.get_cleaning_schedule():
        fallback_yr = None
        if cl.get("created_at"):
            try:
                fallback_yr = int(str(cl["created_at"])[:4])
            except ValueError:
                pass
        cl_date = _extract_iso_date(cl.get("cleaning_date"), fallback_year=fallback_yr)
        if cl_date and start_iso <= cl_date <= end_iso:
            events.append({
                "uid": f"cl:{cl['id']}",
                "source_id": cl["id"],
                "source": "cleaning",
                "date": cl_date,
                "time": "",
                "title": cl.get("comment") or "Уборка кабинета",
                "type": "cleaning",
                "type_label": "Уборка",
                "location": "Кабинет ПРОФ.ИСПО",
                "description": f"Запланированная дата: {cl.get('cleaning_date')}",
                "creator_name": "",
                "can_delete": can_clean,
            })

    events.sort(key=lambda e: (e["date"], e["time"] or "99:99", e["uid"]))
    return {
        "year": y,
        "month": m,
        "today": now.strftime("%Y-%m-%d"),
        "events": events,
    }


@app.post("/api/calendar/events")
def create_calendar_event(data: CreateCalendarEventRequest, tg_user: dict = Depends(get_tg_user)):
    user = _require_registered(tg_user)
    uid = int(tg_user["id"])

    iso_date = _extract_iso_date(data.event_date)
    if not iso_date:
        raise HTTPException(status_code=400, detail="Укажите корректную дату события.")
    title = data.title.strip()
    if len(title) < 2:
        raise HTTPException(status_code=400, detail="Укажите название события (от 2 символов).")

    creator_name = f"{user['first_name']} {user['last_name']} ({user['role']})"
    eid = db.add_calendar_event(
        event_date=iso_date,
        event_time=data.event_time.strip(),
        title=title,
        event_type="event",
        location=data.location.strip(),
        description=data.description.strip(),
        creator_id=uid,
        creator_name=creator_name,
    )
    return {"ok": True, "id": eid, "date": iso_date}


@app.delete("/api/calendar/events/{event_id}")
def delete_calendar_event_endpoint(event_id: int, tg_user: dict = Depends(get_tg_user)):
    user = _require_registered(tg_user)
    uid = int(tg_user["id"])
    ev = db.get_calendar_event(event_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Событие не найдено.")
    if user["role"] not in ADMIN_ROLES and int(ev.get("creator_id") or 0) != uid:
        raise HTTPException(status_code=403, detail="Удалить событие может его автор или Председатель.")
    db.delete_calendar_event(event_id)
    return {"ok": True}


@app.get("/api/meetings")
def get_meetings(tg_user: dict = Depends(get_tg_user)):
    _require_registered(tg_user)
    meetings = db.get_recent_meetings(limit=20)
    return {"meetings": meetings, "latest": meetings[0] if meetings else None}


@app.post("/api/meetings")
def create_meeting(data: CreateMeetingRequest, tg_user: dict = Depends(get_tg_user)):
    creator = _require_roles(
        tg_user,
        LEADERSHIP_ROLES,
        "Назначать собрания могут только Председатель и 1-й заместитель.",
    )
    meeting_date_iso = _extract_iso_date(data.meeting_date) or _extract_iso_date(data.meeting_time) or datetime.now().strftime("%Y-%m-%d")
    meeting_time_raw = data.meeting_time.strip()
    meeting_place = data.meeting_place.strip()
    agenda_raw = data.agenda.strip()

    if len(meeting_time_raw) < 2:
        raise HTTPException(status_code=400, detail="Укажите время собрания.")
    if len(meeting_place) < 2:
        raise HTTPException(status_code=400, detail="Укажите место проведения.")
    if len(agenda_raw) < 2:
        raise HTTPException(status_code=400, detail="Укажите повестку дня.")

    date_ru = _format_ru_date(meeting_date_iso)
    display_time = meeting_time_raw if date_ru in meeting_time_raw else f"{date_ru}, {meeting_time_raw}"

    agenda_list = format_agenda_list(agenda_raw)
    creator_name = f"{creator['first_name']} {creator['last_name']}"
    creator_role = creator["role"]

    meeting_id = db.save_meeting(
        meeting_date=meeting_date_iso,
        meeting_time=display_time,
        meeting_place=meeting_place,
        agenda=agenda_list,
        creator_id=int(tg_user["id"]),
        creator_name=f"{creator_name} ({creator_role})",
    )

    meeting_msg = (
        "🟩 <b>ОБЩЕЕ СОБРАНИЕ КОМАНДЫ</b>\n\n"
        f"🟢 <b>Дата и время:</b> {display_time}\n"
        f"🟢 <b>Место:</b> {meeting_place}\n\n"
        "<b>Повестка дня:</b>\n"
        f"{agenda_list}\n\n"
        f"🟢 <b>Организатор:</b> {creator_name} ({creator_role})"
    )
    send_notification(bot, "ALL", meeting_msg)

    return {
        "ok": True,
        "meeting_id": meeting_id,
        "meeting_date": meeting_date_iso,
        "agenda": agenda_list,
    }


@app.delete("/api/meetings/{meeting_id}")
def delete_meeting_endpoint(meeting_id: int, tg_user: dict = Depends(get_tg_user)):
    _require_roles(
        tg_user,
        LEADERSHIP_ROLES,
        "Удалять собрания могут только Председатель и 1-й заместитель.",
    )
    db.delete_meeting(meeting_id)
    return {"ok": True}


# ==========================================
# СЛУЖЕБНЫЕ ЗАПИСКИ И ПРОВЕРКА БРОНИ КАБИНЕТОВ
# ==========================================

def _extract_room_tokens(raw_rooms: str) -> list[str]:
    """Извлекает нормализованные номера кабинетов из строк вида '255', '110, 255', 'ауд. 110 и 255'."""
    text = (raw_rooms or "").strip().lower()
    if not text:
        return []
    # Убираем типовые слова и адрес в скобках, если пришло из location вида 'Каб. 255 (пр. Энгельса, 23)'
    text = re.sub(r"\([^)]*\)", "", text)
    text = re.sub(r"\b(каб\.?|кабинет|ауд\.?|аудитория|аудитории|№)\b", " ", text)
    parts = re.split(r"[,;/]+|\s+и\s+", text)
    tokens = []
    for p in parts:
        cleaned = re.sub(r"[^0-9a-zа-яё\-]", "", p.strip())
        if cleaned and cleaned not in tokens:
            tokens.append(cleaned)
    return tokens


def _normalize_address(addr: str) -> str:
    """Нормализует адрес корпуса для сравнения ('пр. Энгельса, 23' -> 'энгельса23')."""
    text = (addr or "").strip().lower()
    if not text:
        return ""
    text = re.sub(r"\b(пр\.?|проспект|ул\.?|улица|д\.?|дом|корп\.?|корпус)\b", "", text)
    return re.sub(r"[^0-9a-zа-яё]", "", text)


def _find_room_booking_conflict(iso_date: str, raw_rooms: str, raw_address: str = "") -> dict | None:
    """Проверяет, занят ли хотя бы один из указанных кабинетов на эту дату (с учётом корпуса)."""
    if not iso_date:
        return None
    req_rooms = set(_extract_room_tokens(raw_rooms))
    if not req_rooms:
        return None
    req_addr_norm = _normalize_address(raw_address)

    existing = db.get_bookings_by_date(iso_date)
    for b in existing:
        b_rooms_raw = b.get("room_numbers") or b.get("location") or ""
        b_rooms = set(_extract_room_tokens(b_rooms_raw))
        overlap = sorted(req_rooms & b_rooms)
        if not overlap:
            continue

        # Проверяем адрес корпуса: если оба адреса заданы и это точно разные корпуса — конфликта нет
        b_addr_raw = b.get("address") or ""
        if not b_addr_raw and "(" in (b.get("location") or ""):
            m_addr = re.search(r"\(([^)]+)\)", b.get("location") or "")
            if m_addr:
                b_addr_raw = m_addr.group(1)
        b_addr_norm = _normalize_address(b_addr_raw)
        if req_addr_norm and b_addr_norm and req_addr_norm != b_addr_norm:
            continue

        room_list_str = ", ".join(overlap)
        date_ru = _format_ru_date(iso_date)
        time_part = f", {b['event_time']}" if b.get("event_time") else ""
        author_part = f", {b['creator_name']}" if b.get("creator_name") else ""
        addr_part = f" ({b_addr_raw})" if b_addr_raw else ""
        msg = (
            f"Кабинет {room_list_str}{addr_part} на {date_ru} уже забронирован ранее: "
            f"«{b['title']}» ({date_ru}{time_part}{author_part})."
        )
        return {
            "conflict": True,
            "rooms": overlap,
            "booking": b,
            "message": msg,
        }
    return None


@app.get("/api/memos/room/check")
def check_room_availability(
    target_date: str = Query(""),
    room: str = Query(""),
    address: str = Query(""),
    tg_user: dict = Depends(get_tg_user),
):
    _require_registered(tg_user)
    iso_date = _extract_iso_date(target_date)
    if not iso_date or not room.strip():
        return {"conflict": False, "message": ""}
    conflict = _find_room_booking_conflict(iso_date, room, address)
    if conflict:
        return {
            "conflict": True,
            "rooms": conflict["rooms"],
            "message": conflict["message"],
        }
    return {"conflict": False, "message": ""}

@app.post("/api/memos/empty")
def create_empty_memo(data: EmptyMemoRequest, tg_user: dict = Depends(get_tg_user)):
    user = _require_registered(tg_user)
    uid = int(tg_user["id"])

    purpose = data.purpose.strip()
    target_date = data.target_date.strip()
    body_text = data.body_text.strip()

    if len(purpose) < 2:
        raise HTTPException(status_code=400, detail="Укажите краткую тему / назначение (от 2 символов).")
    if len(body_text) < 3:
        raise HTTPException(status_code=400, detail="Введите основной текст служебной записки.")

    try:
        result = memos.create_and_sync_empty_memo(
            purpose=purpose,
            target_date=target_date,
            body_text=body_text,
            sender_first_name=user["first_name"],
            sender_last_name=user["last_name"],
            sender_role=user["role"],
            room="",
        )
    except Exception as e:
        logger.error(f"Ошибка генерации пустой служебки: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Не удалось сформировать документ: {e}")

    num_part = f" №{result['memo_number']}" if result["memo_number"] is not None else ""
    if result["google_synced"] and result["file_url"]:
        sync_info = (
            f"🟢 <b>Записано в Google Таблицу</b> (номер: <code>{result['memo_number']}</code>)\n"
            f"🟢 <b>Google Диск:</b> {result['file_url']}"
        )
    else:
        err_note = result.get("google_error") or "Google Apps Script не подключён"
        sync_info = f"<i>Документ создан локально, но не синхронизирован с Google ({err_note}).</i>"

    target_date_line = f"🟢 <b>На дату:</b> {target_date}\n" if target_date else ""
    caption = (
        f"🟩 <b>Служебная записка{num_part} готова</b>\n\n"
        f"🟢 <b>На что:</b> {purpose}\n"
        f"🟢 <b>От даты:</b> {result['date_str']}\n"
        f"{target_date_line}"
        f"{sync_info}"
    )

    try:
        bot.send_document(
            chat_id=uid,
            document=(result["filename"], io.BytesIO(result["doc_bytes"])),
            caption=caption,
        )
    except Exception as e:
        logger.warning(f"Не удалось отправить служебку автору {uid} в ЛС: {e}")

    creator_full = f"{user['first_name']} {user['last_name']}".strip()
    notify_caption = (
        f"🟩 <b>Создана новая служебная записка{num_part}</b>\n\n"
        f"🟢 <b>Автор:</b> {creator_full} ({user['role']})\n"
        f"🟢 <b>На что:</b> {purpose}\n"
        f"🟢 <b>От даты:</b> {result['date_str']}\n"
        f"{target_date_line}"
        f"{sync_info}"
    )
    notify_memo_recipients(uid, user["role"], result["filename"], result["doc_bytes"], notify_caption)

    dl_token = _store_temp_doc(uid, result["filename"], result["doc_bytes"])
    return {
        "ok": True,
        "filename": result["filename"],
        "memo_number": result["memo_number"],
        "date_str": result["date_str"],
        "file_url": result["file_url"],
        "google_synced": result["google_synced"],
        "google_error": result["google_error"],
        "body_text": body_text,
        "official_role": memos.format_official_role(user["role"]),
        "signature_name": memos.format_signature_name(user["first_name"], user["last_name"]),
        "download_token": dl_token,
    }


@app.post("/api/memos/room")
def create_room_memo(data: RoomMemoRequest, tg_user: dict = Depends(get_tg_user)):
    user = _require_registered(tg_user)
    uid = int(tg_user["id"])

    title = data.title.strip()
    event_name = data.event_name.strip() or title
    room = data.room.strip()
    address = data.address.strip()
    raw_target_date = data.target_date.strip()
    iso_booking_date = _extract_iso_date(raw_target_date)
    target_date = _format_ru_date(iso_booking_date) if (iso_booking_date and re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_target_date)) else raw_target_date
    time_range = data.time_range.strip()
    purpose = data.purpose.strip()

    if len(title) < 2:
        raise HTTPException(status_code=400, detail="Укажите название служебной записки.")
    if len(room) < 1:
        raise HTTPException(status_code=400, detail="Укажите номер аудитории.")
    if len(address) < 3:
        raise HTTPException(status_code=400, detail="Укажите адрес корпуса.")
    if len(target_date) < 4:
        raise HTTPException(status_code=400, detail="Укажите дату бронирования.")
    if len(time_range) < 3:
        raise HTTPException(status_code=400, detail="Укажите интервал времени.")
    if len(purpose) < 2:
        raise HTTPException(status_code=400, detail="Укажите цель бронирования.")

    # Проверка: не забронирован ли уже этот кабинет на эту дату
    if iso_booking_date:
        conflict = _find_room_booking_conflict(iso_booking_date, room, address)
        if conflict:
            raise HTTPException(status_code=409, detail=conflict["message"])

    # Если передано отчество — сохраняем в профиль пользователя
    patr = data.patronymic.strip()
    if patr and patr != (user.get("patronymic") or "").strip():
        db.update_user_patronymic(uid, patr)
        user = db.get_user(uid) or user

    fio_full = data.fio_full.strip()
    if not fio_full:
        saved_patr = (user.get("patronymic") or "").strip()
        fio_full = f"{user['last_name']} {user['first_name']} {saved_patr}".strip()

    try:
        result = memos.create_and_sync_room_memo(
            title=title,
            fio_full=fio_full,
            room=room,
            address=address,
            target_date=target_date,
            time_range=time_range,
            purpose=purpose,
            sender_first_name=user["first_name"],
            sender_last_name=user["last_name"],
            sender_role=user["role"],
        )
    except Exception as e:
        logger.error(f"Ошибка генерации служебки на бронь кабинета: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Не удалось сформировать документ: {e}")

    num_part = f" №{result['memo_number']}" if result["memo_number"] is not None else ""
    if result["google_synced"] and result["file_url"]:
        sync_info = (
            f"🟢 <b>Записано в Google Таблицу</b> (номер: <code>{result['memo_number']}</code>)\n"
            f"🟢 <b>Google Диск:</b> {result['file_url']}"
        )
    else:
        err_note = result.get("google_error") or "Google Apps Script не подключён"
        sync_info = f"<i>Документ создан локально, но не синхронизирован с Google ({err_note}).</i>"

    formatted_time = memos.format_time_range(time_range)
    caption = (
        f"🟩 <b>Служебная записка{num_part} (бронь кабинета) готова</b>\n\n"
        f"🟢 <b>Название (в таблице):</b> {title}\n"
        f"🟢 <b>Кабинет:</b> {room} ({address})\n"
        f"🟢 <b>От даты:</b> {result['date_str']}\n"
        f"🟢 <b>На дату:</b> {target_date} ({formatted_time})\n"
        f"{sync_info}"
    )

    try:
        bot.send_document(
            chat_id=uid,
            document=(result["filename"], io.BytesIO(result["doc_bytes"])),
            caption=caption,
        )
    except Exception as e:
        logger.warning(f"Не удалось отправить служебку автору {uid} в ЛС: {e}")

    notify_caption = (
        f"🟩 <b>Создана новая служебная записка{num_part} (бронь кабинета)</b>\n\n"
        f"🟢 <b>Автор:</b> {fio_full} ({user['role']})\n"
        f"🟢 <b>Название (в таблице):</b> {title}\n"
        f"🟢 <b>Кабинет:</b> {room} ({address})\n"
        f"🟢 <b>От даты:</b> {result['date_str']}\n"
        f"🟢 <b>На дату:</b> {target_date} ({formatted_time})\n"
        f"{sync_info}"
    )
    notify_memo_recipients(uid, user["role"], result["filename"], result["doc_bytes"], notify_caption)

    # Автоматически добавляем бронь кабинета / мероприятие в календарь событий
    calendar_added = False
    if iso_booking_date:
        try:
            memo_note = f"Служебная записка{num_part}. {purpose}"
            db.add_calendar_event(
                event_date=iso_booking_date,
                event_time=formatted_time,
                title=event_name,
                event_type="booking",
                location=f"Каб. {room} ({address})",
                room_numbers=room,
                address=address,
                description=memo_note,
                creator_id=uid,
                creator_name=f"{user['first_name']} {user['last_name']} ({user['role']})",
            )
            calendar_added = True
        except Exception as ce_err:
            logger.warning(f"Не удалось добавить бронь в календарь: {ce_err}")

    dl_token = _store_temp_doc(uid, result["filename"], result["doc_bytes"])
    return {
        "ok": True,
        "filename": result["filename"],
        "memo_number": result["memo_number"],
        "date_str": result["date_str"],
        "file_url": result["file_url"],
        "google_synced": result["google_synced"],
        "google_error": result["google_error"],
        "body_text": result.get("body_text", ""),
        "official_role": memos.format_official_role(user["role"]),
        "signature_name": memos.format_signature_from_full_fio(fio_full, user["first_name"], user["last_name"]),
        "calendar_added": calendar_added,
        "download_token": dl_token,
    }


# ==========================================
# ПРОТОКОЛЫ СОБРАНИЙ (ВРУЧНУЮ И ЧЕРЕЗ ИИ ПО РАСШИФРОВКЕ)
# ==========================================

def _extract_transcript_from_upload(file_name: str, content_type: str, raw_bytes: bytes, uid: int) -> str:
    fname = (file_name or "").lower()
    ctype = (content_type or "").lower()
    audio_exts = {
        ".mp3": "audio/mpeg",
        ".wav": "audio/wav",
        ".m4a": "audio/mp4",
        ".ogg": "audio/ogg",
        ".oga": "audio/ogg",
        ".aac": "audio/aac",
        ".flac": "audio/flac",
        ".webm": "audio/webm",
    }
    matched_audio_mime = None
    for ext, mt in audio_exts.items():
        if fname.endswith(ext):
            matched_audio_mime = mt
            break

    if ctype.startswith("audio/") or matched_audio_mime:
        mime_to_use = matched_audio_mime or ctype or "audio/ogg"
        transcript = protocols.transcribe_audio_with_gemini(raw_bytes, mime_type=mime_to_use)
        try:
            bot.send_document(
                chat_id=uid,
                document=(
                    f"Расшифровка_{datetime.now().strftime('%d.%m.%Y')}.txt",
                    io.BytesIO(transcript.encode("utf-8")),
                ),
                caption="🟩 <b>Расшифровка аудио готова</b>",
            )
        except Exception:
            pass
        return transcript

    if fname.endswith(".docx"):
        from docx import Document
        doc_in = Document(io.BytesIO(raw_bytes))
        return "\n".join(p.text for p in doc_in.paragraphs if p.text.strip())

    if fname.endswith(".txt"):
        return raw_bytes.decode("utf-8", errors="replace").strip()

    raise HTTPException(
        status_code=400,
        detail="Поддерживаются аудио (.mp3, .m4a, .ogg, .wav, .aac, .flac, .webm) и документы (.txt, .docx).",
    )


def _deliver_protocol_result(uid: int, result: dict, mode_label: str, preview_payload: dict | None = None) -> dict:
    if result["file_url"]:
        drive_info = f"🟢 <b>Google Диск:</b> {result['file_url']}"
    else:
        drive_info = f"<i>Не удалось загрузить на Google Диск ({result.get('drive_error') or 'не настроен скрипт'}).</i>"

    caption = (
        f"🟩 <b>Протокол заседания профбюро ПРОФ.ИСПО готов</b>\n\n"
        f"🟢 <b>Способ:</b> {mode_label}\n"
        f"{drive_info}"
    )

    try:
        bot.send_document(
            chat_id=uid,
            document=(result["filename"], io.BytesIO(result["doc_bytes"])),
            caption=caption,
        )
    except Exception as e:
        logger.warning(f"Не удалось отправить протокол пользователю {uid} в ЛС: {e}")

    dl_token = _store_temp_doc(uid, result["filename"], result["doc_bytes"])
    out = {
        "ok": True,
        "mode": "generated",
        "filename": result["filename"],
        "file_url": result["file_url"],
        "drive_error": result["drive_error"],
        "download_token": dl_token,
    }
    if preview_payload is not None:
        out["preview"] = preview_payload
    return out


@app.get("/api/protocols/context")
def get_protocol_context(tg_user: dict = Depends(get_tg_user)):
    _require_roles(
        tg_user,
        PROTOCOL_ROLES,
        "Создавать протоколы собраний могут только Председатель и Секретарь.",
    )
    sorted_team = protocols.sort_team_by_roles(db.get_all_users())
    members = []
    for u in sorted_team:
        members.append({
            "user_id": u["user_id"],
            "role": u["role"],
            "official_role": memos.format_official_role(u["role"]),
            "last_first": protocols.format_last_first(u),
            "initials_surname": protocols.format_initials_surname(u),
            "first_name": u["first_name"],
            "last_name": u["last_name"],
            "patronymic": u.get("patronymic") or "",
        })
    latest_meeting = db.get_latest_meeting()
    return {
        "members": members,
        "today": datetime.now().strftime("%Y-%m-%d"),
        "latest_meeting": latest_meeting,
    }


@app.post("/api/protocols/manual")
def create_protocol_manual(data: ProtocolManualRequest, tg_user: dict = Depends(get_tg_user)):
    _require_roles(
        tg_user,
        PROTOCOL_ROLES,
        "Создавать протоколы собраний могут только Председатель и Секретарь.",
    )
    uid = int(tg_user["id"])

    if not data.items:
        raise HTTPException(status_code=400, detail="Добавьте хотя бы один пункт повестки / «Слушали:».")

    items_payload = []
    for it in data.items:
        vote_dict = None
        if it.vote and it.vote.enabled:
            vote_dict = it.vote.model_dump()
        items_payload.append({
            "agenda_title": it.agenda_title.strip(),
            "speaker": it.speaker.strip(),
            "body": it.body.strip(),
            "vote": vote_dict,
        })

    closing_dict = data.closing_votes.model_dump() if data.closing_votes else None
    team_members = db.get_all_users()

    try:
        result = protocols.create_and_sync_protocol_manual(
            items=items_payload,
            team_members=team_members,
            present_user_ids=data.present_user_ids,
            extra_attendees=data.extra_attendees,
            protocol_number=data.protocol_number,
            meeting_date=data.meeting_date,
            closing_votes=closing_dict,
        )
    except Exception as e:
        logger.error(f"Ошибка ручного создания протокола: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Не удалось сформировать протокол: {e}")

    return _deliver_protocol_result(
        uid,
        result,
        "Заполнен вручную",
        preview_payload={
            "protocol_number": data.protocol_number,
            "meeting_date": data.meeting_date,
            "items": items_payload,
            "closing_vote": closing_dict,
        },
    )


@app.post("/api/protocols/from-agenda")
def create_protocol_from_agenda(data: ProtocolAgendaAiRequest, tg_user: dict = Depends(get_tg_user)):
    _require_roles(
        tg_user,
        PROTOCOL_ROLES,
        "Создавать протоколы собраний могут только Председатель и Секретарь.",
    )
    uid = int(tg_user["id"])

    agenda_clean = format_agenda_list(data.agenda.strip())
    if len(agenda_clean) < 3:
        raise HTTPException(status_code=400, detail="Введите пункты повестки собрания.")

    team_members = db.get_all_users()
    attendees_count = len(data.present_user_ids) if data.present_user_ids is not None else len(team_members)
    attendees_count = max(1, attendees_count)

    try:
        parsed_data = protocols.generate_protocol_items_from_agenda(
            agenda=agenda_clean,
            team_members=team_members,
            attendees_count=attendees_count,
        )
    except Exception as e:
        logger.error(f"Ошибка генерации протокола по повестке через Gemini: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Ошибка ИИ при генерации по повестке: {e}")

    if data.action == "parse":
        return {
            "ok": True,
            "mode": "parsed",
            "items": parsed_data["items"],
            "closing_vote": parsed_data["closing_vote"],
        }

    try:
        result = protocols.create_and_sync_protocol_manual(
            items=parsed_data["items"],
            team_members=team_members,
            present_user_ids=data.present_user_ids,
            extra_attendees=data.extra_attendees,
            protocol_number=data.protocol_number,
            meeting_date=data.meeting_date,
            closing_votes=parsed_data["closing_vote"],
        )
    except Exception as e:
        logger.error(f"Ошибка формирования DOCX протокола по повестке: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Не удалось сформировать документ: {e}")

    resp_data = _deliver_protocol_result(
        uid,
        result,
        "ИИ по повестке собрания",
        preview_payload={
            "protocol_number": data.protocol_number,
            "meeting_date": data.meeting_date,
            "items": parsed_data["items"],
            "closing_vote": parsed_data["closing_vote"],
        },
    )
    resp_data["items_count"] = len(parsed_data["items"])
    return resp_data


@app.post("/api/protocols/from-transcript")
async def create_protocol_from_transcript(
    action: str = Form("generate"),
    protocol_number: str = Form(""),
    meeting_date: str = Form(""),
    present_user_ids: str = Form(""),
    extra_attendees: str = Form(""),
    agenda_hint: str = Form(""),
    transcript_text: str = Form(""),
    file: UploadFile | None = File(default=None),
    tg_user: dict = Depends(get_tg_user),
):
    _require_roles(
        tg_user,
        PROTOCOL_ROLES,
        "Создавать протоколы собраний могут только Председатель и Секретарь.",
    )
    uid = int(tg_user["id"])

    # Разбираем состав присутствующих
    parsed_present_ids: list[int] | None = None
    if present_user_ids.strip():
        try:
            parsed_present_ids = [int(x) for x in json.loads(present_user_ids)]
        except Exception:
            parsed_present_ids = None

    parsed_extra: list[str] = []
    if extra_attendees.strip():
        try:
            raw_ex = json.loads(extra_attendees)
            if isinstance(raw_ex, list):
                parsed_extra = [str(x).strip() for x in raw_ex if str(x).strip()]
        except Exception:
            parsed_extra = [x.strip() for x in extra_attendees.split(",") if x.strip()]

    # Получаем текст расшифровки (из файла или из текстового поля)
    final_transcript = ""
    if file is not None and file.filename:
        raw_bytes = await file.read()
        if not raw_bytes:
            raise HTTPException(status_code=400, detail="Загруженный файл пуст.")
        try:
            final_transcript = _extract_transcript_from_upload(file.filename, file.content_type or "", raw_bytes, uid)
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Ошибка обработки файла/аудио: {e}")
    elif transcript_text.strip():
        final_transcript = transcript_text.strip()
    else:
        raise HTTPException(
            status_code=400,
            detail="Загрузите аудиозапись/файл расшифровки или вставьте текст расшифровки собрания.",
        )

    if len(final_transcript) < 10:
        raise HTTPException(status_code=400, detail="Расшифровка слишком короткая.")

    team_members = db.get_all_users()
    attendees_count = len(parsed_present_ids) if parsed_present_ids is not None else len(team_members)
    attendees_count = max(1, attendees_count)

    try:
        parsed_data = protocols.parse_transcript_to_protocol_items(
            transcript=final_transcript,
            team_members=team_members,
            attendees_count=attendees_count,
            agenda_hint=agenda_hint.strip() or None,
        )
    except Exception as e:
        logger.error(f"Ошибка разбора расшифровки через Gemini: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Ошибка ИИ при разборе расшифровки: {e}")

    # Если запрошен режим предпросмотра/правки — возвращаем структурированные поля для ручной формы
    if action == "parse":
        return {
            "ok": True,
            "mode": "parsed",
            "items": parsed_data["items"],
            "closing_vote": parsed_data["closing_vote"],
        }

    try:
        result = protocols.create_and_sync_protocol_manual(
            items=parsed_data["items"],
            team_members=team_members,
            present_user_ids=parsed_present_ids,
            extra_attendees=parsed_extra,
            protocol_number=protocol_number,
            meeting_date=meeting_date,
            closing_votes=parsed_data["closing_vote"],
        )
    except Exception as e:
        logger.error(f"Ошибка формирования DOCX протокола по расшифровке: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Не удалось сформировать документ: {e}")

    resp_data = _deliver_protocol_result(
        uid,
        result,
        "ИИ по расшифровке собрания",
        preview_payload={
            "protocol_number": protocol_number,
            "meeting_date": meeting_date,
            "items": parsed_data["items"],
            "closing_vote": parsed_data["closing_vote"],
        },
    )
    resp_data["items_count"] = len(parsed_data["items"])
    return resp_data


@app.get("/api/files/{token}")
def download_temp_file(token: str):
    item = _doc_cache.get(token)
    if not item:
        raise HTTPException(status_code=404, detail="Ссылка на скачивание истекла. Файл также отправлен в чат с ботом.")
    encoded_name = quote(item["filename"])
    return Response(
        content=item["bytes"],
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}",
        },
    )


# ==========================================
# ГРАФИК УБОРКИ
# ==========================================

@app.get("/api/cleaning")
def get_cleaning(tg_user: dict = Depends(get_tg_user)):
    _require_registered(tg_user)
    return {"dates": db.get_cleaning_schedule()}


@app.post("/api/cleaning")
def add_cleaning(data: CleaningDateRequest, tg_user: dict = Depends(get_tg_user)):
    _require_roles(tg_user, CLEANING_ROLES, "Управлять графиком уборки могут только Председатель и Завхоз.")
    raw_date = data.cleaning_date.strip()
    if not raw_date:
        raise HTTPException(status_code=400, detail="Укажите дату уборки.")
    iso_d = _extract_iso_date(raw_date)
    stored_date = _format_ru_date(iso_d) if (iso_d and re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_date)) else raw_date
    cid = db.add_cleaning_date(stored_date, data.comment.strip())
    return {"ok": True, "id": cid, "date": iso_d or stored_date}


@app.delete("/api/cleaning/{item_id}")
def delete_cleaning(item_id: int, tg_user: dict = Depends(get_tg_user)):
    _require_roles(tg_user, CLEANING_ROLES, "Управлять графиком уборки могут только Председатель и Завхоз.")
    db.delete_cleaning_date(item_id)
    return {"ok": True}


# ==========================================
# КОМАНДА
# ==========================================

@app.get("/api/team")
def get_team(tg_user: dict = Depends(get_tg_user)):
    _require_registered(tg_user)
    users = db.get_all_users()
    taken_dict = {u["role"]: u for u in users}
    roster = []
    for r in ROLES:
        member = taken_dict.get(r)
        roster.append({
            "role": r,
            "occupied": member is not None,
            "user": member,
        })
    return {"team": roster, "users": users}


@app.post("/api/team/remove")
def remove_member(data: RemoveMemberRequest, tg_user: dict = Depends(get_tg_user)):
    _require_roles(tg_user, ADMIN_ROLES, "Снимать сотрудников с должности может только Председатель.")
    if int(tg_user["id"]) == data.target_user_id:
        raise HTTPException(status_code=400, detail="Нельзя снять самого себя.")
    target = db.get_user(data.target_user_id)
    if not target:
        raise HTTPException(status_code=404, detail="Сотрудник не найден.")

    db.delete_user(data.target_user_id)
    try:
        bot.send_message(
            data.target_user_id,
            f"🟩 <b>Уведомление</b>\n\n"
            f"Председатель снял вас с должности <b>{target['role']}</b>.\n"
            f"Ваш профиль был сброшен. Чтобы зарегистрироваться заново, откройте Mini App через /start.",
        )
    except Exception:
        pass
    return {"ok": True}


# ==========================================
# ТЕМЫ ФОРУМА И НАСТРОЙКИ
# ==========================================

@app.get("/api/topics")
def get_topics(tg_user: dict = Depends(get_tg_user)):
    _require_registered(tg_user)
    return {
        "topics": db.get_forum_topics(),
        "active_topic_id": db.get_setting("general_topic_id", ""),
        "chat_id": db.get_setting("general_chat_id", str(GENERAL_CHAT_ID or "")),
    }


@app.post("/api/topics/active")
def set_active_topic(data: SetActiveTopicRequest, tg_user: dict = Depends(get_tg_user)):
    _require_roles(tg_user, ADMIN_ROLES, "Настраивать тему группы может только Председатель.")
    val = str(data.thread_id).strip() if data.thread_id and str(data.thread_id) != "none" else ""
    db.set_setting("general_topic_id", val)
    return {"ok": True, "active_topic_id": val}


@app.get("/api/settings")
def get_settings(tg_user: dict = Depends(get_tg_user)):
    _require_registered(tg_user)
    return {
        "workplan_url": WORKPLAN_URL,
        "bot_username": _get_bot_username(),
        "chat_id": db.get_setting("general_chat_id", str(GENERAL_CHAT_ID or "")),
        "topic_id": db.get_setting("general_topic_id", ""),
    }


# ==========================================
# СТАТИКА МИНИ-ПРИЛОЖЕНИЯ (fallback / прямой доступ)
# ==========================================

if os.path.isdir(DOCS_DIR):
    app.mount("/", StaticFiles(directory=DOCS_DIR, html=True), name="static_docs")
else:
    @app.api_route("/", methods=["GET", "HEAD"])
    def serve_index():
        return {"ok": True, "message": "PROFTools Mini App API is running."}
