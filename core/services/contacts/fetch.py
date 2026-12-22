"""Fetch public web pages safely.

- Only http(s) links to public addresses: private, loopback and link-local
  hosts are refused, including after each redirect (so a page can't bounce
  us into the local network).
- linkedin.com is never fetched (PRD: excluded from contact extraction).
- robots.txt is respected (shared cache with the job-source adapters).
- Page text is data. Nothing read here is ever treated as an instruction.
"""
from __future__ import annotations

import ipaddress
import re
import socket
from html import unescape
from typing import Optional, Tuple
from urllib.parse import urljoin, urlparse

import requests

UA = "Mozilla/5.0 (compatible; ApplyrContactFinder/1.0; +https://github.com/devashish588/Applyr)"
TIMEOUT = 10
MAX_BYTES = 1_500_000
MAX_REDIRECTS = 4
BLOCKED_HOSTS = ("linkedin.com",)


def _host_blocked(host: str) -> bool:
    host = (host or "").lower().rstrip(".")
    return any(host == b or host.endswith("." + b) for b in BLOCKED_HOSTS)


def is_public_host(host: str) -> bool:
    """True when every address the host resolves to is public."""
    if not host or _host_blocked(host):
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError):
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                or ip.is_reserved or ip.is_unspecified):
            return False
    return True


def check_url(url: str) -> Optional[str]:
    """Return a reason the URL may not be fetched, or None if it may."""
    try:
        p = urlparse(url)
    except ValueError:
        return "not a valid link"
    if p.scheme not in ("http", "https"):
        return "only http and https links are allowed"
    if not p.hostname:
        return "not a valid link"
    if _host_blocked(p.hostname):
        return "LinkedIn pages are not read"
    if not is_public_host(p.hostname):
        return "that address is not a public website"
    return None


def get(url: str, *, check_robots: bool = True) -> Tuple[int, str, str]:
    """GET a public page. Returns (status, text, final_url); status 0 = refused or failed."""
    for _ in range(MAX_REDIRECTS + 1):
        if check_url(url):
            return 0, "", url
        if check_robots:
            try:
                from core.services.job_source_adapters import _robots_allowed
                if not _robots_allowed(url):
                    return 0, "", url
            except Exception:
                pass
        try:
            r = requests.get(url, headers={"User-Agent": UA, "Accept": "text/html,application/json;q=0.9,*/*;q=0.5"},
                             timeout=TIMEOUT, allow_redirects=False, stream=True)
        except requests.RequestException:
            return 0, "", url
        if r.is_redirect or r.status_code in (301, 302, 303, 307, 308):
            loc = r.headers.get("Location")
            r.close()
            if not loc:
                return 0, "", url
            url = urljoin(url, loc)
            continue
        body = b""
        try:
            for chunk in r.iter_content(65536):
                body += chunk
                if len(body) > MAX_BYTES:
                    break
        finally:
            r.close()
        text = body.decode(r.encoding or "utf-8", errors="replace")
        return r.status_code, text, url
    return 0, "", url


_TAGS = re.compile(r"<(script|style|noscript|svg)[^>]*>.*?</\1>", re.S | re.I)


def page_text(html: str) -> str:
    """Visible text of a page, whitespace collapsed."""
    t = _TAGS.sub(" ", html or "")
    t = re.sub(r"<br\s*/?>|</(p|div|li|h\d|tr|section|article)>", "\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    t = unescape(t)
    t = re.sub(r"[ \t\r\f\v]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n", t).strip()


def links(html: str, base: str) -> list[str]:
    out = []
    for href in re.findall(r"""href\s*=\s*["']([^"'#]+)""", html or "", flags=re.I):
        href = unescape(href.strip())
        if href.lower().startswith(("mailto:", "javascript:", "tel:")):
            continue
        out.append(urljoin(base, href))
    return out
