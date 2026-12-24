import base64
import io
import json
import logging
import os
import re
from datetime import datetime
import requests
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, Twips
from docx.text.paragraph import Paragraph

from config import GEMINI_API_KEY, GEMINI_MODEL, MEMO_SCRIPT_URL, MEMO_SCRIPT_SECRET, ROLES
from memos import ROLE_TITLES

logger = logging.getLogger(__name__)

TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
BLANK_PROTOCOL_PATH = os.path.join(TEMPLATES_DIR, "blank_protocol.docx")

MONTHS_GENITIVE = {
    1: "января", 2: "февраля", 3: "марта", 4: "апреля",
    5: "мая", 6: "июня", 7: "июля", 8: "августа",
    9: "сентября", 10: "октября", 11: "ноября", 12: "декабря",
}


def _cap_word(s: str) -> str:
    s = (s or "").strip()
    if not s:
        return ""
    return s[0].upper() + s[1:]


def sort_team_by_roles(team_members: list[dict]) -> list[dict]:
    """Сортирует состав профбюро в официальном порядке должностей."""
    role_order = {role: idx for idx, role in enumerate(ROLES)}
    return sorted(
        team_members,
        key=lambda u: (role_order.get(u.get("role", ""), 999), (u.get("last_name") or "").lower()),
    )


def format_initials_surname(user: dict) -> str:
    """Форматирует участника из БД в 'О.А. Соколенко' или 'С. Покровская'."""
    first = _cap_word(user.get("first_name") or "")
    last = _cap_word(user.get("last_name") or "")
    patr = _cap_word(user.get("patronymic") or "")
    if first and patr and last:
        return f"{first[0]}.{patr[0]}. {last}"
    if first and last:
        return f"{first[0]}. {last}"
    return f"{first} {last}".strip()


def format_spaced_initials_surname(user: dict) -> str:
    """Форматирует участника для подписи внизу: 'О. А. Соколенко'."""
    first = _cap_word(user.get("first_name") or "")
    last = _cap_word(user.get("last_name") or "")
    patr = _cap_word(user.get("patronymic") or "")
    if first and patr and last:
        return f"{first[0]}. {patr[0]}. {last}"
    if first and last:
        return f"{first[0]}. {last}"
    return f"{first} {last}".strip()


def format_last_first(user: dict) -> str:
    """Форматирует участника в 'Соколенко Олег'."""
    first = _cap_word(user.get("first_name") or "")
    last = _cap_word(user.get("last_name") or "")
    return f"{last} {first}".strip()


def _pluralize_votes(n: int) -> str:
    """Склоняет слово 'голос' по образцу протоколов ПРОФ.ИСПО ('нет голосов', '1 голос', '7 голосов')."""
    if n <= 0:
        return "нет голосов"
    rem100 = n % 100
    rem10 = n % 10
    if 11 <= rem100 <= 14:
        return f"{n} голосов"
    if rem10 == 1:
        return f"{n} голос"
    if 2 <= rem10 <= 4:
        return f"{n} голоса"
    return f"{n} голосов"


def format_votes_summary(votes_for: int, votes_against: int = 0, votes_abstained: int = 0) -> str:
    """Формирует строку результатов голосования точно по образцу ПРОФ.ИСПО."""
    v_for = max(0, int(votes_for))
    v_against = max(0, int(votes_against))
    v_abstained = max(0, int(votes_abstained))

    if v_for > 0 and v_against == 0 and v_abstained == 0:
        decision = "Решение принято единогласно."
    elif v_for > v_against:
        decision = "Решение принято большинством голосов."
    else:
        decision = "Решение не принято."

    return (
        f"«за» — {_pluralize_votes(v_for)}; "
        f"«против» — {_pluralize_votes(v_against)}; "
        f"«воздержались» — {_pluralize_votes(v_abstained)}. "
        f"{decision}"
    )


def _parse_meeting_date(date_str: str | None) -> datetime:
    raw = (date_str or "").strip()
    if not raw:
        return datetime.now()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return datetime.now()


