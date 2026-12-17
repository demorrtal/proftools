import base64
import io
import json
import logging
import os
from datetime import datetime
import requests
from docx import Document
from docx.shared import Pt, Cm
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from config import GEMINI_API_KEY, GEMINI_MODEL, MEMO_SCRIPT_URL, MEMO_SCRIPT_SECRET

logger = logging.getLogger(__name__)

TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
PROTOCOL_LOGO_PATH = os.path.join(TEMPLATES_DIR, "prof_logo.png")

MONTHS_GENITIVE = {
    1: "января", 2: "февраля", 3: "марта", 4: "апреля",
    5: "мая", 6: "июня", 7: "июля", 8: "августа",
    9: "сентября", 10: "октября", 11: "ноября", 12: "декабря",
}


def _format_initials_surname(user: dict) -> str:
    """Форматирует участника из БД в 'О.А. Соколенко' или 'О. Соколенко'."""
    first = (user.get("first_name") or "").strip()
    last = (user.get("last_name") or "").strip()
    patr = (user.get("patronymic") or "").strip()
    if first and patr and last:
        return f"{first[0].upper()}.{patr[0].upper()}. {last}"
    if first and last:
        return f"{first[0].upper()}. {last}"
    return f"{first} {last}".strip()


def _format_spaced_initials_surname(user: dict) -> str:
    """Форматирует участника для подписи внизу: 'О. А. Соколенко'."""
    first = (user.get("first_name") or "").strip()
    last = (user.get("last_name") or "").strip()
    patr = (user.get("patronymic") or "").strip()
    if first and patr and last:
        return f"{first[0].upper()}. {patr[0].upper()}. {last}"
    if first and last:
        return f"{first[0].upper()}. {last}"
    return f"{first} {last}".strip()


def _gemini_request(parts: list[dict], response_mime_type: str | None = None, timeout: int = 120) -> str:
    """Выполняет запрос к Gemini API (Google AI Studio) без сторонних SDK."""
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY не указан в файле .env")

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    )
    payload: dict = {"contents": [{"parts": parts}]}
    if response_mime_type:
        payload["generationConfig"] = {"responseMimeType": response_mime_type}

    resp = requests.post(url, json=payload, timeout=timeout)
    if resp.status_code != 200:
        raise RuntimeError(f"Gemini API HTTP {resp.status_code}: {resp.text[:300]}")

    data = resp.json()
    candidates = data.get("candidates") or []
    if not candidates:
        raise RuntimeError(f"Пустой ответ Gemini API: {str(data)[:200]}")

    out_parts = candidates[0].get("content", {}).get("parts", [])
    text = "".join(p.get("text", "") for p in out_parts).strip()
    if not text:
        raise RuntimeError("Gemini вернул пустой текст")
    return text


def transcribe_audio_with_gemini(audio_bytes: bytes, mime_type: str = "audio/ogg") -> str:
    """Расшифровывает голосовое сообщение или аудиофайл в текст через Gemini API."""
    audio_b64 = base64.b64encode(audio_bytes).decode("ascii")
    prompt = (
        "Сделай точную дословную расшифровку этой аудиозаписи собрания профбюро на русском языке. "
        "Разделяй реплики разных участников абзацами, исправляй только очевидные оговорки, "
        "сохраняй все имена, даты, цифры и принятые решения. Не добавляй лишних комментариев от себя."
    )
    parts = [
        {"text": prompt},
        {"inline_data": {"mime_type": mime_type, "data": audio_b64}},
    ]
    return _gemini_request(parts, timeout=180)


