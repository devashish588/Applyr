"""Discover Jobs filters: job type, date posted, location, role category, big tech, sort.

Each helper returns (sql_clause, params) for the jobs table, or ("", []) when the
filter is off, so db_client can append them to its shared WHERE builder and the
COUNT and SELECT always agree. Values are whitelisted; nothing user-typed is
interpolated into SQL.

Role categories and the big-tech list are adapted from SearchTern
(backend/categories.py, frontend/src/utils/companyMeta.ts):
    Copyright (c) 2026 KSaifStack — MIT License
    https://github.com/KSaifStack/SearchTern
Python's \\b is written as PostgreSQL's \\y.
"""
from __future__ import annotations

from datetime import datetime, timedelta

# ── Job type ──────────────────────────────────────────────────────────────────
# Most sources tag everything "fulltime", so the title decides too.
_INTERN = r"(COALESCE(type,'') = 'internship' OR title ~* '\y(intern|interns|internship|co-?op)\y')"
_NEWGRAD = (r"(COALESCE(type,'') = 'newgrad' OR title ~* "
            r"'\y(new grad|new graduate|graduate|university grad|early career|entry[- ]level|campus)\y')")
JOB_TYPES = {
    "internship": _INTERN,
    "newgrad": f"({_NEWGRAD} AND NOT {_INTERN})",
    "fulltime": f"(NOT {_INTERN} AND NOT {_NEWGRAD})",
}

# ── Date posted ───────────────────────────────────────────────────────────────
POSTED_WITHIN_DAYS = {"1": 1, "3": 3, "7": 7, "14": 14, "30": 30}

# ── Location presets ──────────────────────────────────────────────────────────
_US_STATES = ("AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|"
              "NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC")
LOCATIONS = {
    "remote": r"location ~* '\yremote\y'",
    "india": (r"location ~* '\y(india|bangalore|bengaluru|hyderabad|mumbai|pune|chennai|gurgaon|"
              r"gurugram|noida|delhi|kolkata|ahmedabad)\y'"),
    # State codes are matched case-sensitively so "Bengaluru, India" never reads as Indiana.
    "us": (r"(location ~* '(united states|\yusa\y|\yu\.s\.)' OR location ~ '\yUS\y' "
           rf"OR location ~ ', ?({_US_STATES})\y')"),
    "canada": r"location ~* '\y(canada|toronto|vancouver|montreal|ottawa|calgary|waterloo|ontario|quebec)\y'",
    "uk": r"location ~* '\y(united kingdom|uk|england|scotland|london|manchester|edinburgh|cambridge, uk)\y'",
    "europe": (r"location ~* '\y(germany|berlin|munich|france|paris|netherlands|amsterdam|ireland|dublin|"
               r"spain|madrid|barcelona|italy|milan|switzerland|zurich|poland|warsaw|sweden|stockholm|"
               r"portugal|lisbon|denmark|copenhagen|austria|vienna|belgium|brussels)\y'"),
}

# ── Role category (title only) ────────────────────────────────────────────────
# A title needs a broad signal AND a discipline word, as in SearchTern.
_CATEGORY_RULES = {
    "software": (
        r"\y(software|swe|sde|full[- ]?stack|front[- ]?end|back[- ]?end|android|ios|mobile|web|platform|"
        r"api|distributed systems|compiler|gameplay|graphics)\y",
        r"\y(software|swe|sde|full[- ]?stack|front[- ]?end|back[- ]?end|android|ios|mobile|web|platform|"
        r"api|compiler|graphics|gameplay)\y"),
    "data_ai": (
        r"\y(machine learning|deep learning|ml|genai|artificial intelligence|llm|ai (engineer|engineering|"
        r"researcher|research|scientist|intern|developer|specialist)|nlp|computer vision|data scien\w*|"
        r"data engineer\w*|data analy\w*|analytics engineer|business intelligence)\y",
        r"\y(machine learning|deep learning|data scien\w*|data engineer\w*|data analy\w*|data|analytics|"
        r"ai|ml|llm|nlp|computer vision|business intelligence)\y"),
    "devops": (
        r"\y(devops|sre|site reliability|infrastructure|cloud engineer|kubernetes|observability)\y",
        r"\y(devops|sre|site reliability|infrastructure|cloud)\y"),
    "security": (
        r"\y(cyber\w*|security|infosec|soc analyst|penetration|appsec|threat|vulnerability)\y",
        r"\y(cyber\w*|security)\y"),
    "hardware": (
        r"\y(embedded|firmware|hardware|fpga|asic|electrical|mechatron\w*|robotics|semiconductor|rf engineer)\y",
        r"\y(embedded|firmware|hardware|fpga|asic|electrical|robotics)\y"),
    "product_design": (
        r"\y(product manager|product owner|product design\w*|ux|ui|user experience|interaction design\w*|"
        r"graphic design\w*)\y",
        r"\y(product|ux|user experience|design)\y"),
    "research": (
        r"\y(research scientist|research engineer|research intern|research|postdoc\w*|laborator\w*)\y",
        r"\y(research|postdoc\w*)\y"),
    "finance": (
        r"\y(quant\w*|trading|trader|investment banking|equity research|finance|financial analyst|actuar\w*)\y",
        r"\y(quant\w*|trading|finance|financial|investment|actuar\w*)\y"),
}
CATEGORIES = {k: f"(title ~* '{broad}' AND title ~* '{specific}')" for k, (broad, specific) in _CATEGORY_RULES.items()}


def technical_title() -> str:
    return "(" + " OR ".join(CATEGORIES[k] for k in ("software", "data_ai", "devops")) + ")"


# ── Big tech (FAANG+) ─────────────────────────────────────────────────────────
_BIG_TECH = ("google|alphabet|meta|meta platforms|facebook|apple|amazon|aws|amazon web services|netflix|"
             "microsoft|nvidia|tesla|openai|anthropic|oracle|ibm|salesforce|adobe|snowflake|palantir|stripe|"
             "coinbase|paypal|airbnb|uber|shopify|spotify|linkedin|snap inc|twitch|databricks|tiktok|bytedance")
BIG_TECH = rf"company ~* '^({_BIG_TECH})\y'"

# ── Sort ──────────────────────────────────────────────────────────────────────
def order_by(sort: str | None, date_col: str) -> str:
    return {
        "best": f"fit_score DESC NULLS LAST, {date_col} DESC NULLS LAST, id DESC",
        "oldest": f"{date_col} ASC NULLS LAST, id ASC",
        "company_az": "lower(company) ASC, id DESC",
        "company_za": "lower(company) DESC, id DESC",
    }.get((sort or "").lower(), f"{date_col} DESC NULLS LAST, id DESC")


def clauses(job_type: str | None = None, posted_within: str | None = None, location: str | None = None,
            category: str | None = None, big_tech: bool = False, date_col: str = "scraped_at",
            now: datetime | None = None) -> tuple[list[str], list]:
    """All active filter clauses and their params. Unknown values are ignored."""
    out, params = [], []
    if job_type in JOB_TYPES:
        out.append(JOB_TYPES[job_type])
    days = POSTED_WITHIN_DAYS.get(str(posted_within or ""))
    if days:
        cutoff = ((now or datetime.now()) - timedelta(days=days)).isoformat()
        out.append(f"{date_col} >= %s")
        params.append(cutoff)
    if location in LOCATIONS:
        out.append(LOCATIONS[location])
    if category in CATEGORIES:
        out.append(CATEGORIES[category])
    if big_tech:
        out.append(BIG_TECH)
    # psycopg2 treats % as a placeholder: none of the regexes above contain one.
    return out, params
