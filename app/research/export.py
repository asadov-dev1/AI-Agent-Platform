"""Exports of a stored research report: Markdown, DOCX and PDF.

All three render the same document model (app/research/report.py), so
they cannot disagree. Source titles and URLs come from the web and are
escaped for each format. PDF uses DejaVu Sans when installed (broad
Unicode coverage); otherwise it falls back to the built-in Helvetica,
which covers Latin-1 only -- other characters are replaced with '?'.
"""
import io
import os
import re
from xml.sax.saxutils import escape

from app.research.report import Block, build_document, render_markdown

EXPORT_FORMATS = {
    "md": ("text/markdown; charset=utf-8", "md"),
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"),
    "pdf": ("application/pdf", "pdf"),
}
_DEJAVU = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
)
_XML_BAD_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def safe_filename(title: str, ext: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", title).strip("-.")[:60] or "research-report"
    return f"{stem}.{ext}"


def to_markdown(report: dict) -> bytes:
    return render_markdown(report).encode("utf-8")


def to_docx(report: dict) -> bytes:
    from docx import Document

    document = Document()
    document.core_properties.title = report["title"][:200]
    for block in build_document(report):
        text = _XML_BAD_RE.sub("", block.text)
        if block.kind == "title":
            document.add_heading(text, level=0)
        elif block.kind == "h1":
            document.add_heading(text, level=1)
        elif block.kind == "h2":
            document.add_heading(text, level=2)
        elif block.kind == "li":
            document.add_paragraph(text, style="List Bullet")
        else:
            document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _pdf_font() -> tuple[str, str]:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    for path in _DEJAVU:
        if os.path.exists(path):
            try:
                pdfmetrics.registerFont(TTFont("ResearchSans", path))
                return "ResearchSans", "ResearchSans"
            except Exception:  # unreadable font: fall back
                break
    return "Helvetica", "Helvetica-Bold"


def to_pdf(report: dict) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import ListFlowable, ListItem, Paragraph, SimpleDocTemplate, Spacer

    font, bold = _pdf_font()
    unicode_font = font != "Helvetica"

    def clean(text: str) -> str:
        text = _XML_BAD_RE.sub("", text)
        if not unicode_font:
            text = text.encode("latin-1", errors="replace").decode("latin-1")
        return escape(text)

    body = ParagraphStyle("body", fontName=font, fontSize=10, leading=14, spaceAfter=4)
    styles = {
        "title": ParagraphStyle("t", parent=body, fontName=bold, fontSize=20, leading=24, spaceAfter=10),
        "h1": ParagraphStyle("h1", parent=body, fontName=bold, fontSize=14, leading=18, spaceBefore=10, spaceAfter=4),
        "h2": ParagraphStyle("h2", parent=body, fontName=bold, fontSize=11.5, leading=15, spaceBefore=6),
        "p": body,
    }
    story: list = []
    items: list[Block] = []

    def flush() -> None:
        if items:
            story.append(
                ListFlowable(
                    [ListItem(Paragraph(clean(i.text), body)) for i in items],
                    bulletType="bullet",
                    leftIndent=12,
                )
            )
            story.append(Spacer(1, 4))
            items.clear()

    for block in build_document(report):
        if block.kind == "li":
            items.append(block)
            continue
        flush()
        story.append(Paragraph(clean(block.text), styles[block.kind]))
    flush()
    buffer = io.BytesIO()
    SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=report["title"][:200],
    ).build(story)
    return buffer.getvalue()


def export_report(report: dict, fmt: str) -> bytes:
    if fmt == "md":
        return to_markdown(report)
    if fmt == "docx":
        return to_docx(report)
    if fmt == "pdf":
        return to_pdf(report)
    raise ValueError(f"unsupported export format: {fmt}")
