import os
from dotenv import load_dotenv

load_dotenv()

# Токен бота из Telegram @BotFather
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()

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
