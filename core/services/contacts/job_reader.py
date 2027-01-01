"""PRD F1: read a job link or pasted text into title, company, location,
team and the company's own domain. The user can correct any field."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Optional
from urllib.parse import urlparse

from core.services.contacts import fetch
from core.services.contacts.mail_check import mx_hosts

# Hosts that are job boards or ATSs, never the employer's own domain.
NOT_COMPANY = (
    "greenhouse.io", "lever.co", "ashbyhq.com", "workday.com", "myworkdayjobs.com", "smartrecruiters.com",
    "linkedin.com", "indeed.com", "naukri.com", "glassdoor.com", "wellfound.com", "angel.co", "ycombinator.com",
    "workatastartup.com", "builtin.com", "remoteok.com", "weworkremotely.com", "github.com", "githubusercontent.com",
    "google.com", "goo.gl", "bit.ly", "youtube.com", "twitter.com", "x.com", "facebook.com", "instagram.com",
    "medium.com", "notion.site", "notion.so", "typeform.com", "forms.gle", "fresherflow.in", "hirastra.com", "simplify.jobs",
    "ripplehire.com", "turbohire.co", "zohorecruit.in", "kula.ai", "peoplestrong.com", "oraclecloud.com", "successfactors.com",
    "breezy.hr", "recruitee.com", "bamboohr.com", "jobvite.com", "icims.com", "taleo.net", "zohorecruit.com",
    "keka.com", "darwinbox.in", "freshteam.com", "teamtailor.com", "personio.de", "rippling.com", "gem.com",
)


@dataclass
class JobInfo:
    title: str = ""
    company: str = ""
    location: str = ""
    team: str = ""
    domain: str = ""
    url: str = ""
    text: str = ""
    job_id: Optional[int] = None
    domain_source: str = ""
    notes: list[str] = field(default_factory=list)

    def public(self) -> dict:
        d = asdict(self)
        d["text"] = (self.text or "")[:400]
        return d


def is_company_host(host: str) -> bool:
    host = (host or "").lower().removeprefix("www.")
    return bool(host) and not any(host == h or host.endswith("." + h) for h in NOT_COMPANY)


def registrable(host: str) -> str:
    """careers.acme.co.in -> acme.co.in (good enough for company sites)."""
    parts = (host or "").lower().removeprefix("www.").split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "net", "org", "ac", "gov") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


_SLUG_RE = {
    "greenhouse": re.compile(r"(?:boards|job-boards)\.greenhouse\.io/(?:embed/job_app\?for=)?([\w-]+)(?:/jobs/(\d+))?"),
    "lever": re.compile(r"jobs\.lever\.co/([\w.-]+)/([0-9a-f-]{36})"),
    "ashby": re.compile(r"jobs\.ashbyhq\.com/([\w.%-]+)/([0-9a-f-]{36})"),
}


def _company_from_slug(slug: str) -> str:
    return re.sub(r"[-_]+", " ", slug).strip().title()


def from_link(url: str) -> JobInfo:
    """Read a Greenhouse, Lever or Ashby job through its public API, else the page itself."""
    why = fetch.check_url(url)
    if why:
        raise ValueError(why)
    info = JobInfo(url=url)
    m = _SLUG_RE["greenhouse"].search(url)
    if m and m.group(2):
        st, body, _ = fetch.get(f"https://boards-api.greenhouse.io/v1/boards/{m.group(1)}/jobs/{m.group(2)}", check_robots=False)
        if st == 200:
            j = json.loads(body)
            info.title, info.location = j.get("title", ""), (j.get("location") or {}).get("name", "")
            info.company = j.get("company_name") or _company_from_slug(m.group(1))
            info.team = ", ".join(d.get("name", "") for d in j.get("departments") or [] if d.get("name"))
            from html import unescape
            info.text = fetch.page_text(unescape(j.get("content") or ""))
            return info
    m = _SLUG_RE["lever"].search(url)
    if m:
        st, body, _ = fetch.get(f"https://api.lever.co/v0/postings/{m.group(1)}/{m.group(2)}?mode=json", check_robots=False)
        if st == 200:
            j = json.loads(body)
            cats = j.get("categories") or {}
            info.title, info.location, info.team = j.get("text", ""), cats.get("location", ""), cats.get("team", "")
            info.company = _company_from_slug(m.group(1))
            lists = " ".join(f"{l.get('text', '')}: {fetch.page_text(l.get('content', ''))}" for l in j.get("lists") or [])
            info.text = f"{j.get('descriptionPlain') or fetch.page_text(j.get('description', ''))}\n{lists}\n{j.get('additionalPlain', '')}"
            return info
    m = _SLUG_RE["ashby"].search(url)
    if m:
        st, body, _ = fetch.get(f"https://api.ashbyhq.com/posting-api/job-board/{m.group(1)}?includeCompensation=false", check_robots=False)
        if st == 200:
            for j in json.loads(body).get("jobs") or []:
                if m.group(2) in (j.get("jobUrl") or "") or j.get("id") == m.group(2):
                    info.title, info.location, info.team = j.get("title", ""), j.get("location", ""), j.get("department") or j.get("team") or ""
                    info.company = _company_from_slug(m.group(1))
                    info.text = j.get("descriptionPlain") or fetch.page_text(j.get("descriptionHtml", ""))
                    return info
    st, html, final = fetch.get(url)
    if st != 200:
        raise ValueError("could not read that page; paste the job text instead")
    title = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    info.title = fetch.page_text(title.group(1))[:160] if title else ""
    info.text = fetch.page_text(html)[:20000]
    host = urlparse(final).hostname or ""
    if is_company_host(host):
        info.domain, info.domain_source = registrable(host), "job page"
    return info


def from_job_row(job: dict) -> JobInfo:
    """A job already saved in Applyr."""
    info = JobInfo(title=job.get("title") or "", company=job.get("company") or "", location=job.get("location") or "",
                   url=job.get("url") or "", text=job.get("jd_text") or "", job_id=job.get("id"))
    host = urlparse(info.url).hostname or ""
    if is_company_host(host):
        info.domain, info.domain_source = registrable(host), "job link"
    return info


def from_text(text: str, company: str = "", title: str = "") -> JobInfo:
    first = next((l.strip() for l in (text or "").splitlines() if l.strip()), "")
    return JobInfo(title=title or first[:120], company=company, text=text or "")


# ── domain ────────────────────────────────────────────────────────────────────
def _name_tokens(company: str) -> list[str]:
    stop = {"inc", "llc", "ltd", "limited", "private", "pvt", "technologies", "technology", "labs", "the", "co",
            "corp", "corporation", "software", "solutions", "systems", "group", "india", "ai", "hq", "io"}
    words = re.findall(r"[a-z0-9]+", (company or "").lower())
    return [w for w in words if w not in stop] or words


def _homepage(domain: str, company: str) -> Optional[str]:
    """The company's real domain if this one's homepage is theirs (following a redirect
    to a sibling domain such as twitch.com -> twitch.tv), else None."""
    st, html, final = fetch.get(f"https://{domain}/")
    if st != 200:
        st, html, final = fetch.get(f"https://www.{domain}/")
    if st != 200 or not html:
        return None
    toks = _name_tokens(company)
    landed = registrable(urlparse(final).hostname or "")
    if landed != domain and not (toks and toks[0] in landed.replace("-", "")):
        return None  # parked, or redirected to someone else
    head = fetch.page_text(html[:60000]).lower()
    return landed if toks and all(t in head for t in toks[:2]) else None


_COMMON_TLDS = {"com", "ai", "io", "co", "in", "co.in", "app", "dev", "tech", "tv", "so", "xyz", "org", "net"}


def _website_from_search(company: str) -> Optional[str]:
    """Ask the web search (if configured) for the company's official site."""
    import os
    import requests
    key = os.getenv("TAVILY_API_KEY", "").strip()
    toks = _name_tokens(company)
    if not key or not toks:
        return None
    try:
        r = requests.post("https://api.tavily.com/search", timeout=15, json={
            "api_key": key, "query": f"{company} official website", "max_results": 5,
            "exclude_domains": ["linkedin.com", "wikipedia.org", "crunchbase.com", "glassdoor.com"]})
        results = r.json().get("results") or [] if r.status_code == 200 else []
    except Exception:
        return None
    names = {"".join(toks), toks[0], "-".join(toks)}
    for res in results:
        d = registrable(urlparse(res.get("url", "")).hostname or "")
        label, _, tld = d.partition(".")
        if is_company_host(d) and label in names and tld in _COMMON_TLDS:  # not en-acme.com or acme.com.pl
            return d
    return None


