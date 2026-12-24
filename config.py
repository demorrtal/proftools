import os
from urllib.parse import urlencode, urlparse, urlunparse, parse_qsl
from dotenv import load_dotenv

load_dotenv()

# Токен бота из Telegram @BotFather
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()

# Версия фронтенда (сбрасывает кэш Telegram WebView при обновлениях)
WEBAPP_VERSION = os.getenv("WEBAPP_VERSION", "14").strip()

# URL веб-приложения (например, GitHub Pages: https://demorrtal.github.io/proftools/)
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip()

# Публичный HTTPS URL бэкенд-API на сервере (если фронт на github.io, передаётся в ?api=...)
API_PUBLIC_URL = os.getenv("API_PUBLIC_URL", "").strip().rstrip("/")

# Локальный хост и порт для FastAPI / Uvicorn
WEBAPP_HOST = os.getenv("WEBAPP_HOST", "127.0.0.1").strip()
WEBAPP_PORT = int(os.getenv("WEBAPP_PORT", "8000"))

# Ссылка на Google Таблицу с планом работы профбюро
WORKPLAN_URL = os.getenv(
    "WORKPLAN_URL",
    "https://docs.google.com/spreadsheets/d/1tS4d_nbAoP4bjHVnFgZBJu2ddpYKa7es_PRqyUODJgU/edit?usp=drive_link",
).strip()

# ID общего чата для задач "ВСЕ" (можно задать в .env или настроить прямо из бота командой /set_group в группе)
GENERAL_CHAT_ID = os.getenv("GENERAL_CHAT_ID")
if GENERAL_CHAT_ID:
    try:
        GENERAL_CHAT_ID = int(GENERAL_CHAT_ID.strip())
    except ValueError:
        pass

# ID темы (форум-топика) для задач "ВСЕ" (необязательно, можно настроить командой /set_topic в группе)
GENERAL_TOPIC_ID = os.getenv("GENERAL_TOPIC_ID")
if GENERAL_TOPIC_ID:
    try:
        GENERAL_TOPIC_ID = int(GENERAL_TOPIC_ID.strip())
    except ValueError:
        GENERAL_TOPIC_ID = None

# Путь к базе данных SQLite
DATABASE_PATH = os.getenv("DATABASE_PATH", "bot_database.db")

# URL веб-приложения Google Apps Script для учёта и загрузки служебных записок
MEMO_SCRIPT_URL = os.getenv("MEMO_SCRIPT_URL", "").strip()
MEMO_SCRIPT_SECRET = os.getenv("MEMO_SCRIPT_SECRET", "").strip()

# Ключ Google AI Studio (Gemini API) для расшифровки аудио и генерации протоколов собраний
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()

# Список из 11 официальных должностей
ROLES = [
    "Председатель",
    "1-й заместитель",
    "2-й заместитель",
    "Руковод медиа",
    "Руковод ивента",
    "Руковод админки",
    "Руковод партнерки",
    "Зам по проектам",
    "Завхоз",
    "Секретарь",
    "Руковод адаптеров"
]

# Должности с правами управления задачами (только Председатель)
ADMIN_ROLES = ["Председатель"]

# Должности с правами управления графиком уборки (Председатель и Завхоз)
CLEANING_ROLES = ["Председатель", "Завхоз"]

# Должности с правами назначения собраний и отметки всех участников (/all)
LEADERSHIP_ROLES = ["Председатель", "1-й заместитель"]

# Должности, которым приходят копии всех созданных служебных записок (помимо автора)
MEMO_NOTIFY_ROLES = ["Председатель", "1-й заместитель", "Секретарь"]

# Должности с правами создания протоколов собраний профбюро
PROTOCOL_ROLES = ["Председатель", "Секретарь"]


def build_effective_webapp_url(webapp_url: str | None = None, api_public_url: str | None = None) -> str:
    """Формирует итоговый URL для Telegram Mini App (при необходимости добавляя ?api=...)."""
    base = (webapp_url if webapp_url is not None else WEBAPP_URL).strip()
    api = (api_public_url if api_public_url is not None else API_PUBLIC_URL).strip().rstrip("/")
    if not base:
        return api
    if not api:
        return base
    # Если фронт и бэк на одном домене, ?api не нужен
    parsed_base = urlparse(base)
    parsed_api = urlparse(api)
    if parsed_base.netloc == parsed_api.netloc:
        return base
    query_pairs = dict(parse_qsl(parsed_base.query))
    query_pairs["api"] = api
    if WEBAPP_VERSION:
        query_pairs["v"] = WEBAPP_VERSION
    return urlunparse(parsed_base._replace(query=urlencode(query_pairs)))
