"""Find company job boards automatically (PRD phase 2, R5 and R10).

Given company names, try the public posting APIs of Greenhouse, Lever,
Ashby, Workable and Recruitee under a few slug spellings of each name. A board counts when its API
answers with at least one job. Each live board is then checked against the
user's fit rules (role, level, India or worldwide remote): boards with at least
one fitting job used to be the only ones switched on; since PRD phase 4 every
live board found under the company's full name is switched on and read daily
(each run keeps only the postings that fit the user), so a board with no fit
today is still read when it posts one tomorrow.

Names come from three places: companies already in the job library, the
career-ops company list, and INDIA_COMPANIES below (Indian product companies,
startups and MNC India offices). A name in the list is only a guess at a
board: nothing is added unless its API returns jobs.
"""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

ATS = {
    "greenhouse": ("https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", "https://job-boards.greenhouse.io/{slug}"),
    "lever": ("https://api.lever.co/v0/postings/{slug}?mode=json", "https://jobs.lever.co/{slug}"),
    "ashby": ("https://api.ashbyhq.com/posting-api/job-board/{slug}", "https://jobs.ashbyhq.com/{slug}"),
    "workable": ("https://apply.workable.com/api/v1/widget/accounts/{slug}", "https://apply.workable.com/{slug}/"),
    "recruitee": ("https://{slug}.recruitee.com/api/offers/", "https://{slug}.recruitee.com/"),
}

INDIA_COMPANIES = """
Swiggy, Zomato, Flipkart, PhonePe, Razorpay, CRED, Meesho, Groww, Zerodha, Postman, Freshworks, Zoho, BrowserStack,
Chargebee, Atlan, Hasura, Sarvam, Krutrim, Ola, Ola Electric, Rapido, Dunzo, Zepto, Blinkit, BigBasket, Nykaa, Lenskart,
Paytm, PolicyBazaar, CarDekho, Cars24, Spinny, OYO, MakeMyTrip, Ixigo, Urban Company, Dream11, MPL, Games24x7, Unacademy,
upGrad, PhysicsWallah, Vedantu, Scaler, InterviewBit, Coursera India, Juspay, Setu, Jupiter, Fi, Slice, Uni, KreditBee,
Navi, Acko, Digit Insurance, Zeta, M2P, Perfios, Signzy, IDfy, Hyperverge, Darwinbox, Keka, Leena AI, Yellow.ai, Haptik,
Uniphore, Observe.AI, Gupshup, Exotel, Ozonetel, MoEngage, CleverTap, WebEngage, Netcore, Innovaccer, Practo, PharmEasy,
1mg, Cult.fit, HealthifyMe, Qure.ai, Niramai, SigTuple, Mad Street Den, Vernacular.ai, Rephrase.ai, Wysa, Gnani.ai,
Sprinklr, Druva, Icertis, Mindtickle, Whatfix, Capillary, Amagi, Hevo Data, Fractal, Tiger Analytics, LatentView, Mu Sigma,
Sigmoid, Quantiphi, Tredence, Course5, Simplilearn, Eruditus, Great Learning, ShareChat, Moj, Glance, InMobi, Dailyhunt,
Pocket FM, Kuku FM, Rooter, Loco, Inshorts, Licious, Country Delight, Udaan, Jumbotail, Infra.Market, OfBusiness, Zetwerk,
Moglix, Delhivery, Shiprocket, Ecom Express, Shadowfax, BlackBuck, Rivigo, Porter, LogiNext, Locus, FarEye, Ather Energy,
Yulu, Bounce, Euler Motors, Exponent Energy, Log9, SpotDraft, Leegality, Vakilsearch, Clear, ClearTax, Khatabook, OkCredit,
Vyapar, Instamojo, Cashfree, PayU, BillDesk, Pine Labs, Mswipe, Open, RazorpayX, Smallcase, INDmoney, Upstox, Angel One,
Dhan, Jar, Fampay, Junio, Turtlemint, Coverfox, Plum, Even Healthcare, Pristyn Care, Tata 1mg, Rupeek, Lendingkart,
Indifi, FlexiLoans, Credgenics, Recko, Signeasy, Chai Point, Thinkific India, Toplyne, Sprinto, Scrut, CloudSEK, Securden,
Appsmith, ToolJet, Dyte, 100ms, LambdaTest, Testsigma, Hackerrank, HackerEarth, Codeforces, GeeksforGeeks, Masai, Newton School,
AlmaBetter, Pesto, Turing, Uplers, Wingify, VWO, Kapture CX, Exotel, Plivo, Twilio India, Atlassian, Google, Microsoft,
Nvidia, Adobe, Salesforce, Intuit, Cisco, VMware, Oracle, SAP, ServiceNow, Workday, Uber, Amazon, Walmart Global Tech,
PhonePe, Myntra, Rubrik, Nutanix, Commvault, Databricks, Snowflake, MongoDB, Confluent, Elastic, Couchbase, Cohesity,
Gojek, Grab, Agoda, Booking, Expedia, Airbnb, Stripe, Coinbase, Rippling, Deel, Remote, Hubspot, Zendesk, Freshdesk,
Postman, Gong, Clari, Highradius, Mindtree, Tekion, Zluri, Rocketlane, Spyne, Fyle, Kaleyra, Ninjacart, DeHaat, AgroStar,
Bijak, Arya, Vegrow, CropIn, Stellapps, SaaS Labs, Docsumo, Klenty, Outplay, Hiver, Freshflows, Vymo, Zinier, Unbxd,
Bureau, Decentro, Fello, Kiwi, Spenny, Stashfin, Moneyview, Fibe, EarlySalary, Paysense, ZestMoney, Simpl, LazyPay, Snapmint,
"""