# ==========================================
# GEMINI API (РАСШИФРОВКА АУДИО И РАЗБОР)
# ==========================================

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
        "Сделай точную дословную расшифровку этой аудиозаписи заседания профбюро ПРОФ.ИСПО на русском языке. "
        "Разделяй реплики разных участников абзацами, исправляй только очевидные оговорки, "
        "сохраняй все имена, фамилии, даты, цифры, названия отделов/мероприятий и результаты голосований. "
        "Не добавляй комментариев от себя."
    )
    parts = [
        {"text": prompt},
        {"inline_data": {"mime_type": mime_type, "data": audio_b64}},
    ]
    return _gemini_request(parts, timeout=180)


def parse_transcript_to_protocol_items(
    transcript: str,
    team_members: list[dict],
    attendees_count: int,
    agenda_hint: str | None = None,
) -> dict:
    """
    Анализирует расшифровку собрания через Gemini API и формирует структуру протокола
    строго в официальном стиле протоколов ПРОФ.ИСПО с использованием НОВОГО состава профбюро из БД.
    """
    sorted_team = sort_team_by_roles(team_members)
    team_lines = []
    for u in sorted_team:
        role = u.get("role", "")
        official_role = ROLE_TITLES.get(role, role)
        lf = format_last_first(u)
        patr = f" {_cap_word(u['patronymic'])}" if u.get("patronymic") else ""
        team_lines.append(f"- {lf}{patr} — {role} ({official_role})")
    team_str = "\n".join(team_lines) if team_lines else "Состав профбюро ПРОФ.ИСПО"

    agenda_block = (
        f"ОРИЕНТИРОВОЧНАЯ ПОВЕСТКА СОБРАНИЯ (если указана):\n{agenda_hint.strip()}\n\n"
        if (agenda_hint and agenda_hint.strip())
        else "Повестка заранее не задана — выдели логичные пункты повестки прямо из расшифровки (последним пунктом при необходимости может быть «Разное.»).\n\n"
    )

    prompt = (
        "Ты — секретарь студенческого профбюро ПРОФ.ИСПО (СПбПУ Петра Великого). "
        "Твоя задача — строго по приложенной расшифровке заседания оформить протокол собрания "
        "в официальном стиле реальных протоколов ПРОФ.ИСПО.\n\n"
        "АКТУАЛЬНЫЙ СОСТАВ ПРОФБЮРО (используй ТОЛЬКО этих людей и их актуальные должности, "
        "сопоставляя имена/отделы из расшифровки с этим списком):\n"
        f"{team_str}\n\n"
        f"Количество присутствующих участников с правом голоса: {attendees_count}\n\n"
        f"{agenda_block}"
        "ТРЕБОВАНИЯ К СТИЛЮ (как в утверждённых образцах ПРОФ.ИСПО):\n"
        "1. В каждом пункте «Слушали:» начинай с «Фамилия Имя» выступающего и официального глагола "
        "(«проинформировал(а) о…», «доложил(а) информацию о…», «отчитался(ась) о…», «сообщил(а) о…», «озвучил(а)…»). "
        "Если в повестке рядом с пунктом указано `[Выступающий: ...]`, обязательно используй СТРОГО этого выступающего для данного пункта (и НЕ включай тег `[Выступающий: ...]` в итоговый `agenda_title`).\n"
        "2. Пиши чётко, официально-деловым стилем, без воды, но сохраняй все важные факты, даты, числа, сроки и решения из расшифровки.\n"
        "3. Если по конкретному пункту в расшифровке реально ставился вопрос на голосование — заполни поле `vote` "
        "(иначе `vote: null`). Если результаты голосования явно не названы, но решение принято всеми, укажи `votes_for` = "
        f"{attendees_count}, `votes_against` = 0, `votes_abstained` = 0.\n"
        "4. НЕ добавляй в список пунктов закрытие собрания — закрытие собрания оформляется отдельно внизу документа.\n\n"
        "РАСШИФРОВКА ЗАСЕДАНИЯ:\n"
        f"{transcript.strip()}\n\n"
        "Верни ответ СТРОГО в формате JSON:\n"
        "{\n"
        '  "items": [\n'
        "    {\n"
        '      "agenda_title": "Краткая формулировка вопроса повестки (например: Отчет о работе event-отдела.)",\n'
        '      "speaker": "Фамилия Имя выступающего из списка выше",\n'
        '      "body": "Официальный текст блока Слушали (можно несколько абзацев через \\n). Начинай с Фамилия Имя доложил(а)...",\n'
        '      "vote": null\n'
        "    }\n"
        "  ],\n"
        '  "closing_vote": {\n'
        f'    "votes_for": {attendees_count},\n'
        '    "votes_against": 0,\n'
        '    "votes_abstained": 0\n'
        "  }\n"
        "}\n"
        "Если по пункту было голосование, `vote` должен иметь вид:\n"
        '{"question": "Фамилия Имя поставил(а) вопрос на голосование о ...:", "votes_for": 11, "votes_against": 0, "votes_abstained": 0}\n'
    )

    raw_json = _gemini_request([{"text": prompt}], response_mime_type="application/json", timeout=150)
    try:
        parsed = json.loads(raw_json)
        if isinstance(parsed, dict) and isinstance(parsed.get("items"), list) and parsed["items"]:
            cleaned_items = []
            for it in parsed["items"]:
                if not isinstance(it, dict):
                    continue
                agenda_title = str(it.get("agenda_title") or "").strip()
                body = str(it.get("body") or "").strip()
                speaker = str(it.get("speaker") or "").strip()
                vote_raw = it.get("vote")
                vote_obj = None
                if isinstance(vote_raw, dict) and (vote_raw.get("question") or vote_raw.get("votes_for") is not None):
                    vote_obj = {
                        "question": str(vote_raw.get("question") or "").strip(),
                        "votes_for": int(vote_raw.get("votes_for") if vote_raw.get("votes_for") is not None else attendees_count),
                        "votes_against": int(vote_raw.get("votes_against") or 0),
                        "votes_abstained": int(vote_raw.get("votes_abstained") or 0),
                    }
                if agenda_title or body:
                    cleaned_items.append({
                        "agenda_title": agenda_title or "Обсуждение вопроса.",
                        "speaker": speaker,
                        "body": body,
                        "vote": vote_obj,
                    })
            closing = parsed.get("closing_vote") if isinstance(parsed.get("closing_vote"), dict) else {}
            return {
                "items": cleaned_items,
                "closing_vote": {
                    "votes_for": int(closing.get("votes_for") if closing.get("votes_for") is not None else attendees_count),
                    "votes_against": int(closing.get("votes_against") or 0),
                    "votes_abstained": int(closing.get("votes_abstained") or 0),
                },
            }
    except Exception as e:
        logger.warning(f"Не удалось распарсить JSON от Gemini: {e}. Сырой ответ: {raw_json[:300]}")
    raise RuntimeError("Не удалось разобрать структурированный ответ от ИИ")


