"""Read funding rounds out of Indian startup news, with plain rules and no AI.

Sources publish these pages for readers and feed readers: the RSS feeds of Entrackr,
Inc42 and YourStory, and Analytics India Magazine's funding table. Only facts are
kept (who raised, how much, when, who founded it) with a link to the article; the
article text itself is never stored or sent to an AI model.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin
from xml.etree import ElementTree

from bs4 import BeautifulSoup

from core.services.fit_rules import INDIA

IST = timezone(timedelta(hours=5, minutes=30))
_MONEY = (r"(?:(?:US)?\$|₹|Rs\.?|INR)\s?\d[\d,.]*\s?(?:K|Mn|Bn|M|B|million|billion|lakh(?:\s+crore)?|Cr(?:ore)?)\b")
AMOUNT = re.compile(rf"(?i){_MONEY}")
ROUND = re.compile(r"(?i)\b(pre[- ]?seed|seed|pre[- ]?series[- ][A-H]\d?|series[- ][A-H]\d?|bridge|angel(?=\s+(?:round|funding)))\b")
_RAISED = r"(?:raises|raised|bags|secures|closes|lands|nets|garners|mops up|picks up|gets)"
# "Homecare startup KleeNest raises $2.4 Mn led by ..."
_BY_COMPANY = re.compile(rf"(?i)^(?P<who>.{{2,90}}?)\s+{_RAISED}\s+(?P<rest>.+)$")
# "Roots Ventures leads $2.5 Mn seed round in fintech startup Tradomate"
_BY_INVESTOR = re.compile(rf"(?i)^(?P<inv>.{{2,80}}?)\s+leads?\s+(?P<rest>{_MONEY}.{{0,40}}?)\s+in\s+(?P<who>.{{2,90}})$")
_PREFIX = re.compile(r"(?i)^\s*(?:\[[^\]]+\]|exclusive|update|breaking|scoop)\s*:?\s*")
# The company's name follows the last word that says what it is.
_KIND = re.compile(r"(?i)^.*\b(?:start-?up|platform|brand|company|firm|maker|marketplace|unicorn|provider|chain|player|"
                   r"fintech|edtech|agritech|healthtech|insurtech|spacetech|foodtech|proptech|saas|d2c)\s+(?=\S)")
# Money that isn't a startup raising a round, and reports about many companies.
_NOT_A_ROUND = re.compile(r"(?i)\b(funds?\s+(?:I{1,3}|IV|V)\b|(?:maiden|debut|first|second|new|venture|vc|ai|growth|opportunity)\s+fund\b|"
                          r"final close|first close|ipo|drhp|revenue|profit|loss(?:es)?|acquires?|stake|penalty|fine|fraud)\b")
_MANY = re.compile(r"(?i)\b(startups|funding|ecosystem|sector|indian ai|india's|companies|ventures|capital|vc|partners)\b")
_WORD = r"[A-Z](?:\.|[\w'’-]*)"   # a word of a name; only an initial has a full stop
_NAME = rf"{_WORD}(?:\s+{_WORD}){{1,3}}"
_JOB = re.compile(r"^(?:(?:CEO|CTO|COO|CFO|MD|CPO|Dr\.?|Mr\.?|Ms\.?)\s+)+")
_NOT_PEOPLE = re.compile(r"(?i)\b(iit|iim|bits|nit|university|institute|alumni|ventures|capital|labs|group|india)\b")


_BIG_USD_MN = 500


def not_a_startup(company: str, amount: str | None) -> bool:
    """A big company's project or subsidiary ("LTN Compute (L&T)", "$1 billion" for a factory), not a startup's round."""
    if re.search(r"\([A-Z][\w&. ]+\)\s*$", company):
        return True
    m = re.search(r"([\d,.]*\d)\s?([A-Za-z]+(?:\s+crore)?)", amount or "")
    if not m:
        return False
    rupees = not re.search(r"\$", amount)
    unit = re.sub(r"\s+", " ", m.group(2).lower())
    millions = {"k": .001, "mn": 1, "m": 1, "million": 1, "bn": 1000, "b": 1000, "billion": 1000, "lakh": .1, "cr": 10, "crore": 10,
                "lakh crore": 1_000_000}.get(unit, 0)
    return float(m.group(1).replace(",", "")) * millions / (85 if rupees else 1) >= _BIG_USD_MN


def company_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def _company(who: str) -> str:
    who = _KIND.sub("", _PREFIX.sub("", who)).strip(" ,;:-–—")
    who = re.sub(r"^.*[’']s\s+(?=[A-Z])", "", who)        # "Former Flipkart exec Anil Goteti's Scapia"
    who = re.sub(r"(?i)^.*?[\w-]+-(?:backed|based|focused|focussed|first)\s+", "", who)
    who = re.split(r"(?i)\s+(?:at|to|for|with|from|after)\s+|[;,]", who)[0]
    return who.strip(" ‘’'\"")


def read_headline(title: str) -> dict | None:
    """{company, amount, round, investors} when the headline is about one startup raising money."""
    title = " ".join(_PREFIX.sub("", title or "").split())
    while _PREFIX.match(title):
        title = _PREFIX.sub("", title)
    if _NOT_A_ROUND.search(title) or re.search(r"(?i)\b(set to|plans to|looks to|may|in talks|likely to)\b", title):
        return None
    m = _BY_INVESTOR.match(title)
    by_investor = bool(m)
    m = m or _BY_COMPANY.match(title)
    if not m:
        return None
    amount = AMOUNT.search(m.group("rest"))
    if not amount and not re.search(r"(?i)\b(funding|funds|round|capital)\b", m.group("rest")):
        return None
    company = _company(m.group("who"))
    if not 2 <= len(company) <= 50 or len(company.split()) > 5 or _MANY.search(company) or not re.search(r"[A-Z0-9]", company):
        return None
    led = m.group("inv") if by_investor else (re.search(r"(?i)\b(?:led by|from)\s+(.+?)(?:\s+(?:to|at|for)\s+|;|$)", m.group("rest")) or [None, ""])[1]
    stage = ROUND.search(title)
    return {"company": company, "amount": amount.group(0) if amount else None,
            "round": _round(stage.group(1)) if stage else None, "investors": re.sub(r",[^,]*\bjoins\b.*$", "", led).strip()[:200] or None}


def _round(text: str) -> str:
    t = re.sub(r"[- ]+", " ", text.lower()).replace("preseed", "pre seed").replace("preseries", "pre series")
    t = re.sub(r"series ([a-h]\d?)", lambda m: f"Series {m.group(1).upper()}", t).replace("pre ", "pre-")
    return t[0].upper() + t[1:]


def read_article(text: str, company: str) -> dict:
    """What the article's own words add: the founders, the round and the city."""
    text = " ".join((text or "").split())
    found = {"founders": [], "round": None, "city": None}
    m = re.search(rf"(?:[Cc]o-)?[Ff]ounded(?:\s+(?:in\s+(?:\w+\s+)?\d{{4}}|last year|earlier this year))?\s+by\s+(?:[a-z][\w-]*\s+)*"
                  rf"({_NAME}(?:\s*,\s*{_NAME})*(?:,?\s+and\s+{_NAME})?)", text)
    names = re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", m.group(1)) if m else []
    if not names:  # "Drivers4Me cofounder and CEO Rajarshi Nag said"
        m = re.search(rf"{re.escape(company)}(?:['’]s)?\s+(?:[Cc]o-?)?[Ff]ounder(?:\s+(?:and|&)\s+(?:CEO|CTO|MD))?\s+({_NAME})", text)
        names = [m.group(1)] if m else []
    names = [_JOB.sub("", n).strip() for n in names]
    found["founders"] = [n for n in names if len(n.split()) >= 2 and not _NOT_PEOPLE.search(n)][:4]
    lead = text[:400]
    if (r := re.search(ROUND.pattern + r"(?=(?:\s+\w+){0,2}\s+round\b)", lead)):
        found["round"] = _round(r.group(1))
    for c in re.finditer(r"\b((?:New |Navi )?[A-Z][a-z]+)-based\b", lead):
        if INDIA.fullmatch(c.group(1)):  # not "Belgium-based investment firm"
            found["city"] = c.group(1)
            break
    return found


