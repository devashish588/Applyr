"""A letter or resume as a file to send: PDF or Word.

The text is the one shown in Prepare, nothing is added. One column, real text and plain
headings, which the programs companies read resumes with can follow.
"""
from __future__ import annotations

import html
import io
import re

MIME = {"pdf": "application/pdf", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


def _lines(text: str, what: str) -> list[tuple[str, str]]:
    """[(kind, text)]: name, contact, heading, entry, bullet, line or gap."""
    out: list[tuple[str, str]] = []
    section = ""
    # Characters a file can't hold (and Word would refuse to open).
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", text or "")
    for raw in text.strip().splitlines():
        s = raw.strip()
        if not s:
            if out and out[-1][0] != "gap":
                out.append(("gap", ""))
        elif what == "letter":
            out.append(("line", s))
        elif not out:
            out.append(("name", s))
        elif len(out) == 1 and not s.isupper():
            out.append(("contact", s))
        elif s.isupper() and len(s) <= 40 and s[0] not in "-•":
            section = s
            out.append(("heading", s))
        elif re.match(r"[-•*]\s+", s):
            out.append(("bullet", re.sub(r"^[-•*]\s+", "", s)))
        else:
            out.append(("entry" if re.search(r"EXPERIENCE|PROJECT|EDUCATION|INTERNSHIP", section) else "line", s))
    return out


_CSS = """body{font-family:sans-serif;font-size:10.5px;line-height:1.35}p{margin:0 0 3px 0}.letter p{margin-bottom:9px;font-size:11px;line-height:1.5}
.name{font-size:19px;font-weight:bold;margin-bottom:2px}.contact{margin-bottom:6px}.heading{font-size:11.5px;font-weight:bold;margin:9px 0 4px 0}
.entry{font-weight:bold;margin-top:4px}ul{margin:0 0 3px 0;padding-left:14px}li{margin-bottom:2px}"""


def _html(s: str) -> str:
    # Each f on its own: joined with the next letter into one sign, "workflow" is misread by resume scanners.
    return html.escape(s).replace("f", "<span>f</span>")


def pdf(text: str, what: str) -> bytes:
    import fitz  # PyMuPDF: brings letters for Indian scripts, which the standard PDF fonts lack
    body, bullets = [], False
    for kind, s in _lines(text, what):
        if (kind == "bullet") != bullets:
            body.append("</ul>" if bullets else "<ul>")
            bullets = not bullets
        if kind == "bullet":
            body.append(f"<li>{_html(s)}</li>")
        elif kind != "gap":
            body.append(f'<p class="{kind}">{_html(s)}</p>')
    if bullets:
        body.append("</ul>")
    buf = io.BytesIO()
    story = fitz.Story(f'<div class="{what}">{"".join(body)}</div>', user_css=_CSS)
    writer, page = fitz.DocumentWriter(buf), fitz.paper_rect("a4")
    more = 1
    while more:
        device = writer.begin_page(page)
        more, _ = story.place(page + (54, 48, -54, -48))
        story.draw(device)
        writer.end_page()
    writer.close()
    with fitz.open("pdf", buf.getvalue()) as doc:
        try:
            doc.subset_fonts()
        except Exception:
            pass  # only makes it smaller
        return doc.tobytes(garbage=4, deflate=True)


def docx(text: str, what: str) -> bytes:
    from docx import Document
    from docx.shared import Pt
    doc = Document()
    for s in doc.sections:
        s.left_margin = s.right_margin = Pt(54)
        s.top_margin = s.bottom_margin = Pt(48)
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = "Calibri", Pt(11)
    for kind, s in _lines(text, what):
        if kind == "gap":
            continue
        p = doc.add_paragraph(style="List Bullet" if kind == "bullet" else None)
        run = p.add_run(s)
        p.paragraph_format.space_after = Pt(9 if what == "letter" else 2)
        if kind in ("name", "heading", "entry"):
            run.bold = True
        if kind == "name":
            run.font.size = Pt(18)
        if kind == "heading":
            p.paragraph_format.space_before = Pt(9)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def make(text: str, what: str, kind: str) -> bytes:
    return {"pdf": pdf, "docx": docx}[kind](text, what)