def generate_protocol_sections_with_gemini(
    agenda: str,
    meeting_time: str,
    meeting_place: str,
    team_members: list[dict],
    transcript: str | None = None,
) -> dict:
    """
    Генерирует структурированное содержание протокола собрания профбюро через Gemini API.
    Если передан transcript — опирается строго на расшифровку.
    Если transcript=None — догенерирует реалистичный ход обсуждения по повестке.
    """
    team_lines = []
    for u in team_members:
        patr = f" {u['patronymic']}" if u.get("patronymic") else ""
        team_lines.append(f"- {u['role']}: {u['last_name']} {u['first_name']}{patr}")
    team_str = "\n".join(team_lines) if team_lines else "Состав профбюро ПРОФ.ИСПО"

    if transcript:
        mode_instruction = (
            "Заполни протокол СТРОГО на основе приложенной расшифровки собрания. "
            "Пиши максимально кратко — НЕ расписывай подробно, передавай только самую основную суть: "
            "кто выступал и какое решение приняли (1–2 коротких предложения на пункт, без воды).\n\n"
            f"РАСШИФРОВКА СОБРАНИЯ:\n{transcript}"
        )
    else:
        mode_instruction = (
            "На основе повестки дня и состава команды кратко и официально оформи ход собрания профбюро. "
            "Пиши максимально лаконично — НЕ расписывай подробно, только самую основную суть "
            "(1–2 коротких предложения на каждый пункт: кто доложил и что решили, без воды и лишних деталей)."
        )

    prompt = (
        "Ты — секретарь студенческого профбюро ПРОФ.ИСПО. Заполни блоки «Слушали:» для протокола собрания.\n"
        "ВАЖНОЕ ПРАВИЛО: подробности не нужны — пиши кратко, только самую главную суть (1–2 предложения на пункт).\n\n"
        f"Дата/время собрания: {meeting_time}\n"
        f"Место проведения: {meeting_place}\n"
        f"Участники профбюро:\n{team_str}\n\n"
        f"ПОВЕСТКА СОБРАНИЯ:\n{agenda}\n\n"
        f"{mode_instruction}\n\n"
        "Верни ответ СТРОГО в формате JSON:\n"
        "{\n"
        '  "agenda_items": [\n'
        "    {\n"
        '      "number": 1,\n'
        '      "title": "Формулировка вопроса повестки",\n'
        '      "heard_block": "Кратко (1–2 предложения): ФИО доложил(а) по вопросу ... Решили: ..."\n'
        "    }\n"
        "  ]\n"
        "}\n"
    )

    raw_json = _gemini_request([{"text": prompt}], response_mime_type="application/json", timeout=120)
    try:
        parsed = json.loads(raw_json)
        if isinstance(parsed, dict) and "agenda_items" in parsed:
            return parsed
    except Exception as e:
        logger.warning(f"Не удалось распарсить JSON от Gemini: {e}. Сырой ответ: {raw_json[:300]}")
    raise RuntimeError("Не удалось разобрать структурированный ответ от ИИ")


def _build_fallback_protocol_data(agenda: str) -> dict:
    """Базовая структура протокола (если GEMINI_API_KEY ещё не указан)."""
    lines = [l.strip() for l in agenda.splitlines() if l.strip()]
    items = []
    for idx, line in enumerate(lines, 1):
        clean_title = line.lstrip("0123456789.) ").strip() or line
        items.append({
            "number": idx,
            "title": clean_title,
            "heard_block": f"По вопросу «{clean_title}» выступил(а) ответственный руководитель. Информация принята к сведению, план действий утверждён.",
        })
    return {"agenda_items": items}


def _set_table_borders(table):
    """Добавляет аккуратные тонкие границы таблице шапки протокола."""
    tblPr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), "000000")
        borders.append(el)
    tblPr.append(borders)


