"""India hiring posts and walk-ins (PRD R10).

A user pastes a hiring post (LinkedIn, WhatsApp, Telegram, a newspaper ad) and
Applyr reads it with rules only, no AI:

- kind: a walk-in (an in-person interview on given dates) or a plain hiring post;
- company, role, venue, walk-in dates, contact emails, phones and links.

Then it decides whether to list it:

- a post that asks the candidate for money is dropped (registration, training,
  "security" or document fee, pay after placement);
- a walk-in is listed only with a company, a venue and a date, and dropped once
  its last date has passed;
- the post is added for whoever pasted it and nobody else (jobs.private_to);
- a site or address that doesn't look like the company's own is pointed out;
- the company must be shown to be real: a company website or a company email
  domain in the post (or the link the user adds) that resolves.

Listed posts are saved as jobs (source "walk_in" or "hiring_post") and get the
usual real-job score; job_trust.score re-reads the walk-in date from the text
every day, so a walk-in whose date has passed drops out by itself.
"""
from __future__ import annotations

import hashlib
import re
import socket
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from urllib.parse import urlparse

WALK_IN = re.compile(r"\bwalk[\s-]?ins?\b|\bwalkin\b|\bin[- ]person interviews?\b|\bface[- ]to[- ]face interviews?\b", re.I)
FREE_MAIL = ("gmail.", "yahoo.", "outlook.", "hotmail.", "rediffmail.", "ymail.", "proton", "icloud.", "live.", "aol.")
NOT_COMPANY_SITES = ("linkedin.com", "facebook.com", "instagram.com", "twitter.com", "x.com", "t.me", "telegram.",
                     "whatsapp.", "wa.me", "bit.ly", "tinyurl.", "forms.gle", "docs.google.com", "youtube.com",
                     "naukri.com", "indeed.", "glassdoor.", "shine.com", "foundit.", "apna.co", "workindia.")
PUSHY = re.compile(r"\b(limited seats|hurry|no interview|direct joining|100% (job|placement) guarantee|guaranteed job|"
                   r"earn (rs\.?|₹|inr)?\s?\d|typing job|data entry from home|part[- ]time earn)\b", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?:\+?91[\s-]?)?\b[6-9]\d{4}[\s-]?\d{5}\b")
LINK = re.compile(r"(?:https?://|www\.)[^\s<>()\"']+", re.I)

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_DAY = r"(\d{1,2})(?:st|nd|rd|th)?\b"
# "22nd - 24th December 2026", "22 to 24 Dec", "24 Dec 2026", "Dec 24, 2026", "24/12/2026"
DAY_RANGE_MONTH = re.compile(rf"\b{_DAY}\s*(?:-|–|to|&|and)\s*{_DAY}\s+{_MON}\.?,?\s*(\d{{4}})?", re.I)
DAY_MONTH = re.compile(rf"\b{_DAY}\s+{_MON}\.?,?\s*(\d{{4}})?", re.I)
MONTH_DAY = re.compile(rf"\b{_MON}\.?\s+{_DAY},?\s*(\d{{4}})?", re.I)
NUMERIC = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4}|\d{2})\b")

# "Venue: ..." at the start of a line, or after a full stop when the post lost its line breaks.
LABEL = r"(?:^|(?<=[.!|•;])\s+)\s*[*•\-]*\s*(?:{})\s*[:\-–]\s*(.*)$"
_VENUE_W = r"venue(?: details)?|address|interview venue|walk[\s-]?in (?:venue|address|at)|location"
_COMPANY_W = r"company(?: name)?|organi[sz]ation|employer|client"
_ROLE_W = r"role|position|designation|job title|job role|post|opening|hiring for"
VENUE = re.compile(LABEL.format(_VENUE_W), re.I | re.M)
COMPANY = re.compile(LABEL.format(_COMPANY_W), re.I | re.M)
ROLE = re.compile(LABEL.format(_ROLE_W), re.I | re.M)
# Where a label's value ends on a run-on line: the next "Label:", or a full stop that ends a sentence.
NEXT_LABEL = re.compile(r"[.!|•;]?\s+(?:[A-Z][\w-]*(?:\s+[\w-]+){0,2})\s*:\s")
SENTENCE_END = re.compile(r"(?<!\bPvt)(?<!\bLtd)(?<!\bNo)(?<!\bOpp)(?<!\bNr)(?<!\bRd)(?<!\bSt)(?<!\bDr)(?<!\bCo)\.\s+(?=[A-Z])")
IS_HIRING = re.compile(r"^\s*(?:#?\s*)?([A-Z][\w&.,' -]{1,60}?)\s+(?:is|are)\s+hiring\b", re.M)
HIRING_AT = re.compile(r"\b(?:walk[\s-]?in(?: drive| interview)?|hiring|drive|opening)s?\s+(?:at|@|with)\s+([A-Z][\w&.' -]{1,60})", re.I)
HIRING_FOR = re.compile(r"\bhiring\s+(?:for\s+)?(?:an?\s+)?([A-Za-z][\w/+ .#-]{2,60}?)(?:\s*[-–(|,:]|\s+(?:at|in|for|with)\b|$)", re.I | re.M)