def generate_protocol_items_from_agenda(
    agenda: str,
    team_members: list[dict],
    attendees_count: int,
) -> dict:
    """
    Генерирует структурированные пункты протокола строго по повестке собрания
    в официальном стиле ПРОФ.ИСПО с использованием НОВОГО состава профбюро из БД.
    """
    sorted_team = sort_team_by_roles(team_members)
    team_lines = []
    for u in sorted_team:
        role = u.get("role", "")
        official_role = ROLE_TITLES.get(role, role)
        lf = format_last_first(u)
        patr = f" {_cap_word(u['patronymic'])}" if u.get("patronymic") else ""
        team_lines.append(f"- {lf}{patr} — {role} ({official_role})")
    team_str = "\n".join(team_lines) if team_lines else "Состав профбюро ПРОФ.ИСПО"

    prompt = (
        "Ты — секретарь студенческого профбюро ПРОФ.ИСПО (СПбПУ Петра Великого). "
        "На основе повестки дня и актуального состава профбюро кратко и официально оформи ход собрания "
        "в стиле реальных протоколов ПРОФ.ИСПО.\n\n"
        "АКТУАЛЬНЫЙ СОСТАВ ПРОФБЮРО (распределяй доклады строго по профилю должностей):\n"
        f"{team_str}\n\n"
        f"Количество присутствующих участников с правом голоса: {attendees_count}\n\n"
        f"ПОВЕСТКА СОБРАНИЯ:\n{agenda.strip()}\n\n"
        "ТРЕБОВАНИЯ К СТИЛЮ:\n"
        "1. Сохрани все пункты повестки по порядку (если рядом с пунктом указано `[Выступающий: ...]`, убери этот тег из `agenda_title`, но используй СТРОГО этого выступающего в данном пункте).\n"
        "2. В каждом блоке «Слушали:» начинай с «Фамилия Имя» соответствующего ответственного из списка выше "
        "и официального глагола («проинформировал(а) о…», «доложил(а) информацию о…», «отчитался(ась) о…», «сообщил(а)…»).\n"
        "3. Пиши максимально лаконично и по делу — без лишней воды (1–3 чётких официальных предложения на пункт: "
        "что доложено и какое решение принято).\n"
        "4. Если пункт явно подразумевает утверждение/голосование (например, назначение, закупка, утверждение положения/даты) — "
        f"добавь `vote` с `votes_for: {attendees_count}, votes_against: 0, votes_abstained: 0`, иначе `vote: null`.\n"
        "5. НЕ добавляй пункт о закрытии собрания — он формируется отдельно.\n\n"
        "Верни ответ СТРОГО в формате JSON:\n"
        "{\n"
        '  "items": [\n'
        "    {\n"
        '      "agenda_title": "Формулировка вопроса повестки",\n'
        '      "speaker": "Фамилия Имя выступающего из списка выше",\n'
        '      "body": "Краткий официальный текст блока Слушали (Фамилия Имя доложил(а)...)",\n'
        '      "vote": null\n'
        "    }\n"
        "  ],\n"
        '  "closing_vote": {\n'
        f'    "votes_for": {attendees_count},\n'
        '    "votes_against": 0,\n'
        '    "votes_abstained": 0\n'
        "  }\n"
        "}\n"
    )

    raw_json = _gemini_request([{"text": prompt}], response_mime_type="application/json", timeout=120)
    try:
        parsed = json.loads(raw_json)
        if isinstance(parsed, dict) and isinstance(parsed.get("items"), list) and parsed["items"]:
            cleaned_items = []
            for it in parsed["items"]:
                if not isinstance(it, dict):
                    continue
                agenda_title = str(it.get("agenda_title") or "").strip()
                body = str(it.get("body") or "").strip()
                speaker = str(it.get("speaker") or "").strip()
                vote_raw = it.get("vote")
                vote_obj = None
                if isinstance(vote_raw, dict) and (vote_raw.get("question") or vote_raw.get("votes_for") is not None):
                    vote_obj = {
                        "question": str(vote_raw.get("question") or "").strip(),
                        "votes_for": int(vote_raw.get("votes_for") if vote_raw.get("votes_for") is not None else attendees_count),
                        "votes_against": int(vote_raw.get("votes_against") or 0),
                        "votes_abstained": int(vote_raw.get("votes_abstained") or 0),
                    }
                if agenda_title or body:
                    cleaned_items.append({
                        "agenda_title": agenda_title or "Обсуждение вопроса.",
                        "speaker": speaker,
                        "body": body,
                        "vote": vote_obj,
                    })
            closing = parsed.get("closing_vote") if isinstance(parsed.get("closing_vote"), dict) else {}
            return {
                "items": cleaned_items,
                "closing_vote": {
                    "votes_for": int(closing.get("votes_for") if closing.get("votes_for") is not None else attendees_count),
                    "votes_against": int(closing.get("votes_against") or 0),
                    "votes_abstained": int(closing.get("votes_abstained") or 0),
                },
            }
    except Exception as e:
        logger.warning(f"Не удалось распарсить JSON от Gemini (по повестке): {e}. Сырой ответ: {raw_json[:300]}")
    raise RuntimeError("Не удалось разобрать структурированный ответ от ИИ")


