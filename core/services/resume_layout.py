"""Layout-aware resume parser.

Reads a PDF the way a person does: font size and weight mark headings and entry
titles, right-aligned text on the same row is a date, bullets start with a bullet
mark, and real hyperlinks come from the PDF's link annotations. No model, no
network, so results are the same every time; DOCX uses paragraph styles instead.

Output keys match the existing parsed_json shape (name, email, experience, ...),
plus `summary`, `headline`, `location`, `links` and `coverage`.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

# ── vocabulary ────────────────────────────────────────────────────────────────
SECTION_WORDS = [
    ("experience", r"experience|employment|work\s+history|internships?|professional\s+background|career"),
    ("projects", r"projects?|portfolio\s+projects|personal\s+work"),
    ("education", r"education|academics?|qualifications?"),
    ("skills", r"skills|technical\s+skills|tech(nology|nical)?\s+stack|technologies|core\s+competencies|tools"),
    ("summary", r"summary|profile|objective|about(\s+me)?|professional\s+summary"),
    ("certifications", r"certifications?|certificates?|licen[cs]es?|courses"),
    ("awards", r"awards?|honou?rs|achievements?|accomplishments"),
    ("publications", r"publications?|papers|research"),
    ("activities", r"leadership|activities|volunteer(ing)?|extra[- ]?curricular|positions\s+of\s+responsibility"),
    ("languages", r"languages"),
    ("interests", r"interests|hobbies"),
]
_SECTION_RES = [(k, re.compile(rf"^\W*({v})\b", re.I)) for k, v in SECTION_WORDS]

MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_ONE_DATE = rf"(?:{MONTH}\.?\s*,?\s*\d{{4}}|\d{{1,2}}[/.-]\d{{4}}|\d{{4}}[/.-]\d{{1,2}}|(?:19|20)\d{{2}})"
_PRESENT = r"(?:present|current|now|ongoing|till\s+date|to\s+date|today)"
DATE_RANGE = re.compile(
    rf"(?P<start>{_ONE_DATE})\s*(?:-|–|—|−|to|until|till|~|·|•|\ufffd|\?)\s*(?P<end>{_ONE_DATE}|{_PRESENT})"
    rf"|(?P<single>{_ONE_DATE}|{_PRESENT})", re.I)
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}

ROLE_WORDS = re.compile(
    r"\b(intern(ship)?|engineer|developer|analyst|scientist|manager|lead|consultant|designer|architect|"
    r"associate|assistant|specialist|researcher|trainee|fellow|officer|director|head|founder|co-founder|"
    r"administrator|programmer|technician|executive|coordinator|trainer|tutor|teaching|sde|swe|mle|"
    r"post-trainer|contributor|volunteer|member|president|secretary)\b", re.I)
SCHOOL_WORDS = re.compile(
    r"\b(university|institute|college|school|academy|iit|nit|iiit|bits|polytechnic|vidyalaya|campus)\b", re.I)
DEGREE_RE = re.compile(
    r"\b(b\.?\s?tech|m\.?\s?tech|b\.?\s?e\b|m\.?\s?e\b|b\.?\s?sc|m\.?\s?sc|bca|mca|mba|bba|b\.?\s?com|m\.?\s?com|"
    r"ph\.?\s?d|bachelor(?:'s)?(?:\s+of\s+\w+)?|master(?:'s)?(?:\s+of\s+\w+)?|diploma|associate(?:'s)? degree|"
    r"high school|hsc|ssc|class\s+(?:x|xii|10|12)(?:th)?|12th|10th|a-levels?|b\.?\s?a\b|m\.?\s?a\b)", re.I)
GPA_RE = re.compile(r"\b(?:c?gpa|cpi|sgpa|percentage|score)\s*[:\-]?\s*(\d{1,2}(?:\.\d{1,2})?\s*(?:/\s*\d{1,3}(?:\.\d)?|%)?)", re.I)
BULLET_RE = re.compile(r"^\s*[•●▪◦‣∙·○■□➢►▶✓✔\-–*]\s*")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE_RE = re.compile(r"(?<![\w.])\+?\d[\d\s().-]{7,}\d(?![\w.])")
URLISH = re.compile(r"(?:https?://)?(?:www\.)?[a-z0-9][\w-]*(?:\.[\w-]+)+(?:/[^\s|,;]*)?", re.I)
SEPARATORS = re.compile(r"\s+[|•·–—]\s+|\s{3,}|\t")


# ── rows ──────────────────────────────────────────────────────────────────────
@dataclass
class Row:
    text: str
    x0: float = 0.0
    x1: float = 0.0
    y: float = 0.0
    page: int = 0
    size: float = 10.0
    bold: bool = False
    italic: bool = False
    segments: List[Tuple[float, str]] = field(default_factory=list)  # (x0, text)
    links: List[str] = field(default_factory=list)
    used: bool = False

    @property
    def is_bullet(self) -> bool:
        return bool(BULLET_RE.match(self.text)) and len(self.text) > 3


def _span_text(spans) -> str:
    out, last_x1 = "", None
    for s in spans:
        t = s["text"]
        if not t:
            continue
        if last_x1 is not None and s["bbox"][0] - last_x1 > 1.2 and not out.endswith(" ") and not t.startswith(" "):
            out += " "
        out += t
        last_x1 = s["bbox"][2]
    return re.sub(r"\s+", " ", out).strip()


def rows_from_pdf(path: str) -> Tuple[List[Row], int]:
    import fitz  # PyMuPDF
    doc = fitz.open(path)
    rows: List[Row] = []
    for pno, page in enumerate(doc):
        links = [(fitz.Rect(l["from"]), l.get("uri")) for l in page.get_links() if l.get("uri")]
        raw = []
        for b in page.get_text("dict")["blocks"]:
            for ln in b.get("lines", []):
                spans = [s for s in ln["spans"] if s["text"].strip()]
                if not spans:
                    continue
                txt = _span_text(spans)
                chars = sum(len(s["text"]) for s in spans) or 1
                bold = sum(len(s["text"]) for s in spans if s["flags"] & 16 or "bold" in s["font"].lower()) / chars > 0.6
                italic = sum(len(s["text"]) for s in spans if s["flags"] & 2 or "italic" in s["font"].lower()) / chars > 0.6
                size = max(s["size"] for s in spans)
                x0, y0, x1, y1 = ln["bbox"]
                uris = [u for r, u in links if r.intersects(fitz.Rect(ln["bbox"]))]
                raw.append(Row(txt, x0, x1, (y0 + y1) / 2, pno, round(size, 1), bold, italic, [(x0, txt)], uris))
        rows.extend(_merge_same_row(raw, page.rect.width))
    pages = len(doc)
    doc.close()
    return rows, pages


def _merge_same_row(raw: List[Row], width: float) -> List[Row]:
    """Join pieces on one baseline (a title and its right-aligned date) into one row."""
    raw = _order_columns(raw, width)
    out: List[Row] = []
    for r in raw:
        prev = out[-1] if out else None
        if prev and prev.page == r.page and abs(prev.y - r.y) < 3.0 and r.x0 > prev.x1 - 1:
            prev.segments.append((r.x0, r.text))
            prev.text = f"{prev.text}   {r.text}"
            prev.x1 = r.x1
            prev.links += r.links
            prev.size = max(prev.size, r.size) if not r.italic else prev.size
            continue
        out.append(r)
    return out


def _order_columns(raw: List[Row], width: float) -> List[Row]:
    """Two-column layouts: read the left column top to bottom, then the right."""
    raw.sort(key=lambda r: (round(r.y), r.x0))
    starts = [r.x0 for r in raw if r.x0 > width * 0.38 and len(r.text) > 25]
    lefts = [r for r in raw if r.x1 < width * 0.5]
    if len(starts) > len(raw) * 0.25 and len(lefts) > len(raw) * 0.25:
        split = min(starts) - 2
        left = [r for r in raw if r.x0 < split]
        right = [r for r in raw if r.x0 >= split]
        return left + right
    return raw


def rows_from_docx(path: str) -> List[Row]:
    from docx import Document
    doc = Document(path)
    rows, y = [], 0.0
    for p in doc.paragraphs:
        txt = re.sub(r"[ \u00a0]+", " ", p.text).strip()
        if not txt:
            continue
        runs = [r for r in p.runs if r.text.strip()]
        chars = sum(len(r.text) for r in runs) or 1
        bold = sum(len(r.text) for r in runs if r.bold or (p.style and p.style.font and p.style.font.bold)) / chars > 0.6
        sizes = [r.font.size.pt for r in runs if r.font.size] or ([p.style.font.size.pt] if p.style.font.size else [11.0])
        heading = (p.style.name or "").lower().startswith(("heading", "title"))
        style_bullet = "list" in (p.style.name or "").lower()
        if style_bullet and not BULLET_RE.match(txt):
            txt = "• " + txt
        y += 12
        parts = [t for t in re.split(r"\t+", p.text) if t.strip()]
        segs = [(i * 200.0, t.strip()) for i, t in enumerate(parts)] or [(0.0, txt)]
        rows.append(Row(txt.replace("\t", "   "), 0, 500, y, 0, max(sizes) + (2 if heading else 0), bold or heading, False, segs))
    # hyperlinks
    rels = [r.target_ref for r in doc.part.rels.values() if "hyperlink" in r.reltype]
    if rows and rels:
        rows[0].links += rels
    return rows


def rows_from_text(text: str) -> List[Row]:
    rows = []
    for i, line in enumerate(l for l in text.splitlines() if l.strip()):
        line = line.strip()
        # Plain text has no bold: a line that is only a section's name is its heading.
        upper = (line.isupper() and len(line) < 40) or (section_of(line) is not None and len(line.split()) <= 3)
        rows.append(Row(line, 0, 500, i * 12.0, 0, 12.0 if upper else 10.0, upper, False, [(0.0, line)]))
    return rows


# ── helpers ───────────────────────────────────────────────────────────────────
_INLINE_SKILLS = re.compile(r"^\W*((?:technical |key |core )?skills)\s*[:–—-]\s*(\S.*)$", re.I)


def _split_inline_skills(rows: List[Row]) -> List[Row]:
    """"Skills: Python, SQL" on one line is a heading and its content, when no heading of its own exists."""
    if any(section_of(r.text) == "skills" for r in rows):
        return rows
    out: List[Row] = []
    for r in rows:
        m = _INLINE_SKILLS.match(r.text.strip())
        if m:
            for part, bold in ((m.group(1), True), (m.group(2), False)):
                out.append(Row(part, r.x0, r.x1, r.y, r.page, r.size, bold, False, [(r.x0, part)]))
        else:
            out.append(r)
    return out


def section_of(text: str) -> Optional[str]:
    t = text.strip().rstrip(":").strip()
    if ":" in t or "," in t:          # "Languages: Python, SQL" is content, not a heading
        return None
    if len(t) > 45 or len(t.split()) > 6:
        return None
    for key, rx in _SECTION_RES:
        if rx.match(t):
            return key
    return None


def _norm_date(s: str) -> Tuple[str, str]:
    """('Nov 2026', '2026-11') from many spellings; ('Present', '') for open ends."""
    s = (s or "").strip().rstrip(".,")
    if not s:
        return "", ""
    if re.fullmatch(_PRESENT, s, re.I):
        return "Present", ""
    m = re.match(rf"({MONTH})\.?\s*,?\s*(\d{{4}})", s, re.I)
    if m:
        mon = _MONTHS[m.group(1)[:3].lower()]
        return f"{m.group(1)[:3].title()} {m.group(2)}", f"{m.group(2)}-{mon:02d}"
    m = re.match(r"(\d{1,2})[/.-](\d{4})", s)
    if m and 1 <= int(m.group(1)) <= 12:
        mon = int(m.group(1))
        return f"{list(_MONTHS)[mon - 1].title()} {m.group(2)}", f"{m.group(2)}-{mon:02d}"
    m = re.match(r"(\d{4})[/.-](\d{1,2})", s)
    if m and 1 <= int(m.group(2)) <= 12:
        mon = int(m.group(2))
        return f"{list(_MONTHS)[mon - 1].title()} {m.group(1)}", f"{m.group(1)}-{mon:02d}"
    m = re.match(r"((?:19|20)\d{2})", s)
    return (m.group(1), m.group(1)) if m else (s, "")


def find_dates(text: str) -> Optional[Dict[str, str]]:
    """The last date or date range on a row (dates sit at the right edge)."""
    best = None
    for m in DATE_RANGE.finditer(text):
        best = m
    if not best:
        return None
    if best.group("start"):
        s, s_iso = _norm_date(best.group("start"))
        e, e_iso = _norm_date(best.group("end"))
    else:
        s, s_iso = _norm_date(best.group("single"))
        e, e_iso = "", ""
        if s == "Present":
            s, s_iso, e = "", "", "Present"
    return {"start_date": s, "end_date": e, "start_iso": s_iso, "end_iso": e_iso,
            "duration": f"{s} – {e}" if s and e else (s or e), "_span": best.span()}


def strip_span(text: str, span: Tuple[int, int]) -> str:
    out = (text[:span[0]] + " " + text[span[1]:]).strip()
    return re.sub(r"[\s|,–—-]+$", "", re.sub(r"\s{2,}", " ", out)).strip()


def split_parts(text: str) -> List[str]:
    return [p.strip(" ,") for p in SEPARATORS.split(text) if p and p.strip(" ,")]


def split_list(text: str) -> List[str]:
    """Comma list that keeps 'Hybrid Retrieval (BM25, RRF)' whole."""
    out, depth, cur = [], 0, ""
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        if ch in ",;|•" and depth == 0:
            if cur.strip():
                out.append(cur.strip(" ."))
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip(" ."))
    return [o for o in out if 0 < len(o) <= 60]


def _clean_bullet(text: str) -> str:
    return BULLET_RE.sub("", text).strip()


def _location_from(text: str) -> Tuple[str, str]:
    """'MedaVida (Remote)' -> ('MedaVida', 'Remote')."""
    m = re.search(r"\(([^)]{2,40})\)\s*$", text)
    if m:
        return text[:m.start()].strip(" ,"), m.group(1).strip()
    return text, ""


def _http(u: str) -> str:
    return u if u.lower().startswith(("http://", "https://")) else f"https://{u}"


# ── the parser ────────────────────────────────────────────────────────────────
class LayoutResumeParser:
    def parse_rows(self, rows: List[Row], pages: int = 1) -> Dict[str, Any]:
        rows = _split_inline_skills(rows)
        rows = [r for r in rows if r.text.strip() and not re.fullmatch(r"-*\s*page \d+.*|\d+\s*/\s*\d+", r.text.strip(), re.I)]
        if not rows:
            return {}
        sizes = Counter()
        for r in rows:
            sizes[r.size] += len(r.text)
        self.body = sizes.most_common(1)[0][0]
        self.right = max((r.x1 for r in rows), default=0.0)
        self.longest = max((len(r.text) for r in rows), default=0)

        # sections
        blocks: Dict[str, List[Row]] = {"header": []}
        order: List[str] = ["header"]
        current = "header"
        for r in rows:
            key = self._heading(r)
            if key:
                r.used = True
                current = key if key not in blocks else key
                if key not in blocks:
                    blocks[key] = []
                    order.append(key)
                continue
            blocks[current].append(r)

        out: Dict[str, Any] = {"sections_detected": [k for k in order if k != "header"]}
        out.update(self._header(blocks["header"]))
        skills_cat = self._skills(blocks.get("skills", []))
        out["skills_categorized"] = skills_cat
        out["skills"] = list(dict.fromkeys(s for v in skills_cat.values() for s in v))
        out["summary"] = " ".join(self._take(blocks.get("summary", [])))
        out["experience"] = [self._experience(e) for e in self._entries(blocks.get("experience", []))]
        out["projects"] = [self._project(e) for e in self._entries(blocks.get("projects", []))]
        edu_rows = blocks.get("education", [])
        certs = self._cert_rows(edu_rows) + self._list_rows(blocks.get("certifications", []))
        out["education"] = [self._education(e) for e in self._entries(edu_rows)]
        out["certifications"] = list(dict.fromkeys(certs))
        for extra in ("awards", "publications", "activities", "languages", "interests"):
            if blocks.get(extra):
                out[extra] = self._list_rows(blocks[extra])
        try:
            from core.services.resume_parser_service import COMMON_SKILLS
        except Exception:
            COMMON_SKILLS = []
        known = list(dict.fromkeys(out["skills"] + list(COMMON_SKILLS)))
        for e in out["experience"]:
            e["technologies_used"] = techs_in(" ".join([e["title"], e["description"]]), known)
        for p in out["projects"]:
            if not p["tech_stack"]:
                p["tech_stack"] = techs_in(p["description"], known)
            p["technologies"] = p["tech_stack"]
        # anything we never placed counts against confidence
        total = sum(len(r.text) for r in rows)
        unused = [r.text for r in rows if not r.used]
        out["coverage"] = round(100 * (1 - sum(len(t) for t in unused) / max(total, 1)), 1)
        out["unplaced_lines"] = unused[:20]
        out["total_pages"] = pages
        return out

    # headings
    def _heading(self, r: Row) -> Optional[str]:
        if r.is_bullet or len(r.text) > 45:
            return None
        key = section_of(r.text)
        if not key:
            return None
        styled = r.bold or r.size >= self.body + 0.8 or (r.text.isupper() and len(r.text) > 3)
        return key if styled else None

    # header: name, headline, contact
    def _header(self, rows: List[Row]) -> Dict[str, Any]:
        res: Dict[str, Any] = {"name": None, "headline": None, "email": None, "phone": None, "linkedin": None,
                               "github": None, "portfolio": None, "location": None, "links": []}
        if not rows:
            return res
        name_row = max(rows[:4], key=lambda r: r.size)
        name_row.used = True
        res["name"] = re.sub(r"\s+", " ", name_row.text).strip().title() if name_row.text.isupper() else name_row.text.strip()
        links = [u for r in rows for u in r.links]
        tokens: List[str] = []
        for r in rows:
            if r is name_row:
                continue
            r.used = True
            parts = split_parts(r.text) if any(c in r.text for c in "|•·") or "   " in r.text else [r.text]
            if not res["headline"] and not EMAIL_RE.search(r.text) and not PHONE_RE.search(r.text) \
                    and not URLISH.fullmatch(parts[0]) and len(parts) > 0 and not any(_is_contactish(p) for p in parts[:1]):
                res["headline"] = r.text.strip()
                continue
            tokens += parts
        for u in links:
            if u.startswith("mailto:"):
                res["email"] = res["email"] or u[7:].split("?")[0]
            elif u.startswith("tel:"):
                res["phone"] = res["phone"] or u[4:]
        for t in tokens:
            if not res["email"] and EMAIL_RE.search(t):
                res["email"] = EMAIL_RE.search(t).group(0)
                continue
            m = PHONE_RE.search(t)
            if m and 10 <= len(re.sub(r"\D", "", m.group(0))) <= 13 and not res["phone"]:
                res["phone"] = re.sub(r"\s+", " ", m.group(0)).strip()
                continue
            if URLISH.fullmatch(t.strip()) and "@" not in t:
                links.append(_http(t.strip()))
                continue
            if not res["location"] and not _is_contactish(t) and len(t) < 50:
                res["location"] = t.strip()
        for u in dict.fromkeys(links):
            if u.startswith(("mailto:", "tel:")):
                continue
            low = u.lower()
            if "linkedin.com" in low:
                res["linkedin"] = res["linkedin"] or u.rstrip("/")
            elif re.search(r"github\.com/[^/\s]+/?$", low):
                res["github"] = res["github"] or u.rstrip("/")
            elif not res["portfolio"] and "github.com" not in low:
                res["portfolio"] = u.rstrip("/")
            res["links"].append(u.rstrip("/"))
        res["links"] = list(dict.fromkeys(res["links"]))
        return res

    # skills
    def _skills(self, rows: List[Row]) -> Dict[str, List[str]]:
        cats: Dict[str, List[str]] = {}
        for text in self._take(rows, join_continuations=True):
            m = re.match(r"^([A-Za-z][\w &/+.,-]{1,40}?)\s*:\s*(.+)$", text)
            if m:
                cats.setdefault(m.group(1).strip(), []).extend(split_list(m.group(2)))
            else:
                cats.setdefault("Skills", []).extend(split_list(text))
        return {k: list(dict.fromkeys(v)) for k, v in cats.items() if v}

    def _list_rows(self, rows: List[Row]) -> List[str]:
        out = []
        for t in self._take(rows, join_continuations=True):
            out += split_list(t) if t.count(",") >= 2 and len(t) < 200 else [t]
        return out

    def _cert_rows(self, rows: List[Row]) -> List[str]:
        out = []
        for i, r in enumerate(rows):
            m = re.match(r"^\W*certifications?\s*:\s*(.+)$", r.text, re.I)
            if m:
                text = m.group(1)
                for nxt in rows[i + 1:]:
                    if nxt.is_bullet or nxt.bold or section_of(nxt.text):
                        break
                    text += " " + nxt.text
                    nxt.used = True
                r.used = True
                out += [c.strip() for c in re.split(r"\s+\|\s+|;\s*", text) if c.strip()]
        return out

    def _take(self, rows: List[Row], join_continuations: bool = False) -> List[str]:
        out: List[str] = []
        for r in rows:
            if r.used:
                continue
            r.used = True
            t = _clean_bullet(r.text)
            if join_continuations and out and not r.is_bullet and not re.match(r"^[A-Z][\w &/+.-]{1,40}:", t) \
                    and (out[-1].endswith((",", "&", "and")) or t[:1].islower()):
                out[-1] += " " + t
            else:
                out.append(t)
        return out

    # entries (a job, a project, a school)
    def _is_entry_head(self, r: Row, prev: Optional[Row]) -> bool:
        if r.is_bullet or r.used:
            return False
        if r.bold or r.size >= self.body + 0.5:
            return True
        # a plain line carrying a date at its right edge also opens an entry
        d = find_dates(r.text)
        return bool(d and len(r.segments) > 1 and len(r.text) < 140)

    def _is_plain_title(self, r: Row, prev: Optional[Row], nxt: Optional[Row], head: Row) -> bool:
        """An undecorated title between two bullets ("TaskBoard"), not the wrapped end of the
        bullet above: its first word would have fitted on that line."""
        if not (prev is not None and prev.is_bullet and nxt is not None and nxt.is_bullet and not r.is_bullet):
            return False
        if r.x0 > head.x0 + 2 or head.bold != r.bold or len(r.text) > 80 or not r.text[:1].isupper() \
                or r.text.rstrip().endswith(".") or re.search(r"(,|\b(and|or|with|using|for|of|in|to|the|a))$", prev.text.strip()):
            return False
        word = len(r.text.split()[0]) + 1
        if prev.x1 == r.x1:  # no real positions (Word and text files): go by length
            return len(prev.text) + word <= self.longest
        return prev.x1 + word * (r.x1 - r.x0) / max(len(r.text), 1) <= self.right

    def _entries(self, rows: List[Row]) -> List[Dict[str, Any]]:
        entries: List[Dict[str, Any]] = []
        cur: Optional[Dict[str, Any]] = None
        prev: Optional[Row] = None
        rows = [r for r in rows if not r.used]
        for i, r in enumerate(rows):
            head_like = self._is_entry_head(r, prev) or (cur is not None and self._is_plain_title(
                r, prev, rows[i + 1] if i + 1 < len(rows) else None, cur["head_row"]))
            # an indented line under a bullet continues that bullet, even when bold
            if head_like and cur is not None and cur["bullets"] and prev is not None and prev is not cur["head_row"] \
                    and r.x0 > cur["head_row"].x0 + 6 and not find_dates(r.text):
                head_like = False
            r.used = True
            just_opened = cur is not None and prev is cur["head_row"] and not cur["bullets"] and cur["sub"] is None
            if head_like and just_opened and not (find_dates(r.text) and find_dates(cur["head"])):
                cur["sub"] = r.text          # second line of the same entry (company, degree)
                cur["links"] += r.links
            elif head_like:
                cur = {"head": r.text, "head_row": r, "sub": None, "bullets": [], "links": list(r.links)}
                entries.append(cur)
            elif cur is None:
                cur = {"head": r.text, "head_row": r, "sub": None, "bullets": [], "links": list(r.links)}
                entries.append(cur)
            else:
                cur["links"] += r.links
                if r.is_bullet:
                    cur["bullets"].append(_clean_bullet(r.text))
                elif just_opened:
                    cur["sub"] = r.text
                elif cur["bullets"]:
                    cur["bullets"][-1] += " " + r.text.strip()
                else:
                    cur["bullets"].append(r.text.strip())
            prev = r
        return entries

    def _dates(self, e: Dict[str, Any]) -> Tuple[Dict[str, str], str, Optional[str]]:
        head, sub = e["head"], e["sub"]
        d = find_dates(head)
        if d:
            head = strip_span(head, d.pop("_span"))
        elif sub and find_dates(sub):
            d = find_dates(sub)
            sub = strip_span(sub, d.pop("_span")) or None
        return d or {"start_date": "", "end_date": "", "start_iso": "", "end_iso": "", "duration": ""}, head, sub

    def _experience(self, e: Dict[str, Any]) -> Dict[str, Any]:
        d, head, sub = self._dates(e)
        parts = split_parts(head)
        if sub:
            parts += split_parts(sub)
        if len(parts) == 1 and " at " in parts[0]:
            parts = parts[0].split(" at ", 1)
        title, company = "", ""
        roles = [p for p in parts if ROLE_WORDS.search(p)]
        if roles:
            title = roles[0]
            rest = [p for p in parts if p is not title]
            company = rest[0] if rest else ""
        elif parts:
            company, title = parts[0], (parts[1] if len(parts) > 1 else "")
        company, loc = _location_from(company)
        if not loc and len(parts) > 2:
            loc = parts[-1] if parts[-1] not in (title, company) else ""
        bullets = e["bullets"]
        return {"title": title, "role": title, "company": company, "location": loc, **d,
                "bullets": bullets, "description": "\n".join(f"• {b}" for b in bullets),
                "technologies_used": []}

    def _project(self, e: Dict[str, Any]) -> Dict[str, Any]:
        d, head, sub = self._dates(e)
        name, tech = head, []
        parts = re.split(r"\s+\|\s+", head, maxsplit=1)
        if len(parts) == 2:
            name, tech = parts[0].strip(), split_list(parts[1])
        bullets = e["bullets"] + ([sub] if sub else [])
        links = list(dict.fromkeys(e["links"]))
        gh = next((u for u in links if "github.com" in u.lower()), "")
        live = next((u for u in links if "github.com" not in u.lower()), "")
        return {"name": name, "tech_stack": tech, "technologies": tech, "date": d.get("duration", ""),
                **{k: v for k, v in d.items() if k != "duration"},
                "bullets": bullets, "description": "\n".join(f"• {b}" for b in bullets),
                "github": gh, "deployment": live, "link": live or gh}

    def _education(self, e: Dict[str, Any]) -> Dict[str, Any]:
        d, head, sub = self._dates(e)
        texts = [head] + ([sub] if sub else []) + e["bullets"]
        inst = next((t for t in texts if SCHOOL_WORDS.search(t)), head)
        deg_text = next((t for t in texts if DEGREE_RE.search(t) and t is not inst), "") or \
                   (head if DEGREE_RE.search(head) and head is not inst else "")
        degree, fieldname = "", ""
        if deg_text:
            first = split_parts(deg_text)[0]
            m = re.match(r"(.+?)\s+(?:in|of)\s+(.+)$", first)
            degree, fieldname = (m.group(1), m.group(2)) if m else (first, "")
        gpa = next((GPA_RE.search(t).group(1) for t in texts if GPA_RE.search(t)), "")
        inst_name, loc = _location_from(split_parts(inst)[0] if inst else "")
        if not loc and "," in inst_name:
            pass
        return {"institution": inst_name, "degree": degree.strip(), "field": fieldname.strip(), "cgpa": gpa.strip(),
                "location": loc, "start_year": (d.get("start_iso") or "")[:4], "end_year": (d.get("end_iso") or "")[:4]
                or ("Present" if d.get("end_date") == "Present" else ""), **d,
                "details": [t for t in texts if t not in (inst, deg_text)]}


def _is_contactish(t: str) -> bool:
    return bool(EMAIL_RE.search(t) or PHONE_RE.search(t) or URLISH.fullmatch(t.strip()))


def techs_in(text: str, known: List[str]) -> List[str]:
    """Skills named in text, matched as whole words (so 'R' never matches 'RAG')."""
    found = []
    for s in known:
        core = re.sub(r"\s*\(.*\)$", "", s).strip()
        if len(core) < 2 or len(core) > 30:
            continue
        flags = 0 if len(core) <= 3 else re.I
        if re.search(rf"(?<![\w+#.]){re.escape(core)}(?![\w+#])", text, flags):
            found.append(core)
    return list(dict.fromkeys(found))


def parse_file(path: str) -> Dict[str, Any]:
    low = path.lower()
    if low.endswith(".pdf"):
        rows, pages = rows_from_pdf(path)
    elif low.endswith((".docx", ".doc")):
        rows, pages = rows_from_docx(path), 1
    else:
        with open(path, encoding="utf-8", errors="replace") as f:
            rows, pages = rows_from_text(f.read()), 1
    return LayoutResumeParser().parse_rows(rows, pages)


def confidence(parsed: Dict[str, Any]) -> int:
    """Share of the page we placed, checked against what every resume needs."""
    if not parsed:
        return 0
    exp = parsed.get("experience") or []
    checks = [
        bool(parsed.get("name")), bool(parsed.get("email")), bool(parsed.get("phone")),
        bool(parsed.get("skills")),
        bool(exp) and all(e.get("title") and e.get("company") and e.get("start_date") for e in exp),
        bool(parsed.get("education")) and all(e.get("institution") for e in parsed["education"]),
        all(p.get("name") for p in parsed.get("projects") or []),
    ]
    return int(round(0.6 * parsed.get("coverage", 0) + 40 * sum(checks) / len(checks)))
