import base64
import io
import logging
import os
import re
from datetime import datetime
import requests
from docx import Document
from docx.shared import Pt
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement

from config import MEMO_SCRIPT_URL, MEMO_SCRIPT_SECRET

logger = logging.getLogger(__name__)

TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
BLANK_TEMPLATE_PATH = os.path.join(TEMPLATES_DIR, "blank_memo.docx")

# Официальные формулировки должностей для подписи в бланке ПРОФ.ИСПО
ROLE_TITLES = {
    "Председатель ПРОФ.ИСПО": "Председатель ПРОФ.ИСПО",
    "1 заместитель Председателя ПРОФ.ИСПО по общим вопросам": "1 заместитель Председателя ПРОФ.ИСПО по общим вопросам",
    "2 заместитель Председателя ПРОФ.ИСПО по работе с активом": "2 заместитель Председателя ПРОФ.ИСПО по работе с активом",
    "Заместитель Председателя ПРОФ.ИСПО по информационно-медийной деятельности": "Заместитель Председателя ПРОФ.ИСПО по информационно-медийной деятельности",
    "Заместитель Председателя ПРОФ.ИСПО по культурно-массовой деятельности": "Заместитель Председателя ПРОФ.ИСПО по культурно-массовой деятельности",
    "Руководитель адаптеров ИСПО": "Руководитель адаптеров ИСПО",
    "Заместитель Председателя ПРОФ.ИСПО по административной деятельности": "Заместитель Председателя ПРОФ.ИСПО по административной деятельности",
    "Заместитель Председателя ПРОФ.ИСПО по партнерской деятельности": "Заместитель Председателя ПРОФ.ИСПО по партнерской деятельности",
    "Заместитель Председателя ПРОФ.ИСПО по хозяйственной деятельности": "Заместитель Председателя ПРОФ.ИСПО по хозяйственной деятельности",
    "Заместитель Председателя ПРОФ.ИСПО по проектной деятельности": "Заместитель Председателя ПРОФ.ИСПО по проектной деятельности",
    "Секретарь ПРОФ.ИСПО": "Секретарь ПРОФ.ИСПО",
}


def format_official_role(role: str) -> str:
    """Возвращает официальное название должности для подписи в бланке."""
    if not role:
        return "Активист ПРОФ.ИСПО"
    if role in ROLE_TITLES:
        return ROLE_TITLES[role]
    if "ИСПО" in role:
        return role
    return f"{role} ПРОФ.ИСПО"


def format_signature_name(first_name: str, last_name: str) -> str:
    """Форматирует ФИО для подписи вида 'Д. Р. Шакирова' или 'И. Иванов'."""
    first_parts = [p.strip() for p in (first_name or "").split() if p.strip()]
    initials = " ".join(f"{p[0].upper()}." for p in first_parts)
    last = (last_name or "").strip()
    if initials and last:
        return f"{initials} {last}"
    return (f"{first_name} {last_name}").strip() or "________________"


def format_signature_from_full_fio(fio_full: str, fallback_first: str = "", fallback_last: str = "") -> str:
    """Форматирует полное ФИО 'Фамилия Имя Отчество' в 'И. О. Фамилия'."""
    parts = [p.strip() for p in (fio_full or "").split() if p.strip()]
    if len(parts) >= 3:
        last_name, first_name, patronymic = parts[0], parts[1], parts[2]
        return f"{first_name[0].upper()}. {patronymic[0].upper()}. {last_name}"
    if len(parts) == 2:
        last_name, first_name = parts[0], parts[1]
        return f"{first_name[0].upper()}. {last_name}"
    return format_signature_name(fallback_first, fallback_last)


def format_time_range(raw_time: str) -> str:
    """Приводит время вида '17:00-20:00' или '17:00 - 20:00' к виду 'с 17:00 до 20:00'."""
    t = raw_time.strip()
    m = re.match(r"^(\d{1,2}[:.]\d{2})\s*[-–—]\s*(\d{1,2}[:.]\d{2})$", t)
    if m:
        t1 = m.group(1).replace(".", ":")
        t2 = m.group(2).replace(".", ":")
        return f"с {t1} до {t2}"
    if t.lower().startswith("с "):
        return t
    return t