# ==========================================
# ФОРМИРОВАНИЕ DOCX ПО ОФИЦИАЛЬНОМУ БЛАНКУ
# ==========================================

def _set_run_font(run, size_pt: float = 14.0, bold: bool = False, italic: bool = False):
    run.bold = bold
    run.italic = italic
    run.font.name = "Times New Roman"
    run.font.size = Pt(size_pt)
    rPr = run._r.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.insert(0, rFonts)
    for attr in ("ascii", "hAnsi", "cs", "eastAsia"):
        rFonts.set(qn(f"w:{attr}"), "Times New Roman")


def _configure_para(
    para: Paragraph,
    align=WD_ALIGN_PARAGRAPH.LEFT,
    line_spacing: float = 1.5,
    space_before: float = 0,
    space_after: float = 0,
    left_twips: int | None = None,
    hanging_twips: int | None = None,
    first_line_twips: int | None = None,
):
    para.alignment = align
    pf = para.paragraph_format
    pf.line_spacing = line_spacing
    pf.space_before = Pt(space_before)
    pf.space_after = Pt(space_after)
    if left_twips is not None:
        pf.left_indent = Twips(left_twips)
    if hanging_twips is not None:
        pf.first_line_indent = Twips(-hanging_twips)
    elif first_line_twips is not None:
        pf.first_line_indent = Twips(first_line_twips)