def read_feed(xml: str) -> list[dict]:
    """Rounds in an RSS feed."""
    out = []
    for item in ElementTree.fromstring(xml.encode("utf-8") if isinstance(xml, str) else xml).iter("item"):
        got = read_headline(item.findtext("title") or "")
        url = (item.findtext("link") or "").strip()
        try:
            when = parsedate_to_datetime(item.findtext("pubDate") or "")
        except (TypeError, ValueError):
            continue
        if not got or not url.startswith("https://"):
            continue
        body = max((c.text or "" for c in item), key=len)
        more = read_article(BeautifulSoup(body, "html.parser").get_text(" "), got["company"])
        out.append({**got, "round": got["round"] or more["round"], "city": more["city"], "founders": more["founders"],
                    "sector": None, "announced_at": when if when.tzinfo else when.replace(tzinfo=IST), "url": url})
    return out


def read_tracker(html: str, base: str) -> list[dict]:
    """Rounds in Analytics India Magazine's table: date, company and city, amount, round, investors, sector."""
    out = []
    for tr in BeautifulSoup(html, "html.parser").select("table tbody tr"):
        td = tr.find_all("td")
        if len(td) < 6:
            continue
        link, city = td[1].find("a"), td[1].find("div")
        cells = [" ".join(c.get_text(" ").split()) for c in td]
        try:  # a day without a time: noon keeps it in the right day's window
            when = datetime.strptime(cells[0], "%d %b %Y").replace(hour=12, tzinfo=IST)
        except ValueError:
            continue
        company = " ".join((link or td[1]).get_text(" ").split())
        amount = AMOUNT.search(cells[2])
        if not company or not_a_startup(company, amount.group(0) if amount else None):
            continue
        out.append({"company": company, "amount": amount.group(0) if amount else None,
                    "round": None if cells[3].lower() in ("", "undisclosed", "equity") else cells[3],
                    "investors": cells[4][:200] or None, "city": " ".join(city.get_text(" ").split()) if city else None,
                    "sector": cells[5] or None, "founders": [], "announced_at": when,
                    "url": urljoin(base, str(link["href"])) if link and link.get("href") else base})
    return out