def build_room_memo_body(
    fio_full: str,
    room: str,
    address: str,
    target_date: str,
    time_range: str,
    purpose: str,
) -> str:
    """Формирует текст служебной записки на бронь кабинета по образцу ПРОФ.ИСПО."""
    room_clean = room.strip()
    is_multiple = ("," in room_clean) or (" и " in room_clean.lower())
    room_phrase = f"к аудиториям {room_clean}" if is_multiple else f"к аудитории {room_clean}"

    time_formatted = format_time_range(time_range)

    purpose_clean = purpose.strip().rstrip(".")
    p_low = purpose_clean.lower()
    if p_low.startswith("для "):
        purpose_sentence = purpose_clean[0].upper() + purpose_clean[1:]
    elif p_low.startswith("проведения "):
        purpose_sentence = f"Для {purpose_clean}"
    else:
        purpose_sentence = f"Для проведения {purpose_clean}"

    return (
        f"Я, {fio_full.strip()}, прошу предоставить доступ {room_phrase} "
        f"в корпусе по адресу: {address.strip()} на {target_date.strip()} {time_formatted}. "
        f"{purpose_sentence}. Обязуюсь взять на себя все обязательства по сохранению "
        f"чистоты и целостности аудитории."
    )


def sanitize_filename(name: str, max_len: int = 60) -> str:
    """Очищает название файла от недопустимых символов."""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', " ", name).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].strip()
    return cleaned or "Служебная записка"


def _run_has_non_text_content(run) -> bool:
    """Проверяет, содержит ли run встроенные объекты (текстовые блоки, рисунки, фигуры)."""
    xml = run._r.xml
    return any(tag in xml for tag in ("w:drawing", "mc:AlternateContent", "w:pict", "w:object", "txbxContent"))


def _set_paragraph_text_preserve_format(paragraph, new_text: str, font_name: str = "Times New Roman", font_size_pt: float = 12.0):
    """Заменяет текст параграфа, сохраняя форматирование и НЕ удаляя привязанные текстовые блоки/картинки."""
    text_runs = [r for r in paragraph.runs if not _run_has_non_text_content(r)]
    if text_runs:
        first_run = text_runs[0]
        first_run.text = new_text
        if not first_run.font.name:
            first_run.font.name = font_name
        if not first_run.font.size:
            first_run.font.size = Pt(font_size_pt)
        for run in text_runs[1:]:
            if run.text:
                run.text = ""
    else:
        run = paragraph.add_run(new_text)
        run.font.name = font_name
        run.font.size = Pt(font_size_pt)


def _insert_paragraph_after(paragraph, text: str, font_name: str = "Times New Roman", font_size_pt: float = 12.0):
    """Вставляет новый параграф сразу после указанного с таким же выравниванием."""
    new_p = OxmlElement("w:p")
    paragraph._p.addnext(new_p)
    from docx.text.paragraph import Paragraph
    new_para = Paragraph(new_p, paragraph._parent)
    new_para.alignment = paragraph.alignment
    run = new_para.add_run(text)
    run.font.name = font_name
    run.font.size = Pt(font_size_pt)
    return new_para


