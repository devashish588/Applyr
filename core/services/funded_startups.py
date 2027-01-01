"""Indian startups that raised money in the last hours or days, and who to write to.

GET  /api/funded?hours=48          the rounds announced in that window, newest first
POST /api/funded/<id>/contact      look for the founder's contact (counts as one of the day's searches)
"""
from __future__ import annotations

import contextvars
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from flask import Blueprint, jsonify, request
from psycopg2.extras import Json, RealDictCursor

from core.services import auth_service, funding_news, my_jobs
from core.services.auth_service import db_conn

logger = logging.getLogger(__name__)
bp = Blueprint("funded", __name__)

_TRACKER = "https://analyticsindiamag.com/trackers/india-ai-funding"
SOURCES = (("Entrackr", "https://entrackr.com/rss"), ("Inc42", "https://inc42.com/feed/"),
           ("YourStory", "https://yourstory.com/feed"), ("Analytics India Magazine", _TRACKER))
WINDOWS = (24, 48, 168)
KEEP_DAYS = 30
SAME_ROUND_DAYS = 45    # the same company again within this time is the same round, reported again
REFRESH_SECONDS = 3600
_state = {"at": 0.0, "failed": []}
_lock = threading.Lock()


# ── reading and saving ────────────────────────────────────────────────────────
def _read(source) -> list[dict] | None:
    """One source's rounds, or None when it could not be read."""
    from core.services.job_source_adapters import _http_get  # respects robots.txt
    name, url = source
    try:
        _status, text, cat = _http_get(url)
        if cat:
            raise RuntimeError(cat)
        rounds = funding_news.read_tracker(text, url) if url == _TRACKER else funding_news.read_feed(text)
        return [{**r, "source": name} for r in rounds]
    except Exception as e:
        logger.warning("[funded] %s could not be read: %s", name, type(e).__name__)
        return None


def save(rounds: list[dict], now: datetime | None = None) -> int:
    """Add new rounds; a round already known gains the missing facts and the extra link."""
    now, added = now or datetime.now(timezone.utc), 0
    with db_conn() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT pg_advisory_xact_lock(46)")
        for r in sorted(rounds, key=lambda r: r["announced_at"]):
            key = funding_news.company_key(r["company"])
            if not key or not now - timedelta(days=KEEP_DAYS) < r["announced_at"] <= now + timedelta(hours=1):
                continue
            link = {"name": r["source"], "url": r["url"]}
            cur.execute("SELECT * FROM funding_rounds WHERE company_key = %s AND announced_at BETWEEN %s AND %s ORDER BY id LIMIT 1",
                        (key, r["announced_at"] - timedelta(days=SAME_ROUND_DAYS), r["announced_at"] + timedelta(days=SAME_ROUND_DAYS)))
            old = cur.fetchone()
            if old is None:
                cur.execute("INSERT INTO funding_rounds (company, company_key, amount, round, investors, city, sector, founders, announced_at, sources) "
                            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                            (r["company"], key, r["amount"], r["round"], r["investors"], r["city"], r["sector"],
                             Json(r["founders"]), r["announced_at"], Json([link])))
                added += 1
                continue
            sources = old["sources"] if link["url"] in {s["url"] for s in old["sources"]} else old["sources"] + [link]
            facts = [old[k] or r[k] for k in ("amount", "round", "investors", "city", "sector", "founders")]
            cur.execute("UPDATE funding_rounds SET amount=%s, round=%s, investors=%s, city=%s, sector=%s, founders=%s, "
                        "announced_at=LEAST(announced_at, %s), sources=%s WHERE id=%s",
                        (*facts[:5], Json(facts[5]), r["announced_at"], Json(sources), old["id"]))
        conn.commit()
    return added


def refresh(force: bool = False) -> int:
    """Read the news again, at most once an hour. Returns how many new rounds were added."""
    with _lock:
        if not force and time.monotonic() - _state["at"] < REFRESH_SECONDS and _state["at"]:
            return 0
        with ThreadPoolExecutor(max_workers=len(SOURCES)) as pool:
            got = list(pool.map(_read, SOURCES))
        _state["failed"] = [s[0] for s, r in zip(SOURCES, got) if r is None]
        added = save([r for rounds in got for r in rounds or []])
        # When nothing could be read, try again on the next visit.
        _state["at"] = time.monotonic() if len(_state["failed"]) < len(SOURCES) else 0.0
        return added


def after_run() -> int:
    try:
        return refresh(force=True)
    except Exception as e:  # migration 036 not run yet
        logger.warning("[funded] skipped: %s", type(e).__name__)
        return 0


def count_recent(conn, days: int = 7) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('funding_rounds')")
        if cur.fetchone()[0] is None:
            return 0
        cur.execute("SELECT COUNT(*) FROM funding_rounds WHERE announced_at > NOW() - make_interval(days => %s)", (days,))
        return cur.fetchone()[0]


