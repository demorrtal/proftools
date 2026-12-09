import io
import os
from datetime import datetime
from docx import Document
from docx.shared import Pt, Cm
from docx.enum.text import WD_ALIGN_PARAGRAPH


TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
EMPTY_TEMPLATE_PATH = os.path.join(TEMPLATES_DIR, "empty_memo.docx")


def _replace_placeholders_in_doc(doc: Document, replacements: dict[str, str]) -> None:
    """Заменяет плейсхолдеры вида {{KEY}} в параграфах и таблицах шаблона."""
    def _replace_in_paragraph(paragraph):
        full_text = paragraph.text
        updated = full_text
        for key, value in replacements.items():
            if key in updated:
                updated = updated.replace(key, value)
        if updated != full_text:
            if paragraph.runs:
                paragraph.runs[0].text = updated
                for run in paragraph.runs[1:]:
                    run.text = ""
            else:
                paragraph.text = updated

    for paragraph in doc.paragraphs:
        _replace_in_paragraph(paragraph)

    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    _replace_in_paragraph(paragraph)


def _build_default_empty_memo(
    recipient: str,
    sender_full_name: str,
    sender_role: str,
    sender_group: str,
    body_text: str,
    date_str: str,
) -> Document:
    """Создает стандартно оформленную служебную записку (.docx)."""
    doc = Document()

    # Поля страницы по стандарту оформления документов
    for section in doc.sections:
        section.top_margin = Cm(2.0)
        section.bottom_margin = Cm(2.0)
        section.left_margin = Cm(3.0)
        section.right_margin = Cm(1.5)

    # Базовый шрифт Times New Roman, 14 pt
    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Times New Roman"
    normal_style.font.size = Pt(14)

    # Шапка (справа)
    recipient_display = recipient.strip() if recipient and recipient.strip() != "-" else "___________________________"
    group_part = f", гр. {sender_group}" if sender_group and sender_group != "не указана" else ""
    sender_line = f"{sender_role}{group_part}\n{sender_full_name}"

    header_p = doc.add_paragraph()
    header_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    header_p.paragraph_format.left_indent = Cm(7.5)
    header_p.paragraph_format.space_after = Pt(18)
    header_p.paragraph_format.line_spacing = 1.15

    r_to = header_p.add_run(f"Кому: {recipient_display}\n")
    r_to.font.name = "Times New Roman"
    r_to.font.size = Pt(14)

    r_from = header_p.add_run(f"От: {sender_line}")
    r_from.font.name = "Times New Roman"
    r_from.font.size = Pt(14)

    # Заголовок документа
    title_p = doc.add_paragraph()
    title_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title_p.paragraph_format.space_before = Pt(12)
    title_p.paragraph_format.space_after = Pt(14)
    title_run = title_p.add_run("СЛУЖЕБНАЯ ЗАПИСКА")
    title_run.bold = True
    title_run.font.name = "Times New Roman"
    title_run.font.size = Pt(14)

    # Основной текст (разбиваем по абзацам)
    paragraphs = [line.strip() for line in body_text.splitlines() if line.strip()]
    if not paragraphs:
        paragraphs = [body_text.strip()]

    for text_line in paragraphs:
        body_p = doc.add_paragraph()
        body_p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        body_p.paragraph_format.first_line_indent = Cm(1.25)
        body_p.paragraph_format.space_after = Pt(6)
        body_p.paragraph_format.line_spacing = 1.15
        run = body_p.add_run(text_line)
        run.font.name = "Times New Roman"
        run.font.size = Pt(14)

    # Дата и подпись внизу
    footer_p = doc.add_paragraph()
    footer_p.paragraph_format.space_before = Pt(24)
    footer_p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    footer_run = footer_p.add_run(f"{date_str} г.\t\t\t____________ / {sender_full_name}")
    footer_run.font.name = "Times New Roman"
    footer_run.font.size = Pt(14)

    return doc


def generate_empty_memo(
    recipient: str,
    sender_full_name: str,
    sender_role: str,
    sender_group: str,
    body_text: str,
) -> tuple[str, io.BytesIO]:
    """
    Генерирует служебную записку по пустому шаблону.
    Если в папке templates/ есть файл empty_memo.docx, использует его с подстановкой плейсхолдеров:
    {{RECIPIENT}}, {{SENDER_NAME}}, {{SENDER_ROLE}}, {{SENDER_GROUP}}, {{BODY}}, {{DATE}}.
    Иначе формирует документ автоматически.
    """
    date_str = datetime.now().strftime("%d.%m.%Y")

    if os.path.isfile(EMPTY_TEMPLATE_PATH):
        doc = Document(EMPTY_TEMPLATE_PATH)
        replacements = {
            "{{RECIPIENT}}": recipient.strip() if recipient and recipient.strip() != "-" else "",
            "{{SENDER_NAME}}": sender_full_name,
            "{{SENDER_ROLE}}": sender_role,
            "{{SENDER_GROUP}}": sender_group or "",
            "{{BODY}}": body_text.strip(),
            "{{DATE}}": date_str,
        }
        _replace_placeholders_in_doc(doc, replacements)
    else:
        doc = _build_default_empty_memo(
            recipient=recipient,
            sender_full_name=sender_full_name,
            sender_role=sender_role,
            sender_group=sender_group,
            body_text=body_text,
            date_str=date_str,
        )

    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    filename = f"Служебная_записка_{date_str}.docx"
    return filename, buf