def resolve_domain(info: JobInfo) -> JobInfo:
    """Find the employer's domain: links in the job text first, then name.com/.ai/.io/... checked
    against the homepage. Every pick must take email (has MX records)."""
    if info.domain and mx_hosts(info.domain):
        return info
    toks = _name_tokens(info.company)
    # 1. a company link or address inside the job text
    hosts = re.findall(r"(?:https?://)?(?:www\.)?([a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,})(?:/|\b)", (info.text or "").lower())
    emails = re.findall(r"@([a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,})", (info.text or "").lower())
    for host in emails + hosts:
        d = registrable(host)
        if is_company_host(d) and toks and toks[0] in d.replace("-", "") and mx_hosts(d):
            info.domain, info.domain_source = d, "job text"
            return info
    # 2. the web search's answer for the official site
    d = _website_from_search(info.company)
    if d and mx_hosts(d):
        info.domain, info.domain_source = d, "web search"
        return info
    # 3. name-based guesses, confirmed on the homepage
    if toks:
        base = "".join(toks)
        bases = list(dict.fromkeys([base, toks[0], "-".join(toks)]))[:2]
        for b in bases:
            for tld in ("com", "ai", "io", "in", "co", "tv", "app"):
                d = f"{b}.{tld}"
                if not mx_hosts(d):
                    continue
                real = _homepage(d, info.company)
                if real and mx_hosts(real):
                    info.domain, info.domain_source = real, "company website"
                    return info
    info.notes.append("Couldn't work out the company's website. Add it and search again.")
    return info