# ── showing ───────────────────────────────────────────────────────────────────
def _round(round_id: int) -> dict | None:
    with db_conn() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT * FROM funding_rounds WHERE id = %s", (round_id,))
        row = cur.fetchone()
        return dict(row) if row else None


def recent(user_id, hours: int) -> dict:
    with db_conn() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT * FROM funding_rounds WHERE announced_at > NOW() - make_interval(hours => %s) "
                    "ORDER BY announced_at DESC, id DESC", (max(WINDOWS),))
        rows = [dict(r) for r in cur.fetchall()]
        roles: dict[str, list] = {}
        if rows:
            cur.execute("""SELECT id, title, location, fit_flags, regexp_replace(LOWER(company), '[^a-z0-9]', '', 'g') AS key FROM """ + my_jobs.source() + """
                           WHERE closed_at IS NULL AND hidden_at IS NULL AND is_duplicate_of IS NULL
                             AND regexp_replace(LOWER(company), '[^a-z0-9]', '', 'g') = ANY(%s) ORDER BY id DESC""",
                        ([r["company_key"] for r in rows],))
            for j in cur.fetchall():
                roles.setdefault(j["key"], []).append({"id": j["id"], "title": j["title"], "location": j["location"],
                                                       "fits": (j["fit_flags"] or "[]") == "[]"})
        cur.execute("SELECT DISTINCT ON (source_url) source_url, id FROM contact_searches WHERE user_id IS NOT DISTINCT FROM %s "
                    "AND source_url LIKE 'funding:%%' AND status <> 'failed' AND created_at > NOW() - INTERVAL '30 days' "
                    "ORDER BY source_url, created_at DESC", (user_id,))
        searches = {r["source_url"]: r["id"] for r in cur.fetchall()}
    now = datetime.now(timezone.utc)
    inside = lambda r, h: r["announced_at"] > now - timedelta(hours=h)
    shown = [{k: r[k] for k in ("id", "company", "amount", "round", "investors", "city", "sector", "founders", "sources")}
             | {"announced_at": r["announced_at"].isoformat(), "roles": sorted(roles.get(r["company_key"], []), key=lambda j: not j["fits"])[:5],
                "search_id": searches.get(f"funding:{r['id']}")} for r in rows if inside(r, hours)]
    return {"rounds": shown, "counts": {str(h): sum(inside(r, h) for r in rows) for h in WINDOWS}}


@bp.route("/api/funded", methods=["GET"])
def funded():
    try:
        hours = int(request.args.get("hours", 48))
    except ValueError:
        hours = 0
    if hours not in WINDOWS:
        return jsonify({"error": f"hours must be one of {', '.join(map(str, WINDOWS))}"}), 400
    try:
        refresh()
        return jsonify({**recent(auth_service.current_user_id(), hours), "not_read": _state["failed"]})
    except Exception as e:
        logger.error("[funded] list unavailable: %s", type(e).__name__)
        return jsonify({"error": "The startup list isn't set up on this server yet: its database needs an update."}), 503


@bp.route("/api/funded/<int:round_id>/contact", methods=["POST"])
@auth_service.login_required
def find_contact(round_id):
    from core.services.contacts import job_reader, routes, store
    from core.services.contacts.people import Evidence, Person
    uid, r = auth_service.current_user_id(), _round(round_id)
    if not r:
        return jsonify({"error": "Not found"}), 404
    if store.searches_today(uid) >= store.LIMITS["searches_per_day"]:
        return jsonify({"error": f"You've used today's {store.LIMITS['searches_per_day']} contact searches. Try again tomorrow."}), 429
    article = r["sources"][0]
    funding = {"amount": r["amount"], "round": r["round"], "url": article["url"]}
    founders = [Person(name=n, role="Founder", in_news=True, evidence=[Evidence(article["url"], f"{article['name']} names them as a founder")])
                for n in r["founders"]]
    raised = " ".join(x for x in (f"{r['company']} raised {r['amount'] or 'funding'}", f"in a {r['round']} round" if r["round"] else "") if x)
    info = job_reader.JobInfo(company=r["company"], text=raised + ".")
    if not routes.use_given_domain(info, (request.get_json(silent=True) or {}).get("domain")):
        return jsonify({"error": "That doesn't look like the company's own domain."}), 400
    sid = store.create_search(uid, source_url=f"funding:{round_id}", company=r["company"], domain=info.domain)
    run = contextvars.copy_context().run  # keeps this person's AI keys
    threading.Thread(target=run, args=(routes._run_search, sid, uid, info),
                     kwargs={"extra": founders, "funding": funding}, daemon=True).start()
    return jsonify({"id": sid, "status": "running"}), 202