def build_protocol_docx(
    agenda: str,
    protocol_data: dict,
    team_members: list[dict],
    protocol_number: str = "___",
) -> bytes:
    """
    Формирует .docx протокол заседания профбюро ПРОФ.ИСПО
    точно по утверждённому образцу (логотип, таблица шапки, блоки 'Слушали:', голосование и подпись).
    """
    doc = Document()

    for section in doc.sections:
        section.top_margin = Cm(1.5)
        section.bottom_margin = Cm(1.8)
        section.left_margin = Cm(2.5)
        section.right_margin = Cm(1.5)

    normal = doc.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(12)

    def add_p(text: str = "", bold: bool = False, align=WD_ALIGN_PARAGRAPH.LEFT, space_before: float = 0, space_after: float = 4, size: float = 12):
        p = doc.add_paragraph()
        p.alignment = align
        p.paragraph_format.space_before = Pt(space_before)
        p.paragraph_format.space_after = Pt(space_after)
        p.paragraph_format.line_spacing = 1.15
        if text:
            r = p.add_run(text)
            r.bold = bold
            r.font.name = "Times New Roman"
            r.font.size = Pt(size)
        return p

    # 1. Логотип ПРОФ.ИСПО
    if os.path.isfile(PROTOCOL_LOGO_PATH):
        logo_p = doc.add_paragraph()
        logo_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        logo_p.paragraph_format.space_after = Pt(6)
        logo_p.add_run().add_picture(PROTOCOL_LOGO_PATH, width=Cm(14.5))

    # 2. Таблица шапки организации
    table = doc.add_table(rows=2, cols=1)
    table.autofit = True
    _set_table_borders(table)
    header_rows = [
        "Первичная профсоюзная организация обучающихся СПбПУ Петра Великого Общероссийского профсоюза образования",
        "Профсоюзная организация Института среднего профессионального образования",
    ]
    for idx, text in enumerate(header_rows):
        cell = table.cell(idx, 0)
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(2)
        p.paragraph_format.space_after = Pt(2)
        r = p.add_run(text)
        r.font.name = "Times New Roman"
        r.font.size = Pt(11)

    # 3. Заголовок и дата
    now = datetime.now()
    month_gen = MONTHS_GENITIVE[now.month]
    add_p("ПРОТОКОЛ ЗАСЕДАНИЯ", bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_before=10, space_after=2, size=14)
    add_p("заседания профбюро ПРОФ.ИСПО", bold=False, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2, size=12)
    add_p(f"№ {protocol_number} от {now.day} «{month_gen}» {now.year} г.", align=WD_ALIGN_PARAGRAPH.CENTER, space_after=10, size=12)

    # Определяем Председателя, Секретаря и список присутствующих из БД
    chairman_short = "О.А. Соколенко"
    chairman_spaced = "О. А. Соколенко"
    chairman_last_first = "Соколенко Олег"
    secretary_short = "Л.В. Петлеван"
    attendees = []

    for u in team_members:
        short = _format_initials_surname(u)
        attendees.append(short)
        if u.get("role") == "Председатель":
            chairman_short = short
            chairman_spaced = _format_spaced_initials_surname(u)
            chairman_last_first = f"{u.get('last_name', '')} {u.get('first_name', '')}".strip() or chairman_last_first
        elif u.get("role") == "Секретарь":
            secretary_short = short

    add_p(f"Председательствующий — {chairman_short}, председатель ПРОФ.ИСПО.", space_after=2)
    add_p(f"Секретарь — {secretary_short}", space_after=2)
    attendees_str = ", ".join(attendees) if attendees else "члены профбюро ПРОФ.ИСПО"
    add_p(f"Присутствовали: {attendees_str}.", align=WD_ALIGN_PARAGRAPH.JUSTIFY, space_after=8)

    # 4. Повестка собрания
    add_p("Повестка собрания:", bold=True, space_after=3)
    for line in [l.strip() for l in agenda.splitlines() if l.strip()]:
        add_p(line, space_after=2)

    add_p("", space_after=4)

    # 5. Блоки «Слушали:»
    for item in protocol_data.get("agenda_items", []):
        heard_text = (item.get("heard_block") or "").strip()
        if heard_text.lower().startswith("слушали:"):
            heard_text = heard_text[len("слушали:"):].strip()
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(4)
        p.paragraph_format.line_spacing = 1.15
        r_label = p.add_run("Слушали: ")
        r_label.bold = True
        r_label.font.name = "Times New Roman"
        r_label.font.size = Pt(12)
        r_body = p.add_run(heard_text)
        r_body.font.name = "Times New Roman"
        r_body.font.size = Pt(12)

    # 6. Закрытие собрания и голосование
    votes_for = len(attendees) if attendees else "___"
    add_p(f"{chairman_last_first} поставил вопрос о закрытии собрания ПРОФ.ИСПО на голосование:", space_before=6, space_after=2)
    add_p(
        f"Результаты голосования: «за» — {votes_for} голосов; «против» — 0 голосов; «воздержались» — 0 голосов. Решение принято единогласно.",
        align=WD_ALIGN_PARAGRAPH.JUSTIFY,
        space_after=14,
    )

    # 7. Подпись Председателя
    add_p("Председатель", align=WD_ALIGN_PARAGRAPH.RIGHT, space_after=2)
    add_p(f"________________ {chairman_spaced}", align=WD_ALIGN_PARAGRAPH.RIGHT, space_after=0)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def upload_protocol_to_drive(filename: str, doc_bytes: bytes) -> tuple[str | None, str | None]:
    """Загружает готовый .docx протокола на Google Диск через Google Apps Script."""
    if not MEMO_SCRIPT_URL:
        return None, "MEMO_SCRIPT_URL не задан в .env"
    try:
        payload = {
            "action": "upload_protocol",
            "filename": filename,
            "file_base64": base64.b64encode(doc_bytes).decode("ascii"),
        }
        if MEMO_SCRIPT_SECRET:
            payload["secret"] = MEMO_SCRIPT_SECRET

        resp = requests.post(MEMO_SCRIPT_URL, json=payload, timeout=40, allow_redirects=True)
        resp.raise_for_status()
        data = resp.json()
        if data.get("ok"):
            return data.get("file_url"), None
        return None, data.get("error", "Неизвестная ошибка загрузки протокола")
    except Exception as e:
        logger.error(f"Ошибка загрузки протокола на Google Диск: {e}")
        return None, str(e)


