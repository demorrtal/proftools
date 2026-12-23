#!/usr/bin/env bash
set -euo pipefail

# ==============================================================
# Скрипт быстрого отката к обычной версии бота (БЕЗ Mini App)
# Сохраняет текущую базу данных bot_database.db (данные не теряются!).
# Чтобы откатить и БД тоже: sudo bash rollback_to_bot.sh --restore-db
# ==============================================================

BACKUP_DIR="${BACKUP_DIR:-$(ls -1dt /opt/backups/telegram_bot_pre_miniapp_* 2>/dev/null | head -n 1)}"
APP_DIR="/opt/telegram_bot"

if [ -z "$BACKUP_DIR" ] || [ ! -d "$BACKUP_DIR" ]; then
    echo "❌ Бэкап не найден в /opt/backups/telegram_bot_pre_miniapp_*"
    exit 1
fi

echo "🔄 Откат бота из бэкапа: $BACKUP_DIR"

systemctl stop telegram-bot.service || true
systemctl stop cloudpub.service 2>/dev/null || true
systemctl disable cloudpub.service 2>/dev/null || true
systemctl stop proftools-tunnel.service 2>/dev/null || true
systemctl disable proftools-tunnel.service 2>/dev/null || true

# Сохраняем текущую базу данных перед распаковкой кода
TMP_DB="/tmp/bot_database_live_$(date +%s).db"
"$APP_DIR/venv/bin/python" -c "import sqlite3; s=sqlite3.connect('$APP_DIR/bot_database.db'); d=sqlite3.connect('$TMP_DB'); s.backup(d); d.close(); s.close()"

# Восстанавливаем исходный код и .env из бэкапа
tar -xzf "$BACKUP_DIR/code_and_env.tar.gz" -C /opt

if [ "${1:-}" = "--restore-db" ]; then
    echo "📦 Восстанавливаем базу данных из бэкапа..."
    rm -f "$APP_DIR/bot_database.db-wal" "$APP_DIR/bot_database.db-shm"
    cp "$BACKUP_DIR/bot_database.db" "$APP_DIR/bot_database.db"
else
    echo "💾 Оставляем актуальную базу данных (все задачи и участники сохранены)."
    rm -f "$APP_DIR/bot_database.db-wal" "$APP_DIR/bot_database.db-shm"
    cp "$TMP_DB" "$APP_DIR/bot_database.db"
fi
rm -f "$TMP_DB"

# Восстанавливаем systemd unit (запуск bot.py вместо run.py)
cp "$BACKUP_DIR/telegram-bot.service" /etc/systemd/system/telegram-bot.service
systemctl daemon-reload
systemctl restart telegram-bot.service

sleep 2
systemctl status telegram-bot.service --no-pager -l | head -n 15
echo ""
echo "✅ Откат завершён! Обычный бот снова работает, кнопка Mini App сброшена на стандартное меню."