def generate_memo_from_blank(
    memo_number: int | str | None,
    date_str: str,
    body_text: str,
    sender_first_name: str,
    sender_last_name: str,
    sender_role: str,
    signature_override: str | None = None,
) -> bytes:
    """
    Заполняет фирменный бланк templates/blank_memo.docx, сохраняя всё оформление
    (логотипы, текстовый блок адресата, шрифты и отступы).
    """
    if not os.path.isfile(BLANK_TEMPLATE_PATH):
        raise FileNotFoundError(f"Файл бланка не найден: {BLANK_TEMPLATE_PATH}")

    doc = Document(BLANK_TEMPLATE_PATH)

    num_display = str(memo_number) if memo_number is not None else "___"
    official_role = format_official_role(sender_role)
    signature_name = signature_override or format_signature_name(sender_first_name, sender_last_name)

    body_lines = [line.strip() for line in body_text.splitlines() if line.strip()]
    if not body_lines:
        body_lines = [body_text.strip()]

    body_paragraph = None

    for p in doc.paragraphs:
        txt = p.text

        # Строка с номером и датой: "№ 420 от 25.11.2026"
        if txt.strip().startswith("№") and "от" in txt:
            _set_paragraph_text_preserve_format(p, f"№ {num_display} от {date_str}")
            continue

        # Основной текст служебной записки (абзац с выравниванием по ширине и красной строкой)
        if body_paragraph is None and p.alignment == WD_ALIGN_PARAGRAPH.JUSTIFY and txt.strip():
            body_paragraph = p
            _set_paragraph_text_preserve_format(p, f"\t{body_lines[0]}")
            continue

        # Строка должности: " Руководитель ивент-отдела ПРОФ.ИСПО"
        if "ПРОФ.ИСПО" in txt and p.alignment == WD_ALIGN_PARAGRAPH.RIGHT:
            _set_paragraph_text_preserve_format(p, f" {official_role}")
            continue

        # Строка подписи: " ________________ Д. Р. Шакирова"
        if "____" in txt and p.alignment == WD_ALIGN_PARAGRAPH.RIGHT:
            _set_paragraph_text_preserve_format(p, f" ________________ {signature_name}")
            continue

    # Если пользователь ввёл несколько абзацев, добавляем остальные сразу после основного
    if body_paragraph is not None and len(body_lines) > 1:
        anchor = body_paragraph
        for extra_line in body_lines[1:]:
            anchor = _insert_paragraph_after(anchor, f"\t{extra_line}")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _call_apps_script(payload: dict, timeout: int = 30) -> dict:
    """Выполняет POST-запрос к Google Apps Script Web App."""
    if not MEMO_SCRIPT_URL:
        return {"ok": False, "error": "MEMO_SCRIPT_URL не настроен в .env"}

    if MEMO_SCRIPT_SECRET:
        payload = {**payload, "secret": MEMO_SCRIPT_SECRET}

    resp = requests.post(
        MEMO_SCRIPT_URL,
        json=payload,
        timeout=timeout,
        allow_redirects=True,
    )
    resp.raise_for_status()
    return resp.json()


def get_next_memo_number() -> tuple[int | None, str | None]:
    """Запрашивает следующий номер служебной записки (последний + 1) из Google Таблицы."""
    if not MEMO_SCRIPT_URL:
        return None, "MEMO_SCRIPT_URL не задан в .env"
    try:
        data = _call_apps_script({"action": "get_next_number"}, timeout=15)
        if data.get("ok") and data.get("next_number") is not None:
            return int(data["next_number"]), None
        return None, data.get("error", "Неизвестная ошибка скрипта")
    except Exception as e:
        logger.error(f"Ошибка получения номера служебки из Google Sheets: {e}")
        return None, str(e)


def upload_memo_and_log(
    number: int | str,
    purpose: str,
    date_str: str,
    target_date: str,
    room: str,
    filename: str,
    doc_bytes: bytes,
) -> tuple[str | None, str | None]:
    """Загружает .docx на Google Диск и добавляет строку в Google Таблицу."""
    if not MEMO_SCRIPT_URL:
        return None, "MEMO_SCRIPT_URL не задан в .env"
    try:
        payload = {
            "action": "upload_and_log",
            "number": number,
            "purpose": purpose,
            "date": date_str,
            "target_date": target_date,
            "room": room,
            "filename": filename,
            "file_base64": base64.b64encode(doc_bytes).decode("ascii"),
        }
        data = _call_apps_script(payload, timeout=40)
        if data.get("ok"):
            return data.get("file_url"), None
        return None, data.get("error", "Неизвестная ошибка загрузки")
    except Exception as e:
        logger.error(f"Ошибка загрузки служебки в Google Drive / Sheets: {e}")
        return None, str(e)


