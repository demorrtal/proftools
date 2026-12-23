import logging
import signal
import sys
import threading
import uvicorn

from config import WEBAPP_HOST, WEBAPP_PORT, build_effective_webapp_url
import database as db
from scheduler import start_scheduler_thread
from bot import bot, configure_bot_miniapp_menu
from api import app

logger = logging.getLogger("proftools_runner")


def handle_shutdown(signum, frame):
    logger.info(f"Получен сигнал завершения ({signum}). Остановка сервисов...")
    try:
        bot.stop_polling()
    except Exception:
        pass
    sys.exit(0)


signal.signal(signal.SIGINT, handle_shutdown)
signal.signal(signal.SIGTERM, handle_shutdown)


def run_bot_polling():
    logger.info("Запуск Telegram Bot Polling потока...")
    try:
        bot.infinity_polling(timeout=20, long_polling_timeout=20)
    except Exception as e:
        logger.error(f"Ошибка в цикле polling бота: {e}", exc_info=True)


if __name__ == "__main__":
    logger.info("========================================================")
    logger.info("    Запуск ПРОФ.ИСПО: Telegram Bot + Mini App API      ")
    logger.info("========================================================")

    # 1. Инициализация базы данных SQLite
    db.init_db()

    # 2. Настройка минимальных команд бота и кнопки MenuButtonWebApp
    effective_url = build_effective_webapp_url()
    configure_bot_miniapp_menu(effective_url)

    # 3. Запуск фонового планировщика напоминаний о дедлайнах (каждые 45 сек)
    start_scheduler_thread(bot)

    # 4. Запуск long polling бота в фоновом потоке
    bot_thread = threading.Thread(target=run_bot_polling, daemon=True)
    bot_thread.start()

    # 5. Запуск веб-сервера FastAPI / Uvicorn
    logger.info(f"Запуск API сервера на http://{WEBAPP_HOST}:{WEBAPP_PORT} (Mini App URL: {effective_url or 'не задан'})")
    uvicorn.run(app, host=WEBAPP_HOST, port=WEBAPP_PORT, log_level="info")