def _insert_para_after(anchor_para: Paragraph) -> Paragraph:
    new_p = OxmlElement("w:p")
    anchor_para._p.addnext(new_p)
    return Paragraph(new_p, anchor_para._parent)


def _replace_para_text(para: Paragraph, text: str, bold: bool = False, size_pt: float = 14.0):
    """Заменяет текст параграфа, сохраняя его форматирование (выравнивание, интервал, отступы)."""
    for r in list(para.runs):
        r._r.getparent().remove(r._r)
    run = para.add_run(text)
    _set_run_font(run, size_pt=size_pt, bold=bold)


def _replace_vote_para(para: Paragraph, votes_for: int, votes_against: int, votes_abstained: int):
    for r in list(para.runs):
        r._r.getparent().remove(r._r)
    r_label = para.add_run("Результаты голосования: ")
    _set_run_font(r_label, size_pt=14.0, bold=True, italic=True)
    r_body = para.add_run(format_votes_summary(votes_for, votes_against, votes_abstained))
    _set_run_font(r_body, size_pt=14.0, bold=False, italic=False)


def _chairman_verb(first_name: str) -> str:
    """Выбирает род глагола 'поставил'/'поставила' по имени Председателя."""
    fn = (first_name or "").strip().lower()
    if fn.endswith(("а", "я")) and fn not in ("никита", "илья", "данила", "кузьма", "фома", "лука"):
        return "поставила"
    return "поставил"


