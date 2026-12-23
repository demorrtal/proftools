from telebot import types


def get_miniapp_inline_keyboard(webapp_url: str) -> types.InlineKeyboardMarkup | None:
    """Единственная кнопка для открытия Telegram Mini App (без эмодзи)."""
    url = (webapp_url or "").strip()
    if not url:
        return None
    markup = types.InlineKeyboardMarkup()
    markup.add(
        types.InlineKeyboardButton(
            text="Открыть приложение ПРОФ.ИСПО",
            web_app=types.WebAppInfo(url=url),
        )
    )
    return markup
