"""Does a mailbox exist? Ask the domain's own mail server, send nothing.

How the email-finder tools do it:
  1. look up the domain's MX records;
  2. connect on port 25, say EHLO, MAIL FROM:<> (null sender, so nothing
     can ever be delivered), then RCPT TO:<address> for each candidate and
     read the reply; QUIT before DATA;
  3. first ask about a random address nobody has: if the server says yes
     to that, it accepts everything (catch-all) and its yes means nothing.

Replies: 250/251 = accepts, 550/551/553 (user unknown) = rejects,
4xx or a dropped connection = unclear. Many hosts block outgoing port 25;
then every result is "unknown" and the finder falls back to published
addresses and learned formats.

Etiquette: one connection per domain per search, at most MAX_RCPT
questions, results cached for a day, and CONTACT_SMTP_CHECKS=0 turns it
off. Run it from a server whose IP has a proper reverse-DNS name; set
CONTACT_HELO_DOMAIN to that name.
"""
from __future__ import annotations

import os
import secrets
import smtplib
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

MAX_RCPT = 8
SMTP_TIMEOUT = 12
_CACHE_TTL = 24 * 3600
_cache: dict[str, tuple[float, object]] = {}
# Hosts such as Render and most clouds block port 25 for everyone. Asking once, of a server
# that is always there, saves a long wait per company and lets the app say why.
_PORT_TEST = "gmail-smtp-in.l.google.com"
BLOCKED_NOTE = "this server isn't allowed to ask mail servers"
_lock = threading.Lock()


def enabled() -> bool:
    return os.getenv("CONTACT_SMTP_CHECKS", "1").strip().lower() not in ("0", "false", "no", "off")


def _cached(key: str):
    with _lock:
        hit = _cache.get(key)
    if hit and time.time() - hit[0] < _CACHE_TTL:
        return hit[1]
    return None


def _store(key: str, value):
    with _lock:
        _cache[key] = (time.time(), value)
    return value


def port_open() -> bool:
    hit = _cached("port25")
    if hit is not None:
        return bool(hit)
    try:
        socket.create_connection((_PORT_TEST, 25), timeout=5).close()
        return _store("port25", True)
    except OSError:
        return _store("port25", False)


def mx_hosts(domain: str) -> list[str]:
    """Mail servers for a domain, best first. [] when it takes no mail."""
    key = f"mx:{domain}"
    hit = _cached(key)
    if hit is not None:
        return hit  # type: ignore[return-value]
    hosts: list[str] = []
    try:
        import dns.resolver
        ans = dns.resolver.resolve(domain, "MX", lifetime=8)
        recs = sorted((r.preference, str(r.exchange).rstrip(".")) for r in ans)
        hosts = [h for _, h in recs if h and h != "."]
    except Exception:
        try:  # RFC 5321: no MX -> the A record takes mail
            import dns.resolver
            dns.resolver.resolve(domain, "A", lifetime=8)
            hosts = [domain]
        except Exception:
            hosts = []
    return _store(key, hosts)


@dataclass
class DomainCheck:
    domain: str
    mx: list[str] = field(default_factory=list)
    reachable: bool = False          # we got an SMTP conversation going
    catch_all: Optional[bool] = None # None = couldn't tell
    results: dict[str, str] = field(default_factory=dict)  # address -> accept | reject | unknown
    note: str = ""


def _helo_name() -> str:
    name = os.getenv("CONTACT_HELO_DOMAIN", "").strip()
    if name:
        return name
    try:
        fq = socket.getfqdn()
        return fq if "." in fq else "localhost.localdomain"
    except Exception:
        return "localhost.localdomain"


def _classify(code: int, msg: bytes) -> str:
    text = (msg or b"").decode("utf-8", "replace").lower()
    if code in (250, 251):
        return "accept"
    if code in (550, 551, 553, 554):
        # Some servers answer 550 for policy reasons (blocked sender IP), not a missing user.
        policy = any(w in text for w in ("spamhaus", "blocked", "blacklist", "block list", "reputation",
                                          "not permitted to relay", "relay access denied", "access denied, banned",
                                          "too many", "rate limit"))
        return "unknown" if policy else "reject"
    return "unknown"


def check(domain: str, addresses: list[str], *, connect=None) -> DomainCheck:
    """Ask the domain's mail server about each address (catch-all probe first).

    connect(host) -> an smtplib.SMTP-like object; injectable for tests."""
    domain = domain.lower()
    addresses = list(dict.fromkeys(a.lower() for a in addresses))[:MAX_RCPT - 1]
    out = DomainCheck(domain=domain)
    if not enabled():
        out.note = "mailbox checks are turned off"
        out.results = {a: "unknown" for a in addresses}
        return out

    known: dict[str, str] = {}
    cached = _cached(f"smtp:{domain}")
    if isinstance(cached, DomainCheck):
        out.mx, out.reachable, out.catch_all = cached.mx, cached.reachable, cached.catch_all
        known = dict(cached.results)
    todo = [a for a in addresses if a not in known]

    out.mx = out.mx or mx_hosts(domain)
    if not out.mx:
        out.note = "this domain receives no email"
        out.results = {a: "reject" for a in addresses}
        return _store(f"smtp:{domain}", out)

    if connect is None and not port_open():
        out.note = BLOCKED_NOTE
    elif todo and (out.catch_all is None or out.reachable):
        connect = connect or (lambda host: smtplib.SMTP(host, 25, timeout=SMTP_TIMEOUT))
        for host in out.mx[:2]:
            try:
                s = connect(host)
            except (OSError, smtplib.SMTPException) as e:
                out.note = f"could not reach the mail server ({type(e).__name__})"
                continue
            try:
                code, _ = s.ehlo(_helo_name())
                if code >= 400:
                    s.helo(_helo_name())
                code, msg = s.mail("")
                if code >= 400:
                    out.note = "the mail server refused the check"
                    break
                out.reachable = True
                if out.catch_all is None:
                    probe = f"applyr-{secrets.token_hex(6)}@{domain}"
                    c, m = s.rcpt(probe)
                    v = _classify(c, m)
                    out.catch_all = True if v == "accept" else (False if v == "reject" else None)
                for a in todo:
                    c, m = s.rcpt(a)
                    known[a] = _classify(c, m)
            except (OSError, smtplib.SMTPException) as e:
                out.note = f"the mail server closed the check ({type(e).__name__})"
            finally:
                try:
                    s.quit()
                except Exception:
                    try:
                        s.close()
                    except Exception:
                        pass
            if out.reachable:
                break

    out.results = {a: known.get(a, "unknown") for a in addresses}
    merged = DomainCheck(domain, out.mx, out.reachable, out.catch_all, known, out.note)
    _store(f"smtp:{domain}", merged)
    return out


def clear_cache():
    with _lock:
        _cache.clear()