def build_protocol_from_template(
    items: list[dict],
    team_members: list[dict],
    present_user_ids: list[int] | None = None,
    extra_attendees: list[str] | None = None,
    protocol_number: str = "",
    meeting_date: str | None = None,
    closing_votes: dict | None = None,
) -> tuple[bytes, str]:
    """
    Заполняет официальный бланк templates/blank_protocol.docx
    (логотип, таблица шапки, Times New Roman 14pt, 1.5 интервал, подпись)
    с актуальным составом профбюро из базы данных.
    Возвращает (doc_bytes, filename).
    """
    if not os.path.isfile(BLANK_PROTOCOL_PATH):
        raise FileNotFoundError(f"Файл бланка протокола не найден: {BLANK_PROTOCOL_PATH}")

    doc = Document(BLANK_PROTOCOL_PATH)
    sorted_team = sort_team_by_roles(team_members)

    # Определяем Председателя и Секретаря из актуальной БД
    chairman_user = next((u for u in sorted_team if u.get("role") == "Председатель ПРОФ.ИСПО"), None)
    secretary_user = next((u for u in sorted_team if u.get("role") == "Секретарь ПРОФ.ИСПО"), None)

    chairman_short = format_initials_surname(chairman_user) if chairman_user else "О.А. Соколенко"
    chairman_spaced = format_spaced_initials_surname(chairman_user) if chairman_user else "О. А. Соколенко"
    chairman_last_first = format_last_first(chairman_user) if chairman_user else "Соколенко Олег"
    chairman_verb = _chairman_verb(chairman_user.get("first_name", "") if chairman_user else "Олег")

    secretary_short = format_initials_surname(secretary_user) if secretary_user else "Л.В. Петлеван"
    # Если у Секретаря в БД ещё не указано отчество, но это Л. Петлеван — аккуратно оставим формат из БД
    # (или с отчеством, как только заполнит в профиле).

    # Формируем список присутствующих
    if present_user_ids is not None:
        present_set = {int(uid) for uid in present_user_ids}
        present_users = [u for u in sorted_team if int(u["user_id"]) in present_set]
    else:
        present_users = list(sorted_team)

    attendees_names = [format_initials_surname(u) for u in present_users]
    if extra_attendees:
        for guest in extra_attendees:
            g = guest.strip()
            if g:
                attendees_names.append(g)

    attendees_str = ", ".join(attendees_names) if attendees_names else "члены профбюро ПРОФ.ИСПО"
    default_votes_for = len(present_users) if present_users else len(sorted_team)

    dt = _parse_meeting_date(meeting_date)
    month_gen = MONTHS_GENITIVE[dt.month]
    num_clean = (protocol_number or "").strip() or "___"
    date_header_line = f"№{num_clean} от {dt.day} {month_gen} {dt.year} г."

    closing = closing_votes or {}
    close_for = int(closing.get("votes_for") if closing.get("votes_for") is not None else default_votes_for)
    close_against = int(closing.get("votes_against") or 0)
    close_abstained = int(closing.get("votes_abstained") or 0)

    # Находим ключевые параграфы в бланке
    agenda_header_para = None
    closing_question_para = None
    closing_vote_para = None
    chairman_sig_label_para = None

    for p in doc.paragraphs:
        t = p.text.strip()
        if t.startswith("№") and "от" in t:
            _replace_para_text(p, date_header_line, bold=False, size_pt=14.0)
        elif t.startswith("Председательствующий"):
            _replace_para_text(p, f"Председательствующий — {chairman_short}, председатель ПРОФ.ИСПО.", bold=False, size_pt=14.0)
        elif t.startswith("Секретарь"):
            _replace_para_text(p, f"Секретарь — {secretary_short}.", bold=False, size_pt=14.0)
        elif t.startswith("Присутствовали"):
            _replace_para_text(p, f"Присутствовали: {attendees_str}.", bold=False, size_pt=14.0)
        elif t.startswith("Повестка собрания"):
            agenda_header_para = p
        elif "поставил" in t and "закрытии собрания" in t:
            closing_question_para = p
            _replace_para_text(
                p,
                f"{chairman_last_first} {chairman_verb} вопрос о закрытии собрания ПРОФ.ИСПО на голосование:",
                bold=False,
                size_pt=14.0,
            )
        elif t.startswith("Результаты голосования"):
            closing_vote_para = p
            _replace_vote_para(p, close_for, close_against, close_abstained)
        elif t == "Председатель":
            chairman_sig_label_para = p

    # Обновляем ФИО подписи сразу после параграфа "Председатель"
    if chairman_sig_label_para is not None:
        next_el = chairman_sig_label_para._p.getnext()
        if next_el is not None and next_el.tag.endswith("}p"):
            sig_para = Paragraph(next_el, chairman_sig_label_para._parent)
            _replace_para_text(sig_para, chairman_spaced, bold=False, size_pt=14.0)

    # Удаляем все старые пустые строки и заглушки "Слушали:" между "Повестка собрания:" и строкой закрытия собрания
    if agenda_header_para is not None and closing_question_para is not None:
        cur = agenda_header_para._p.getnext()
        while cur is not None and cur is not closing_question_para._p:
            nxt = cur.getnext()
            cur.getparent().remove(cur)
            cur = nxt

        anchor = agenda_header_para

        # 1. Пункты повестки собрания (нумерованный список 1., 2., ...)
        for idx, item in enumerate(items, 1):
            raw_title = (item.get("agenda_title") or "").strip()
            clean_title = re.sub(r"^\d+[\.\)]\s*", "", raw_title).strip() or f"Вопрос {idx}."
            p_ag = _insert_para_after(anchor)
            _configure_para(p_ag, align=WD_ALIGN_PARAGRAPH.LEFT, line_spacing=1.5, left_twips=720, hanging_twips=360)
            r_ag = p_ag.add_run(f"{idx}. {clean_title}")
            _set_run_font(r_ag, size_pt=14.0, bold=False)
            anchor = p_ag

        # Пустая строка перед блоками "Слушали:"
        p_sp = _insert_para_after(anchor)
        _configure_para(p_sp, align=WD_ALIGN_PARAGRAPH.LEFT, line_spacing=1.5)
        anchor = p_sp

        # 2. Блоки "1. Слушали:", текст выступления и (если есть) голосование по пункту
        for idx, item in enumerate(items, 1):
            p_head = _insert_para_after(anchor)
            _configure_para(p_head, align=WD_ALIGN_PARAGRAPH.LEFT, line_spacing=1.5)
            r_head = p_head.add_run(f"{idx}. Слушали:")
            _set_run_font(r_head, size_pt=14.0, bold=True)
            anchor = p_head

            body_raw = (item.get("body") or "").strip()
            body_lines = [ln.strip() for ln in body_raw.splitlines() if ln.strip()]
            if not body_lines:
                speaker = (item.get("speaker") or "").strip()
                fallback = f"{speaker} выступил(а) по вопросу повестки." if speaker else "Вопрос рассмотрен, информация принята к сведению."
                body_lines = [fallback]

            for ln in body_lines:
                p_body = _insert_para_after(anchor)
                _configure_para(p_body, align=WD_ALIGN_PARAGRAPH.JUSTIFY, line_spacing=1.5)
                r_body = p_body.add_run(ln)
                _set_run_font(r_body, size_pt=14.0, bold=False)
                anchor = p_body

            # Если по пункту проводилось голосование
            vote = item.get("vote")
            if isinstance(vote, dict) and vote.get("enabled", True):
                q_text = (vote.get("question") or "").strip()
                if q_text:
                    p_vq = _insert_para_after(anchor)
                    _configure_para(p_vq, align=WD_ALIGN_PARAGRAPH.JUSTIFY, line_spacing=1.5)
                    r_vq = p_vq.add_run(q_text)
                    _set_run_font(r_vq, size_pt=14.0, bold=False)
                    anchor = p_vq

                p_vr = _insert_para_after(anchor)
                _configure_para(p_vr, align=WD_ALIGN_PARAGRAPH.JUSTIFY, line_spacing=1.5, space_before=4, space_after=4)
                _replace_vote_para(
                    p_vr,
                    int(vote.get("votes_for") if vote.get("votes_for") is not None else default_votes_for),
                    int(vote.get("votes_against") or 0),
                    int(vote.get("votes_abstained") or 0),
                )
                anchor = p_vr

            # Разделительный пустой абзац между пунктами
            p_gap = _insert_para_after(anchor)
            _configure_para(p_gap, align=WD_ALIGN_PARAGRAPH.LEFT, line_spacing=1.5)
            anchor = p_gap

    buf = io.BytesIO()
    doc.save(buf)
    filename = f"ПРОТОКОЛ ЗАСЕДАНИЯ ПРОФ.ИСПО {dt.strftime('%d.%m.%y')}.docx"
    return buf.getvalue(), filename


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


def create_and_sync_protocol_manual(
    items: list[dict],
    team_members: list[dict],
    present_user_ids: list[int] | None = None,
    extra_attendees: list[str] | None = None,
    protocol_number: str = "",
    meeting_date: str | None = None,
    closing_votes: dict | None = None,
) -> dict:
    """Формирует протокол по официальному бланку ПРОФ.ИСПО из структурированных пунктов и загружает на Google Диск."""
    doc_bytes, filename = build_protocol_from_template(
        items=items,
        team_members=team_members,
        present_user_ids=present_user_ids,
        extra_attendees=extra_attendees,
        protocol_number=protocol_number,
        meeting_date=meeting_date,
        closing_votes=closing_votes,
    )
    file_url, drive_err = upload_protocol_to_drive(filename, doc_bytes)
    return {
        "filename": filename,
        "doc_bytes": doc_bytes,
        "file_url": file_url,
        "drive_error": drive_err,
    }