def create_and_sync_empty_memo(
    purpose: str,
    target_date: str,
    body_text: str,
    sender_first_name: str,
    sender_last_name: str,
    sender_role: str,
    room: str = "",
) -> dict:
    """
    Полный цикл создания служебной записки:
    1. Получает следующий номер из Google Таблицы (если подключён скрипт).
    2. Генерирует .docx по фирменному бланку.
    3. Загружает файл на Google Диск и записывает строку со ссылкой в таблицу.
    """
    date_str = datetime.now().strftime("%d.%m.%Y")
    memo_number, num_err = get_next_memo_number()

    doc_bytes = generate_memo_from_blank(
        memo_number=memo_number,
        date_str=date_str,
        body_text=body_text,
        sender_first_name=sender_first_name,
        sender_last_name=sender_last_name,
        sender_role=sender_role,
    )

    safe_purpose = sanitize_filename(purpose)
    if memo_number is not None:
        filename = f"_{safe_purpose} {memo_number}.docx"
    else:
        filename = f"_{safe_purpose}_{date_str}.docx"

    file_url = None
    sync_error = num_err
    google_synced = False

    if MEMO_SCRIPT_URL and memo_number is not None:
        file_url, upload_err = upload_memo_and_log(
            number=memo_number,
            purpose=purpose,
            date_str=date_str,
            target_date=target_date,
            room=room,
            filename=filename,
            doc_bytes=doc_bytes,
        )
        if file_url:
            google_synced = True
            sync_error = None
        else:
            sync_error = upload_err

    return {
        "filename": filename,
        "doc_bytes": doc_bytes,
        "memo_number": memo_number,
        "date_str": date_str,
        "file_url": file_url,
        "google_synced": google_synced,
        "google_error": sync_error,
    }


def create_and_sync_room_memo(
    title: str,
    fio_full: str,
    room: str,
    address: str,
    target_date: str,
    time_range: str,
    purpose: str,
    sender_first_name: str,
    sender_last_name: str,
    sender_role: str,
) -> dict:
    """
    Полный цикл создания служебной записки на бронь кабинета:
    1. Получает следующий номер из Google Таблицы.
    2. Формирует текст по шаблону (с целью purpose) и заполняет фирменный бланк.
    3. Загружает файл на Google Диск (название из title) и записывает строку в таблицу (в 'На что' идёт title).
    """
    date_str = datetime.now().strftime("%d.%m.%Y")
    memo_number, num_err = get_next_memo_number()

    body_text = build_room_memo_body(
        fio_full=fio_full,
        room=room,
        address=address,
        target_date=target_date,
        time_range=time_range,
        purpose=purpose,
    )
    signature_name = format_signature_from_full_fio(fio_full, sender_first_name, sender_last_name)

    doc_bytes = generate_memo_from_blank(
        memo_number=memo_number,
        date_str=date_str,
        body_text=body_text,
        sender_first_name=sender_first_name,
        sender_last_name=sender_last_name,
        sender_role=sender_role,
        signature_override=signature_name,
    )

    safe_title = sanitize_filename(title)
    if memo_number is not None:
        filename = f"_{safe_title} {memo_number}.docx"
    else:
        filename = f"_{safe_title}_{date_str}.docx"

    file_url = None
    sync_error = num_err
    google_synced = False

    if MEMO_SCRIPT_URL and memo_number is not None:
        file_url, upload_err = upload_memo_and_log(
            number=memo_number,
            purpose=title,
            date_str=date_str,
            target_date=target_date,
            room=room,
            filename=filename,
            doc_bytes=doc_bytes,
        )
        if file_url:
            google_synced = True
            sync_error = None
        else:
            sync_error = upload_err

    return {
        "filename": filename,
        "doc_bytes": doc_bytes,
        "memo_number": memo_number,
        "date_str": date_str,
        "file_url": file_url,
        "google_synced": google_synced,
        "google_error": sync_error,
        "body_text": body_text,
    }