@dataclass
class Board:
    company: str
    ats: str
    slug: str
    url: str
    jobs: int
    fitting: int = 0
    sample: list = field(default_factory=list)


def slugs(name: str) -> list[str]:
    """A few spellings boards are usually registered under ("Tata 1mg" -> tata1mg, tata-1mg, 1mg)."""
    n = re.sub(r"\(.*?\)", "", name or "").lower().replace("&", "and")
    n = re.sub(r"\b(inc|llc|ltd|limited|pvt|private|corp|corporation|co|gmbh|technologies|technology|labs)\b\.?", " ", n)
    words = re.findall(r"[a-z0-9]+", n)
    if not words:
        return []
    out = ["".join(words), "-".join(words)]
    if len(words) > 1 and len(words[0]) > 3:
        out.append(words[0])
    if words[-1] in ("ai", "io", "hq", "app") and len(words) > 1:
        out.append("".join(words[:-1]))
    return [s for s in dict.fromkeys(out) if 2 < len(s) <= 40]


def _postings(ats: str, data) -> list[dict]:
    """(title, location) of each posting from a board's API payload."""
    if ats == "greenhouse":
        rows = (data or {}).get("jobs", []) if isinstance(data, dict) else []
        return [{"title": j.get("title") or "", "location": (j.get("location") or {}).get("name") or ""} for j in rows]
    if ats == "lever":
        rows = data if isinstance(data, list) else []
        return [{"title": j.get("text") or "", "location": (j.get("categories") or {}).get("location") or ""} for j in rows]
    if ats == "workable":
        rows = (data or {}).get("jobs", []) if isinstance(data, dict) else []
        return [{"title": j.get("title") or "",
                 "location": ("Remote, " if j.get("telecommuting") else "")
                 + ", ".join(x for x in (j.get("city"), j.get("country")) if x)} for j in rows]
    if ats == "recruitee":
        rows = (data or {}).get("offers", []) if isinstance(data, dict) else []
        return [{"title": o.get("title") or "",
                 "location": ("Remote, " if o.get("remote") else "") + str(o.get("location") or "")}
                for o in rows if o.get("status", "published") == "published"]
    rows = (data or {}).get("jobs", []) if isinstance(data, dict) else []
    return [{"title": j.get("title") or "",
             "location": ("Remote, " if j.get("isRemote") else "") + str(j.get("location") or "")}
            for j in rows if j.get("isListed", True)]


def probe(name: str, fetch, fit, systems: tuple[str, ...] | None = None) -> Board | None:
    """First live board for a name. `fetch(url) -> (status, text, err)`; `fit(posting) -> bool`.
    `systems` limits the job systems tried (default: all of ATS)."""
    for slug in slugs(name):
        for ats, (api, page) in ATS.items():
            if systems and ats not in systems:
                continue
            status, text, err = fetch(api.format(slug=slug))
            if err or not text:
                continue
            try:
                posts = _postings(ats, json.loads(text))
            except ValueError:
                continue
            if not posts:
                continue
            good = [p for p in posts if fit(p)]
            return Board(company=name.strip(), ats=ats, slug=slug, url=page.format(slug=slug), jobs=len(posts),
                         fitting=len(good), sample=[p["title"] for p in good[:3]])
    return None


def github_list_companies() -> list[str]:
    """Company names from the community new-grad / internship lists Applyr already reads."""
    from core.services.github_job_lists import GITHUB_LISTS, clean_company, parse_list
    from core.services.job_source_adapters import _http_get
    names = []
    for url in GITHUB_LISTS:
        _, text, err = _http_get(url)
        if not err and text:
            names += [clean_company(r.get("company")) for r in parse_list(text)]
    return [n for n in names if n and n != "↳"]


def company_names(conn, extra_file: Path | None = None) -> list[str]:
    names = [n.strip() for n in INDIA_COMPANIES.replace("\n", " ").split(",") if n.strip()]
    try:
        names += github_list_companies()
    except Exception:
        pass
    with conn.cursor() as cur:
        cur.execute("SELECT DISTINCT company FROM jobs WHERE company IS NOT NULL AND company <> '' "
                    "AND company NOT ILIKE '%%unknown%%'")
        names += [r[0] for r in cur.fetchall()]
    if extra_file and extra_file.exists():
        names += [n.strip() for n in extra_file.read_text(encoding="utf-8").splitlines() if n.strip() and not n.startswith("#")]
    seen, out = set(), []
    for n in names:
        key = re.sub(r"[^a-z0-9]", "", n.lower())
        if key and key not in seen:
            seen.add(key)
            out.append(n)
    return out


def live_jobs(ats: str, slug: str, fetch) -> int:
    """How many postings a known board lists right now (0 when it does not answer)."""
    status, text, err = fetch(ATS[ats][0].format(slug=slug))
    if err or not text:
        return 0
    try:
        return len(_postings(ats, json.loads(text)))
    except ValueError:
        return 0


def discover(names: list[str], fetch, fit, workers: int = 8, systems: tuple[str, ...] | None = None) -> list[Board]:
    with ThreadPoolExecutor(max_workers=workers) as pool:
        found = list(pool.map(lambda n: probe(n, fetch, fit, systems), names))
    boards, seen = [], set()
    for b in found:
        if b and b.url not in seen:
            seen.add(b.url)
            boards.append(b)
    return boards