def create_and_sync_protocol(
    agenda: str,
    meeting_time: str,
    meeting_place: str,
    team_members: list[dict],
    transcript: str | None = None,
    protocol_number: str = "___",
) -> dict:
    """
    Полный цикл создания протокола собрания:
    1. Генерирует содержание через Gemini API (по повестке или по расшифровке).
    2. Формирует .docx документ по фирменному образцу ПРОФ.ИСПО.
    3. Загружает его на Google Диск в папку протоколов.
    """
    ai_used = False
    ai_error = None

    if GEMINI_API_KEY:
        try:
            protocol_data = generate_protocol_sections_with_gemini(
                agenda=agenda,
                meeting_time=meeting_time,
                meeting_place=meeting_place,
                team_members=team_members,
                transcript=transcript,
            )
            ai_used = True
        except Exception as e:
            logger.error(f"Ошибка генерации протокола через Gemini: {e}")
            ai_error = str(e)
            protocol_data = _build_fallback_protocol_data(agenda)
    else:
        ai_error = "GEMINI_API_KEY не указан в .env"
        protocol_data = _build_fallback_protocol_data(agenda)

    doc_bytes = build_protocol_docx(
        agenda=agenda,
        protocol_data=protocol_data,
        team_members=team_members,
        protocol_number=protocol_number,
    )

    date_file = datetime.now().strftime("%d.%m.%Y")
    filename = f"Протокол_ПРОФ.ИСПО_{date_file}.docx"
    file_url, drive_err = upload_protocol_to_drive(filename, doc_bytes)

    return {
        "filename": filename,
        "doc_bytes": doc_bytes,
        "file_url": file_url,
        "drive_error": drive_err,
        "ai_used": ai_used,
        "ai_error": ai_error,
    }