@dataclass
class Post:
    kind: str = "hiring_post"            # "walk_in" or "hiring_post"
    company: str = ""
    role: str = ""
    venue: str = ""
    dates: list[str] = field(default_factory=list)   # ISO dates of the walk-in
    emails: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    asks_money: bool = False
    pushy: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _year_for(month: int, day: int, year: str | None, today: date) -> int:
    if year:
        y = int(year)
        return y + 2000 if y < 100 else y
    # no year: the next time that day comes round (a post a few days old keeps this year)
    y = today.year
    try:
        if (date(y, month, day) - today).days < -60:
            y += 1
    except ValueError:
        pass
    return y


def _safe(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def read_dates(text: str, today: date | None = None) -> list[date]:
    """Every full date in the text (day + month, year optional), sorted, unique."""
    today = today or date.today()
    out: set[date] = set()
    for m in DAY_RANGE_MONTH.finditer(text):
        mon = MONTHS[m.group(3)[:3].lower()]
        for d in (int(m.group(1)), int(m.group(2))):
            x = _safe(_year_for(mon, d, m.group(4), today), mon, d)
            if x:
                out.add(x)
    for m in DAY_MONTH.finditer(text):
        mon = MONTHS[m.group(2)[:3].lower()]
        x = _safe(_year_for(mon, int(m.group(1)), m.group(3), today), mon, int(m.group(1)))
        if x:
            out.add(x)
    for m in MONTH_DAY.finditer(text):
        mon = MONTHS[m.group(1)[:3].lower()]
        x = _safe(_year_for(mon, int(m.group(2)), m.group(3), today), mon, int(m.group(2)))
        if x:
            out.add(x)
    for m in NUMERIC.finditer(text):  # India writes day first: 24/12/2026
        d, mon, y = int(m.group(1)), int(m.group(2)), m.group(3)
        x = _safe(_year_for(mon, d, y, today), mon, d) if 1 <= mon <= 12 else None
        if x:
            out.add(x)
    return sorted(x for x in out if abs((x - today).days) <= 366)


def _label(rx: re.Pattern, text: str) -> str:
    m = rx.search(text)
    if not m:
        return ""
    value = m.group(1).strip()
    if not value:  # "Venue:" alone on its line: the value is on the next line
        rest = text[m.end():].lstrip("\n").splitlines()
        value = rest[0].strip() if rest else ""
    for stop in (NEXT_LABEL, SENTENCE_END):
        cut = stop.search(value)
        if cut:
            value = value[:cut.start()]
    return re.sub(r"\s+", " ", value).strip(" *•-")[:200]


def _host(link: str) -> str:
    link = link if link.lower().startswith("http") else "https://" + link
    try:
        return urlparse(link).netloc.lower().split(":")[0].removeprefix("www.")
    except ValueError:
        return ""


def read_post(text: str, today: date | None = None) -> Post:
    from core.services.job_trust import ASKS_MONEY
    text = text or ""
    p = Post(kind="walk_in" if WALK_IN.search(text) else "hiring_post")
    p.company = _label(COMPANY, text)
    if not p.company:
        m = IS_HIRING.search(text) or HIRING_AT.search(text)
        p.company = m.group(1).strip(" .,-") if m else ""
    p.role = _label(ROLE, text)
    if not p.role:
        m = HIRING_FOR.search(text)
        p.role = m.group(1).strip(" .,-") if m else ""
    p.venue = _label(VENUE, text)
    p.dates = [d.isoformat() for d in read_dates(text, today)]
    p.emails = sorted({e.lower().rstrip(".") for e in EMAIL.findall(text)})
    p.phones = sorted({re.sub(r"\D", "", x)[-10:] for x in PHONE.findall(text)})
    p.links = sorted({x.rstrip(".,);") for x in LINK.findall(text)})
    p.asks_money = bool(ASKS_MONEY.search(text)) or bool(re.search(
        r"\b(pay|deposit|fee of|fees of)\b[^.\n]{0,30}(rs\.?|₹|inr)\s?\d", text, re.I))
    p.pushy = sorted({m.group(0).lower() for m in PUSHY.finditer(text)})
    if not p.company and p.emails:  # hr@acmecorp.in -> "Acmecorp"
        dom = p.emails[0].split("@", 1)[1]
        if not any(f in dom for f in FREE_MAIL):
            p.company = dom.split(".")[0].title()
    return p


def company_domains(p: Post, link: str | None = None) -> list[str]:
    """Domains that could be the company's own: its links and non-free email domains."""
    hosts = [_host(x) for x in ([link] if link else []) + p.links]
    hosts += [e.split("@", 1)[1] for e in p.emails if not any(f in e.split("@", 1)[1] for f in FREE_MAIL)]
    out = []
    for h in hosts:
        if h and not any(n in h for n in NOT_COMPANY_SITES) and h not in out:
            out.append(h)
    return out


def own_site(company: str, domains: list[str]) -> bool:
    """Whether one of the domains looks like this company's: tcs.com for Tata Consultancy Services."""
    words = [w for w in re.findall(r"[a-z0-9]+", company.lower())
             if w not in ("pvt", "private", "ltd", "limited", "llp", "inc", "the", "and", "india", "company", "co")]
    names = {"".join(words), "".join(w[0] for w in words)} | {w for w in words[:1] if len(w) > 3}
    for d in domains:
        labels = [re.sub(r"[^a-z0-9]", "", x) for x in d.split(".")[:-1]]
        if any(n and (n == l or len(n) > 3 and (n in l or len(l) > 3 and l in "".join(words))) for n in names for l in labels):
            return True
    return False


def _resolves(domain: str) -> bool:
    try:
        socket.getaddrinfo(domain, 443)
        return True
    except (socket.gaierror, UnicodeError, OSError):
        return False


def judge(p: Post, link: str | None = None, resolves=_resolves, today: date | None = None) -> tuple[bool, list[str]]:
    """(list it?, reasons). Reasons explain a drop, or what was checked for a listed post."""
    today = today or date.today()
    if p.asks_money:
        return False, ["Asks the candidate to pay a fee"]
    missing = []
    if not p.company:
        missing.append("the company")
    if p.kind == "walk_in":
        if not p.venue:
            missing.append("the venue")
        if not p.dates:
            missing.append("the walk-in date")
    if missing:
        return False, [f"Missing {' and '.join(missing)}" + (": walk-ins are listed only with company, venue and date"
                                                              if p.kind == "walk_in" else "")]
    if p.kind == "walk_in" and max(date.fromisoformat(d) for d in p.dates) < today:
        return False, ["The walk-in date has passed"]
    domains = company_domains(p, link)
    real = next((d for d in domains if resolves(d)), None)
    if not real:
        why = "No company website or company email in the post" if not domains else \
              f"The company's site ({domains[0]}) could not be found"
        return False, [why + ". Add the company's website or job link so Applyr can check the company is real."]
    why = [f"Company site found: {real}"] if own_site(p.company, domains) else \
          [f"{real} doesn't look like {p.company}'s own site. Check it's really them before you share your details."]
    if p.pushy:
        why.append("Pushy wording: " + ", ".join(p.pushy[:3]))
    if not [e for e in p.emails if not any(f in e for f in FREE_MAIL)] and (p.emails or p.phones):
        why.append("Contact is a personal email or phone, not a company address")
    return True, why


def post_url(text: str, link: str | None = None, uid: int | None = None) -> str:
    """The job's unique url: the post's own link when given, else a stable id of its text. Two people can
    paste the same post, so each one's is marked; what follows a # doesn't change where a link leads."""
    if link and link.lower().startswith("http"):
        return link.strip() + (f"#post-{uid}" if uid is not None else "")
    return "post-" + (f"{uid}-" if uid is not None else "") + hashlib.sha1(re.sub(r"\s+", " ", text.strip().lower()).encode()).hexdigest()[:16]


def walk_in_end(text: str, today: date | None = None) -> date | None:
    """Last walk-in date in a saved post, for the daily score (None when not a walk-in)."""
    if not WALK_IN.search(text or ""):
        return None
    dates = read_dates(text, today)
    return dates[-1] if dates else None


def to_job(p: Post, text: str, link: str | None = None, now: datetime | None = None, uid: int | None = None) -> dict:
    now = now or datetime.now()
    title = p.role or ("Walk-in interview" if p.kind == "walk_in" else "Hiring post")
    if p.kind == "walk_in":
        when = p.dates[0] if len(p.dates) == 1 else f"{p.dates[0]} to {p.dates[-1]}"
        title = f"{title} (walk-in {when})"
    return {
        "title": title[:200], "company": p.company[:200], "url": post_url(text, link, uid), "private_to": uid,
        "source": p.kind, "location": (p.venue or "India")[:200], "type": "fulltime",
        "hr_email": next((e for e in p.emails if not any(f in e for f in FREE_MAIL)), p.emails[0] if p.emails else None),
        "description_snippet": text[:1200], "jd_text": text,
        "posted_at": now.date().isoformat(), "required_skills": [],
    }
