"""
Applyr v2.1 — Flask API Server
Pure JSON API backend — no HTML rendering.
The frontend is a separate Next.js app in frontend/.

Run:
    python ui/app.py
    → http://localhost:5000/api/...
"""

import contextvars
import io
import json
import logging
import os
import queue
import sys
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

from flask import Flask, Response, jsonify, make_response, request, session, redirect, stream_with_context, render_template, send_file, send_from_directory
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from markupsafe import escape
from werkzeug.utils import secure_filename
import psycopg2
from psycopg2.extras import RealDictCursor

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env", override=True)

from db.db_client import get_db

from core.services.match_service import MatchService, get_match_service
from core.models import Profile, Resume, SeniorityLevel, MatchAnalysis
from core.services.gmail_service import GmailService, get_gmail_service
from core.services import auth_service
from core.services import my_jobs
from core.services import profile_store
from core.services.master_resume_service import why_refused
from core.services.application_service import NotFoundError
from core.services.found_on import add_found_on, describe
from core.ai import keys as ai_keys

app = Flask(__name__)
_CORS_ORIGINS = ["http://localhost:3000", "http://127.0.0.1:3000", "http://localhost:5173", "http://127.0.0.1:5173"]
_frontend_url = os.getenv("FRONTEND_URL", "").strip()
if _frontend_url:
    _CORS_ORIGINS.append(_frontend_url)
CORS(
    app,
    resources={r"/api/*": {"origins": _CORS_ORIGINS}},
    supports_credentials=True,
)
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024
app.config["UPLOAD_FOLDER"]      = os.getenv("UPLOAD_DIR", str(ROOT / "uploads"))

_DEV_SECRET_KEY = "dev-secret-change-me"
_secret_key = os.getenv("SECRET_KEY", _DEV_SECRET_KEY)
# REQUIRE_AUTH=true marks a real public deployment (see below) — the one case
# where a forgeable session cookie / Fernet key actually matters. Fail loudly
# rather than silently signing cookies and encrypting BYOK keys with a secret
# that's checked into this repo.
if os.getenv("REQUIRE_AUTH", "false").lower() == "true" and _secret_key == _DEV_SECRET_KEY:
    raise RuntimeError(
        "REQUIRE_AUTH is true but SECRET_KEY is unset (or still the dev default). "
        "Set a real random SECRET_KEY before running with public signups enabled."
    )
app.config["SECRET_KEY"] = _secret_key
# Cross-site cookie config for prod (separate frontend/backend hosts); dev proxy stays "Lax".
app.config["SESSION_COOKIE_SAMESITE"] = os.getenv("SESSION_COOKIE_SAMESITE", "Lax")
app.config["SESSION_COOKIE_SECURE"]   = os.getenv("SESSION_COOKIE_SECURE", "false").lower() == "true"
# Firebase Hosting forwards only a cookie named "__session" to Cloud Run, so the
# Firebase + Cloud Run deploy sets SESSION_COOKIE_NAME=__session.
app.config["SESSION_COOKIE_NAME"]     = os.getenv("SESSION_COOKIE_NAME", "session")


def public_base_url() -> str:
    """The address users reach the app at. Behind Firebase Hosting the request's
    own host is the Cloud Run URL, so OAuth redirects use PUBLIC_URL when set."""
    return (os.getenv("PUBLIC_URL", "").strip() or request.host_url).rstrip("/")

def _rate_limit_key() -> str:
    """Signed-in people each get their own limits. Everyone reaches us through the
    same proxies, so an address alone would make all of them share one."""
    uid = auth_service.current_user_id()
    return f"user:{uid}" if uid is not None else get_remote_address()


limiter = Limiter(
    _rate_limit_key,
    app=app,
    default_limits=["200 per hour"],
    storage_uri="memory://",
)

# Routes that work without a logged-in session. Everything else under /api/*
# requires auth (Phase 2: Google OAuth, no passwords). Non-API routes (static
# frontend, health check) are also exempt.
# The opt-out pair is for people who got an email and have no account.
_AUTH_EXEMPT_PREFIXES = ("/api/auth/", "/api/healthz", "/api/opt-outs")

# Login is mandatory only for the public multi-user deployment. The existing
# single-user/local mode (this app's original design, still exercised by the
# whole pre-Phase-2 test suite) keeps working with no login at all —
# user_id stays None throughout, which every Phase-2b service method treats
# as "legacy owner data". Set REQUIRE_AUTH=true only for a public deployment
# where strangers can sign up.
REQUIRE_AUTH = os.getenv("REQUIRE_AUTH", "false").lower() == "true"


@app.before_request
def _require_login():
    if not REQUIRE_AUTH:
        return None
    path = request.path
    if not path.startswith("/api/"):
        return None
    if any(path.startswith(p) for p in _AUTH_EXEMPT_PREFIXES):
        return None
    uid = auth_service.current_user_id()
    if uid is not None and _signed_out_elsewhere(uid):
        session.clear()
        uid = None
    if uid is None:
        return jsonify({"error": "Authentication required"}), 401
    return None


def _signed_out_elsewhere(uid: int) -> bool:
    """A new password ends the sign-ins made before it."""
    from core.services import password_reset
    try:
        return float(session.get("at") or 0) < password_reset.signed_out_since(uid)
    except Exception as e:
        logger.warning("[auth] could not check the sign-in's age: %s", type(e).__name__)
        return False


def _start_session(user_id: int) -> None:
    session.clear()
    session["user_id"] = user_id
    session["at"] = time.time()


@app.after_request
def _no_shared_caching(resp):
    """API replies are per-user. Behind a CDN (Firebase Hosting) they must not be cached."""
    if request.path.startswith("/api/") and "Cache-Control" not in resp.headers:
        resp.headers["Cache-Control"] = "private, no-store"
    return resp


@app.before_request
def _bind_user_keys():
    """AI calls made while serving this request use the signed-in user's own keys."""
    from flask import g
    g._key_user_token = ai_keys.set_current_user(auth_service.current_user_id())


@app.teardown_request
def _unbind_user_keys(_exc=None):
    from flask import g
    token = g.pop("_key_user_token", None)
    if token is not None:
        try:
            ai_keys.reset_current_user(token)
        except ValueError:
            pass


@app.route("/api/healthz")
@limiter.exempt
def healthz():
    try:
        db = get_db()
        conn = db._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
        finally:
            db._put_conn(conn)
    except Exception:
        logger.exception("[healthz] DB connectivity check failed")
        return jsonify({"status": "error", "detail": "database unreachable"}), 503
    return jsonify({"status": "ok"}), 200


def _frontend_url() -> str:
    return os.getenv("FRONTEND_URL", "http://localhost:5173").rstrip("/")


def _sign_in_stopped(reason: str):
    """Back to the app's sign-in page, which explains the reason: cancelled, expired, busy or failed."""
    return redirect(f"{_frontend_url()}/?signin={reason}")


@app.route("/api/auth/login")
@limiter.limit("200 per hour", on_breach=lambda _limit: _sign_in_stopped("busy"))
def auth_login():
    try:
        flow = auth_service.build_auth_flow()
        authorization_url, state = flow.authorization_url(
            access_type="offline", include_granted_scopes="true", prompt="select_account"
        )
    except Exception:
        logger.exception("[auth] Could not start Google sign-in")
        return _sign_in_stopped("failed")
    session["oauth_state"] = state
    session["oauth_for"] = "reset" if request.args.get("reset") else "sign_in"
    session["oauth_code_verifier"] = getattr(flow.oauth2session, "_code_verifier", None)
    return redirect(authorization_url)


@app.route("/api/auth/callback")
@limiter.limit("200 per hour", on_breach=lambda _limit: _sign_in_stopped("busy"))
def auth_callback():
    state = session.get("oauth_state")
    if not state or request.args.get("state") != state:
        return _sign_in_stopped("expired")
    if request.args.get("error") == "access_denied":
        return _sign_in_stopped("cancelled")
    code = request.args.get("code")
    if not code:
        return _sign_in_stopped("failed")
    try:
        flow = auth_service.build_auth_flow(state=state)
        flow.oauth2session._code_verifier = session.get("oauth_code_verifier")
        flow.fetch_token(code=code)
        claims = auth_service.verify_id_token(flow.credentials.id_token)
        if session.get("oauth_for") == "reset":
            return _reset_with_google(claims)
        if auth_service.has_password_account(claims.get("email", "")):
            return _sign_in_stopped("password")
        with auth_service.db_conn() as conn:
            user_id = auth_service.upsert_user(
                conn, google_sub=claims["sub"], email=claims.get("email", ""), name=claims.get("name")
            )
            conn.commit()
    except Exception:
        logger.exception("[auth] Google OAuth callback failed")
        return _sign_in_stopped("failed")

    _start_session(user_id)
    return redirect(_frontend_url())


def _reset_with_google(claims: dict):
    """Google has just said whose address this is, so they may set its password."""
    from core.services import password_reset
    uid = password_reset.account_for(claims.get("email", ""))
    session.clear()
    if uid is None:
        return _sign_in_stopped("no_password")
    if not password_reset.google_vouches(claims):
        return _sign_in_stopped("not_vouched")
    session["may_reset"] = {"user_id": uid, "until": time.time() + 900}
    return redirect(f"{_frontend_url()}/reset-password")


@app.route("/api/auth/forgot", methods=["POST"])
@limiter.limit("30 per hour", on_breach=lambda _limit: _too_many_tries(_limit))
@limiter.limit("5 per hour", key_func=lambda: _email_limit_key(), on_breach=lambda _limit: _too_many_tries(_limit))
def auth_forgot():
    """Ask for a new password. The answer is the same whether or not the address has an account."""
    from core.services import password_reset
    email = str((request.get_json(silent=True) or {}).get("email") or "").strip().lower()
    if not auth_service.EMAIL_RE.fullmatch(email) or len(email) > 254:
        return jsonify({"error": "Enter a valid email address."}), 400
    by_email = password_reset.can_email()
    try:
        password_reset.ask(email)
    except psycopg2.errors.UndefinedTable:
        return jsonify({"error": "This can't be done yet: the server's database needs an update."}), 503
    if by_email:
        # In the background: how long it takes must not tell whether there is an account.
        threading.Thread(target=password_reset.send_link, args=(email, _frontend_url()), daemon=True).start()
    return jsonify({"how": "email" if by_email else "owner"})


@app.route("/api/auth/reset", methods=["GET", "POST"])
@limiter.limit("60 per hour", on_breach=lambda _limit: _too_many_tries(_limit))
def auth_reset():
    """GET: whether Google just vouched for this browser. POST: set the new password and sign in."""
    from core.services import password_reset
    may = session.get("may_reset") or {}
    vouched = may.get("user_id") if may.get("until", 0) > time.time() else None
    if request.method == "GET":
        return jsonify({"vouched": vouched is not None})
    data = request.get_json(silent=True) or {}
    try:
        uid = password_reset.use(str(data.get("password") or ""), str(data.get("token") or ""), vouched)
    except auth_service.SignInError as e:
        return jsonify({"error": str(e)}), 400
    except Exception:
        logger.exception("[auth] Setting a new password failed")
        return jsonify({"error": "Couldn't reach the database. Try again in a minute."}), 503
    _start_session(uid)
    return jsonify({"authenticated": True})


@app.route("/api/user/password", methods=["POST"])
@auth_service.login_required
@limiter.limit("10 per hour", on_breach=lambda _limit: _too_many_tries(_limit))
def change_password():
    from core.services import password_reset
    data = request.get_json(silent=True) or {}
    uid = auth_service.current_user_id()
    try:
        password_reset.change(uid, str(data.get("old") or ""), str(data.get("new") or ""))
    except auth_service.SignInError as e:
        return jsonify({"error": str(e)}), 400
    except psycopg2.errors.UndefinedColumn:
        return jsonify({"error": "The server's database needs an update before this can be done."}), 503
    _start_session(uid)  # this device stays signed in
    return jsonify({"success": True})


@app.route("/api/password-requests", methods=["GET", "POST"])
@auth_service.login_required
def password_requests():
    """For the owner, when the server can't send email: who forgot their password, and a link to send them."""
    from core.services import password_reset
    if not auth_service.is_owner(auth_service.current_user_id()):
        return jsonify({"requests": []}) if request.method == "GET" else (jsonify({"error": "Only the owner of this Applyr can do this."}), 403)
    try:
        if request.method == "GET":
            return jsonify({"requests": password_reset.waiting()})
        uid = (request.get_json(silent=True) or {}).get("user_id")
        made = password_reset.make_link(uid, _frontend_url()) if isinstance(uid, int) else None
        return jsonify(made) if made else (jsonify({"error": "That request is no longer waiting."}), 404)
    except psycopg2.errors.UndefinedTable:
        return jsonify({"requests": []})


def _email_limit_key() -> str:
    """One account's guesses are counted together, wherever they come from."""
    return "signin:" + str((request.get_json(silent=True) or {}).get("email") or "").strip().lower()[:254]


def _too_many_tries(_limit):
    return make_response(jsonify({"error": "Too many tries. Wait 15 minutes and try again."}), 429)


def _email_session(make_user_id):
    data = request.get_json(silent=True) or {}
    try:
        user_id = make_user_id(str(data.get("email") or ""), str(data.get("password") or ""), str(data.get("name") or ""))
    except auth_service.SignInError as e:
        return jsonify({"error": str(e)}), 400
    except auth_service.EmailSignInNotReady:
        logger.error("[auth] Email sign-in needs db/migrations/033_email_sign_in.sql")
        return jsonify({"error": "Email sign-in isn't set up on this server yet: its database needs an update."}), 503
    except Exception:
        logger.exception("[auth] Email sign-in failed")
        return jsonify({"error": "Couldn't reach the database. Try again in a minute."}), 503
    _start_session(user_id)
    return jsonify({"authenticated": True})


@app.route("/api/auth/email/register", methods=["POST"])
@limiter.limit("100 per hour", on_breach=_too_many_tries)
def auth_email_register():
    return _email_session(auth_service.register)


@app.route("/api/auth/email/login", methods=["POST"])
@limiter.limit("10 per 15 minutes", key_func=_email_limit_key, on_breach=_too_many_tries)
def auth_email_login():
    return _email_session(lambda email, password, _name: auth_service.sign_in(email, password))


@app.route("/api/auth/logout", methods=["POST"])
def auth_logout():
    session.clear()
    return jsonify({"status": "logged_out"})


@app.route("/api/auth/me")
@limiter.exempt  # every visitor's page asks this first
def auth_me():
    # login_required tells the page a signed-out visitor from a local install without sign-in.
    signed_out = {"authenticated": False, "login_required": REQUIRE_AUTH,
                  "google": auth_service.google_configured()}
    user_id = auth_service.current_user_id()
    if user_id is None:
        return jsonify(signed_out), 200
    with auth_service.db_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT id, email, name, llm_provider, to_jsonb(users) ->> 'password_hash' IS NOT NULL AS has_password FROM users WHERE id=%s", (user_id,))
            row = cur.fetchone()
    if not row or _signed_out_elsewhere(user_id):
        session.clear()
        return jsonify(signed_out), 200
    return jsonify({"authenticated": True, "user": dict(row)})


@app.route("/api/user/api-key", methods=["GET"])
@auth_service.login_required
def get_user_api_key_status():
    """Per provider: whose key is used (yours / the server's) and a masked preview of yours."""
    user_id = auth_service.current_user_id()
    mine = ai_keys.stored_keys(user_id)
    providers = {}
    for prov, (env, _ph) in ai_keys.PROVIDERS.items():
        _key, origin = ai_keys.resolve(prov)
        providers[prov] = {
            "configured": bool(origin),
            "source": origin,  # "user" | "server" | None
            "masked_key": auth_service.mask_api_key(mine[prov]) if prov in mine else None,
            "env_var": env,
        }
    return jsonify({"configured": any(p["configured"] for p in providers.values()), "providers": providers})


@app.route("/api/user/api-key", methods=["POST"])
@auth_service.login_required
@limiter.limit("20 per hour")
def set_user_api_key():
    data = request.get_json(silent=True) or {}
    api_key = (data.get("api_key") or "").strip()
    provider = (data.get("provider") or "groq").strip().lower()
    if provider not in ai_keys.PROVIDERS:
        return jsonify({"error": f"Unknown provider. Use one of: {', '.join(ai_keys.PROVIDERS)}"}), 400
    if not api_key or len(api_key) < 8 or any(c.isspace() for c in api_key):
        return jsonify({"error": "Paste the full API key"}), 400
    ok, message = ai_keys.check_key(provider, api_key)
    if not ok:
        return jsonify({"error": message}), 400
    ai_keys.save_key(auth_service.current_user_id(), provider, api_key)
    return jsonify({"status": "saved", "provider": provider, "message": message,
                    "masked_key": auth_service.mask_api_key(api_key)})


@app.route("/api/user/api-key", methods=["DELETE"])
@auth_service.login_required
def revoke_user_api_key():
    provider = (request.args.get("provider") or "").strip().lower() or None
    if provider and provider not in ai_keys.PROVIDERS:
        return jsonify({"error": "Unknown provider"}), 400
    ai_keys.remove_key(auth_service.current_user_id(), provider)
    return jsonify({"status": "revoked", "provider": provider})


@app.route("/api/user/export", methods=["GET"])
@auth_service.login_required
def export_user_data():
    user_id = auth_service.current_user_id()
    if request.args.get("file"):
        return send_file(io.BytesIO(auth_service.export_file(user_id)), mimetype="application/zip", as_attachment=True, download_name="applyr-my-data.zip")
    data = auth_service.export_user_data(user_id)
    return jsonify({"success": True, "data": data})


@app.route("/api/user/account", methods=["DELETE"])
@auth_service.login_required
def delete_user_account():
    """Delete the account and everything in it. The person types their address, so a stray click can't."""
    user_id = auth_service.current_user_id()
    with auth_service.db_conn(autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("SELECT email FROM users WHERE id = %s", (user_id,))
        email = (cur.fetchone() or [""])[0]
    if str((request.get_json(silent=True) or {}).get("email") or "").strip().lower() != (email or "").lower():
        return jsonify({"error": "Type your email address exactly to confirm."}), 400
    auth_service.delete_user(user_id)
    session.clear()
    return jsonify({"status": "deleted"})

logging.basicConfig(
    level=getattr(logging, os.getenv("LOG_LEVEL", "INFO")),
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

ALLOWED_JD     = {"pdf", "png", "jpg", "jpeg", "txt"}
ALLOWED_RESUME = {"pdf", "docx", "doc", "txt"}

# SSE event queues keyed by run_id
_pipeline_queues: dict[str, queue.Queue] = {}
# Each progress stream ends after this many seconds and the browser reconnects.
# Firebase Hosting cuts any request at 60s, and on Cloud Run's request-billed
# CPU an open stream is what keeps a discovery run's thread running. 0 = never.
SSE_CYCLE_SECONDS = float(os.getenv("SSE_CYCLE_SECONDS", "25"))
SSE_IDLE_TIMEOUT_SECONDS = 120  # no event at all for this long: tell the page

# Roles and search strategy worked out when a resume is uploaded, in memory, for
# each account: {user_id: {"roles": [...], "strategy": {...}}}. None = no accounts.
_resume_insights: dict[int | None, dict] = {}


def _inferred_roles() -> list[str]:
    return _resume_insights.get(auth_service.current_user_id(), {}).get("roles", [])


def _remember_resume_insights(skills) -> None:
    if isinstance(skills, dict):
        skills = [s for v in skills.values() if isinstance(v, list) for s in v]
    skills = skills or []
    roles = _infer_roles_from_skills(skills)
    _resume_insights[auth_service.current_user_id()] = {"roles": roles, "strategy": {
        "roles": roles,
        "locations": ["India", "Remote"],
        "keywords": skills[:10],
        "query": _build_search_query(roles, skills),
    }}


# Open the database pool and check the schema while the server starts, so the first
# request doesn't wait for it.
get_db()


# ── Helpers ───────────────────────────────────────────────────────────────────
def _ext(filename: str) -> str:
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""

def _allowed(filename, allowed_set):
    return _ext(filename) in allowed_set

def _sanitize_company(company) -> str:
    """Never return None for a company name; return 'Company unknown' for missing/placeholder values."""
    if not company or str(company).strip().lower() in ("none", "null", "n/a", "", "unknown", "unknown company", "company not found", "company not extracted"):
        return "Company unknown"
    return str(company).strip()


# ── Phase 45: resume-version staleness guard for persisted match baselines ──
# Cross-phase contract (Phase 42 → Phase 44): a Resume Studio edit bumps
# resumes.version, but persisted match_details_json baselines are resume-derived
# evidence. A baseline computed against resume vN MUST NOT be silently reused
# after the resume moves to vN+1. Freshly persisted baselines carry a
# "_resume_version" marker; persisted baselines whose marker is missing or
# mismatched are treated as stale and recomputed once (then re-marked, so
# steady state is exact). No-resume (None version) preserves legacy reuse;
# recompute failure falls back to the previous baseline (job never left
# unscored, availability never worse than before).
_BASELINE_RESUME_MARKER = "_resume_version"


def _active_resume_version():
    """Which resume match results should come from now (see _resume_version_of). Never raises."""
    try:
        from core.services.master_resume_service import get_master_resume_service
        return _resume_version_of(get_master_resume_service().get_active())
    except Exception:
        return None


def _resume_version_of(rec):
    """The version (int) of an active resume record, or None. For a signed-in account
    a text naming the account too, since two people's resumes can share a version."""
    v = (rec or {}).get("version")
    v = v if isinstance(v, int) and not isinstance(v, bool) else None
    uid = ai_keys.current_user()
    return v if uid is None else f"u{uid}r{v or 0}"


def _can_save_matches() -> bool:
    """Each account's match results are saved apart. Before migration 037 they went on the shared
    job row, so only when one person uses it."""
    uid = ai_keys.current_user()
    return uid is None or my_jobs.acting() is not None or ai_keys.single_user_id() == uid


def _baseline_is_fresh(baseline, resume_version) -> bool:
    """True when a persisted baseline may be reused for the current resume."""
    if not isinstance(baseline, dict) or "final_score" not in baseline:
        return False
    if resume_version is None:
        return True  # no active resume: legacy reuse (adapter degrades gracefully)
    return baseline.get(_BASELINE_RESUME_MARKER) == resume_version


def _stamp_baseline(baseline, resume_version):
    """Return a copy of baseline carrying the resume-version marker."""
    stamped = dict(baseline) if isinstance(baseline, dict) else {}
    if isinstance(resume_version, (int, str)) and not isinstance(resume_version, bool):
        stamped[_BASELINE_RESUME_MARKER] = resume_version
    return stamped


def _writeback_fit_score(job, old_baseline, new_score):
    """fit_score to save with a freshly computed rule baseline, or None to keep the stored one.

    The AI pipeline saves fit_score without a baseline; that score stays. Only a
    score an earlier baseline wrote (it equals that baseline's final_score) is refreshed."""
    current = job.get("fit_score")
    if current is None:
        return new_score
    try:
        if isinstance(old_baseline, dict) and int(round(float(old_baseline.get("final_score")))) == int(current):
            return new_score
    except (TypeError, ValueError):
        pass
    return None


def _model_baseline(baseline):
    """Strip internal marker keys before MatchAnalysis validation."""
    if not isinstance(baseline, dict):
        return baseline
    return {k: v for k, v in baseline.items() if not k.startswith("_")}


# ── Phase 26: Job → Application status enrichment (single batched query, no N+1) ──
# Semantics (locked):
#   Total Jobs in Library = COUNT(*) FROM jobs WHERE is_duplicate_of IS NULL (canonical)
#   Visible Jobs = current GET /api/jobs page (server-side pagination;
#     Phase 43: filtered canonical universe, hidden excluded)
#   Discovered This Run = run_log.jobs_found
#   New This Run = run_log.jobs_inserted
#   Already Known = Discovered - New
#   Ready to Send = COUNT(*) FROM applications WHERE current_state='READY_TO_APPLY' (backlog, not run)
# Application status per job is resolved via effective job_id (is_duplicate_of → canonical),
# preferring active (non-CLOSED) latest attempt, else latest overall. Honest null when none.

def _enrich_jobs_with_application_status(jobs: list[dict]) -> list[dict]:
    """Attach `application_status` to each job dict in-place, batched (1 query)."""
    if not jobs:
        return jobs
    # Map effective canonical id for each job
    eff_ids: list[int] = []
    job_to_eff: dict[int, int] = {}
    for j in jobs:
        try:
            jid = int(j.get("id"))
        except Exception:
            continue
        dup = j.get("is_duplicate_of")
        try:
            eff = int(dup) if dup not in (None, "", "0") else jid
        except Exception:
            eff = jid
        job_to_eff[id(j)] = eff
        eff_ids.append(eff)
    if not eff_ids:
        for j in jobs:
            j["application_status"] = None
        return jobs
    uniq_eff = list({int(x) for x in eff_ids if x})
    # Single batched lookup
    try:
        conn = get_db()._conn()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    "SELECT id, job_id, current_state, attempt_number, created_at, last_state_change_at, submitted_at "
                    "FROM applications WHERE job_id = ANY(%s) AND user_id IS NOT DISTINCT FROM %s "
                    "ORDER BY job_id, attempt_number DESC, id DESC",
                    (uniq_eff, ai_keys.current_user()),
                )
                rows = cur.fetchall()
        finally:
            try:
                get_db()._put_conn(conn)
            except Exception:
                pass
        # Pick per job_id: first non-CLOSED if any, else latest
        best_by_job: dict[int, dict] = {}
        grouped: dict[int, list[dict]] = {}
        for r in rows:
            grouped.setdefault(int(r["job_id"]), []).append(dict(r))
        for jid, lst in grouped.items():
            # lst already ordered desc by attempt_number
            active = next((x for x in lst if x.get("current_state") != "CLOSED"), None)
            best_by_job[jid] = active if active else lst[0]
        for j in jobs:
            eff = job_to_eff.get(id(j))
            app = best_by_job.get(eff) if eff is not None else None
            if not app:
                j["application_status"] = None
            else:
                j["application_status"] = {
                    "state": app.get("current_state"),
                    "application_id": app.get("id"),
                    "applied_at": app.get("submitted_at"),
                    "updated_at": app.get("last_state_change_at") or app.get("created_at"),
                }
        return jobs
    except Exception as e:
        logger.debug(f"[app] enrich application_status failed (fail-open): {e}")
        for j in jobs:
            j.setdefault("application_status", None)
        return jobs

def _infer_roles_from_skills(skills: list[str]) -> list[str]:
    """Infer likely job roles from a skill set."""
    skill_lower = {s.lower() for s in skills}
    roles = []

    ml_keywords = {"machine learning", "scikit-learn", "tensorflow", "pytorch",
                   "keras", "xgboost", "deep learning", "nlp", "computer vision"}
    data_keywords = {"pandas", "numpy", "sql", "power bi", "tableau", "excel",
                     "data analysis", "statistics", "r", "spark"}
    ai_keywords = {"langchain", "llm", "openai", "gpt", "transformers",
                   "huggingface", "rag", "vector database"}
    web_keywords = {"react", "next.js", "node.js", "express", "django", "flask",
                    "fastapi", "html", "css", "javascript", "typescript"}
    backend_keywords = {"python", "java", "go", "rust", "c++", "docker",
                       "kubernetes", "aws", "gcp", "azure", "postgresql", "redis"}
    devops_keywords = {"docker", "kubernetes", "terraform", "ci/cd", "jenkins",
                      "github actions", "aws", "gcp"}

    if skill_lower & ml_keywords:
        roles.extend(["Machine Learning Engineer", "ML Intern"])
    if skill_lower & data_keywords:
        roles.extend(["Data Scientist", "Data Analyst"])
    if skill_lower & ai_keywords:
        roles.extend(["AI Engineer", "GenAI Engineer"])
    if skill_lower & web_keywords:
        roles.extend(["Full Stack Developer", "Frontend Developer"])
    if skill_lower & backend_keywords:
        roles.extend(["Backend Engineer", "Software Engineer"])
    if skill_lower & devops_keywords:
        roles.append("DevOps Engineer")

    # Deduplicate preserving order
    seen = set()
    unique = []
    for r in roles:
        if r not in seen:
            seen.add(r)
            unique.append(r)
    return unique or ["Software Engineer"]


# ── Match helpers ──────────────────────────────────────────────────────────────

def _load_profile_for_match() -> Profile:
    """Load this person's profile and resume data."""
    profile = Profile()
    try:
        profile = Profile(**profile_store.load())
    except Exception as e:
        logger.warning("Failed to load profile: %s", e)

    # Try to enhance with resume data
    try:
        resume_data = _active_resume_record() or get_db().get_resume_data()
        if resume_data:
            roles = resume_data.get("roles_json", [])
            if roles and not profile.inferred_roles:
                profile.inferred_roles = roles if isinstance(roles, list) else []
            skills = resume_data.get("skills_json", {})
            if isinstance(skills, dict):
                for k, v in skills.items():
                    if k not in profile.skills:
                        profile.skills[k] = v
            elif isinstance(skills, list):
                if "parsed" not in profile.skills:
                    profile.skills["parsed"] = skills
    except Exception as e:
        logger.warning("Failed to load resume data: %s", e)

    return profile


def _build_match_service() -> MatchService:
    """Build a MatchService with profile and resume."""
    profile = _load_profile_for_match()

    # Try to build Resume model from resume_data
    resume = None
    try:
        resume_data = _active_resume_record() or get_db().get_resume_data()
        if resume_data and resume_data.get("parsed_json"):
            parsed = resume_data["parsed_json"]
            if isinstance(parsed, dict):
                resume = Resume(**parsed)
    except Exception as e:
        logger.warning("Failed to build Resume model: %s", e)

    return MatchService(profile=profile, resume=resume)


# ── SSE stream ────────────────────────────────────────────────────────────────
_TERMINAL_STEPS = ("done", "error", "blocked", "timeout")
_DONE_STATUSES = ("completed", "completed_empty", "completed_with_fallback",
                  "succeeded", "success", "partial")


def _final_event_from_run_log(run: dict, last_terminal: dict | None = None) -> dict | None:
    """The closing SSE event for a saved run, built from its run_log row.

    Returns None while the row still says running (no outcome to show yet).
    """
    status = (run.get("status") or "").strip()
    low = status.lower()
    base = {"pct": 100, "agent": "orchestrator", "status": status,
            "timestamp": run.get("finished_at"), "replay": True}
    if low in ("", "running"):
        return None
    if low in _DONE_STATUSES:
        results: dict = {}
        try:
            parsed = json.loads(run.get("summary_json") or "{}")
            if isinstance(parsed, dict):
                results = parsed
        except (TypeError, ValueError):
            pass
        for key in ("jobs_found", "jobs_filtered", "jobs_applied"):
            if results.get(key) is None and run.get(key) is not None:
                results[key] = run.get(key)
        from core.services.run_progress import finish_text
        msg = finish_text(results, status)
        if low == "partial" and run.get("error_summary"):
            msg += f" ({str(run['error_summary'])[:200]})"
        return {**base, "step": "done", "msg": msg, "results": results}
    if low == "blocked":
        reason = ""
        try:
            reason = (json.loads(run.get("summary_json") or "{}") or {}).get("reason") or ""
        except (TypeError, ValueError, AttributeError):
            pass
        return {**base, "step": "blocked", "blocked": True, "pct": 0,
                "msg": reason or (last_terminal or {}).get("message") or "Pipeline blocked"}
    msg = (run.get("error_summary") or (last_terminal or {}).get("message")
           or f"Run ended with status {status}")
    return {**base, "step": "error", "pct": 0, "msg": msg, "error": run.get("error_summary")}


def _saved_run_events(run_id: str) -> list[dict] | None:
    """Rebuild a run's SSE events from the database, for when no live queue exists
    (the run finished and its stream was consumed, or the backend restarted).

    Saved progress events are replayed as-is; the closing event is rebuilt from
    run_log so it carries the run's real status. Returns None for an unknown run.
    """
    db = get_db()
    run = db.get_run_log(run_id)
    if not run:
        return None
    events: list[dict] = []
    last_terminal = None
    for row in db.get_pipeline_events(run_id):
        if row.get("step") in _TERMINAL_STEPS:
            last_terminal = row
            continue
        events.append({
            "step": row.get("step") or "",
            "msg": row.get("message") or "",
            "pct": row.get("pct") or 0,
            "agent": row.get("agent") or "",
            "status": row.get("status") or "",
            "timestamp": row.get("timestamp"),
            "replay": True,
        })
    final = _final_event_from_run_log(run, last_terminal)
    if final:
        events.append(final)
    return events


def _may_read_run(run_id: str) -> bool:
    """A run's log is for the account that started it and the owner. A run with no
    account (scheduled, or older than migration 032) is the owner's."""
    user_id = auth_service.current_user_id()
    if auth_service.is_owner(user_id):
        return True
    return (get_db().get_run_log(run_id) or {}).get("user_id") == user_id


def _runs_shown_to() -> int | None:
    """Whose runs the signed-in account may list: only its own, or everyone's (None) for the owner."""
    user_id = auth_service.current_user_id()
    return None if auth_service.is_owner(user_id) else user_id


@app.route("/api/pipeline/stream/<run_id>")
def pipeline_stream(run_id):
    def generate():
        # Same answer as for a run that doesn't exist, so ids can't be probed.
        try:
            allowed = _may_read_run(run_id)
        except Exception as e:
            logger.warning(f"[app] Could not check who may read run {run_id}: {e}")
            yield f"data: {json.dumps({'step':'error','msg':'Could not load this run','pct':0,'status':'error'})}\n\n"
            return
        if not allowed:
            yield f"data: {json.dumps({'step':'error','msg':'Run not found','pct':0,'status':'error'})}\n\n"
            return
        q = _pipeline_queues.get(run_id)
        if not q:
            try:
                saved = _saved_run_events(run_id)
            except Exception as e:
                logger.warning(f"[app] Could not load saved run {run_id}: {e}")
                yield f"data: {json.dumps({'step':'error','msg':'Could not load this run','pct':0,'status':'error'})}\n\n"
                return
            if saved is None:
                yield f"data: {json.dumps({'step':'error','msg':'Run not found','pct':0,'status':'error'})}\n\n"
                return
            for event in saved:
                yield f"data: {json.dumps(event, default=str)}\n\n"
            return
        # The queue is dropped only once its last event is sent. A stream that
        # ends early (cycle over, tab closed) leaves it for the reconnect.
        finished = False
        started = time.monotonic()
        yield "retry: 2000\n\n"
        try:
            while True:
                wait = 5.0
                if SSE_CYCLE_SECONDS:
                    left = SSE_CYCLE_SECONDS - (time.monotonic() - started)
                    if left <= 0:
                        return
                    wait = min(wait, left)
                try:
                    event = q.get(timeout=wait)
                except queue.Empty:
                    if time.monotonic() - getattr(q, "last_put", started) > SSE_IDLE_TIMEOUT_SECONDS:
                        finished = True
                        yield f"data: {json.dumps({'step':'timeout','msg':'No activity','pct':0,'status':'timeout'})}\n\n"
                        return
                    yield ": ping\n\n"
                    continue
                if event.get("step") in ("done", "error", "blocked", "timeout"):
                    finished = True
                yield f"data: {json.dumps(event)}\n\n"
                if finished:
                    return
        finally:
            if finished:
                _pipeline_queues.pop(run_id, None)

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _emit_event(run_id: str, step: str, msg: str, pct: int = 0,
                agent: str = "", status: str = "running", **extra):
    """Push an SSE event AND persist it to DB."""
    ts = datetime.now().isoformat()
    event = {
        "step": step, "msg": msg, "pct": pct,
        "agent": agent, "status": status,
        "timestamp": ts, **extra
    }
    q = _pipeline_queues.get(run_id)
    if q:
        q.put(event)
        q.last_put = time.monotonic()
    # Persist to DB
    try:
        get_db().save_pipeline_event(run_id, {
            "timestamp": ts,
            "agent": agent,
            "step": step,
            "status": status,
            "message": msg,
            "duration_ms": extra.get("duration_ms"),
            "output": extra.get("output"),
            "error": extra.get("error"),
            "pct": pct,
        })
    except Exception as e:
        logger.warning(f"[app] Failed to persist pipeline event: {e}")


def _sanitize_worker_error(err: Exception) -> str:
    """Best-effort secret-safe worker error text (bounded, no credentials)."""
    try:
        from core.ai.errors import sanitize_exception_message as _san
        return _san(str(err))[:500]
    except Exception:
        return str(err)[:500]


def _close_run_terminal(run_id: str, status: str, errors_count: int = 0,
                        error_summary: str | None = None, summary: dict | None = None) -> bool:
    """Best-effort terminal run_log closure (Phase 37: no orphan `running` rows).

    Wraps update_run_log (which already sets finished_at and swallows DB
    errors internally). NEVER raises: terminal-persistence failure must not
    crash the worker or hide the original failure. Returns True if the
    close attempt was issued without a local error.
    """
    try:
        get_db().update_run_log(
            run_id,
            status=status,
            errors_count=errors_count,
            error_summary=error_summary,
            summary=summary,
        )
        return True
    except Exception as e:
        logger.error(f"[app] terminal run closure failed for {run_id}: {e}")
        return False


def _execute_pipeline_run(run_id: str, q: queue.Queue, job_text: str = None, job_file: str = None) -> bool:
    """Run-now worker body (extracted for testability; behavior unchanged).

    Returns True once a terminal run state has been persisted. Raises the
    original worker exception otherwise (caller guarantees closure).
    """
    from pipeline.orchestrator import Orchestrator
    orch = Orchestrator(run_id=run_id, event_callback=_emit_event)

    # ── HARD STOP: resume parsing failed or confidence too low ─────────
    if orch.resume_blocked:
        q.put({
            "step": "blocked",
            "pct": 0,
            "msg": orch.resume_block_reason,
            "blocked": True,
            "validation": {
                "name": bool(getattr(orch.parsed_resume, "name", None)) if orch.parsed_resume else False,
                "skills": bool(getattr(orch.parsed_resume, "skills", [])) if orch.parsed_resume else False,
                "experience": bool(getattr(orch.parsed_resume, "experience", [])) if orch.parsed_resume else False,
                "education": bool(getattr(orch.parsed_resume, "education", [])) if orch.parsed_resume else False,
                "projects": bool(getattr(orch.parsed_resume, "projects", [])) if orch.parsed_resume else False,
                "confidence": getattr(orch.parsed_resume, "confidence", 0) if orch.parsed_resume else 0,
            },
        })
        _close_run_terminal(
            run_id,
            status="blocked",
            errors_count=1,
            summary={"status": "blocked", "reason": orch.resume_block_reason},
        )
        logger.warning(f"[app] Pipeline BLOCKED: {orch.resume_block_reason}")
        return True  # <-- STOP. Do not run pipeline.

    _emit_event(run_id, "init", "Getting your resume and job preferences", 2, "orchestrator")

    t0 = time.time()
    results = orch.run_full_pipeline(
        triggered_by="manual" if (job_text or job_file) else "scheduled",
        job_text=job_text,
        job_file=job_file,
    )
    total_ms = int((time.time() - t0) * 1000)

    get_db().update_run_log(
        run_id,
        jobs_found=results.get("jobs_found", 0),
        jobs_filtered=results.get("jobs_filtered", 0),
        jobs_applied=results.get("jobs_applied", 0),
        emails_sent=results.get("emails_sent", 0),
        errors_count=len(results.get("errors", [])),
        status=results.get("status", "completed"),
        summary=results,
    )
    orch.save_run_summary()

    from core.services.run_progress import finish_text
    _emit_event(run_id, "done", finish_text(results, results.get("status") or ""), 100,
               "orchestrator", "done", duration_ms=total_ms,
               results=results)
    return True


def _run_pipeline_thread(run_id: str, job_text: str = None, job_file: str = None):
    """Run orchestrator in background, push SSE events."""
    q = queue.Queue()
    q.last_put = time.monotonic()  # read by pipeline_stream's idle check
    _pipeline_queues[run_id] = q

    def _run():
        # Phase 37: terminal closure is guaranteed — normal, failed, and
        # unexpected worker exits all persist a terminal run_log state, so a
        # run can never remain indefinitely `running` from this path.
        terminal_closed = False
        try:
            from core.services.run_claim import beating
            with beating(run_id):
                terminal_closed = _execute_pipeline_run(run_id, q, job_text, job_file)
        except Exception as e:
            safe = _sanitize_worker_error(e)
            logger.error(f"[app] Pipeline thread error: {safe}", exc_info=True)
            _close_run_terminal(
                run_id,
                status="failed",
                errors_count=1,
                error_summary=safe,
                summary={"status": "failed", "error": safe},
            )
            terminal_closed = True
            _emit_event(run_id, "error", safe, 0, "orchestrator", "error",
                       error=safe)
        except BaseException:
            # Worker killed (KeyboardInterrupt/SystemExit/etc.): still close
            # the run terminally, then let the thread die quietly.
            _close_run_terminal(
                run_id,
                status="failed",
                errors_count=1,
                error_summary="worker terminated without terminal state",
                summary={"status": "failed",
                         "error": "worker terminated without terminal state"},
            )
            terminal_closed = True
            logger.error(f"[app] Pipeline worker for {run_id} terminated without terminal state")
        finally:
            if not terminal_closed:
                # Last resort: any path that skipped closure above still
                # terminates the run instead of orphaning it.
                _close_run_terminal(
                    run_id,
                    status="failed",
                    errors_count=1,
                    error_summary="worker exited without terminal state",
                    summary={"status": "failed",
                             "error": "worker exited without terminal state"},
                )

    # Copy the request's context so the run keeps using the starting user's keys.
    _ctx = contextvars.copy_context()
    threading.Thread(target=_ctx.run, args=(_run,), daemon=True).start()


# ── Dashboard ─────────────────────────────────────────────────────────────────

@app.route("/")
def dashboard():
    return render_template("index.html")


# ── API Routes ────────────────────────────────────────────────────────────────

@app.route("/api/status")
def api_status():
    groq_key       = ai_keys.get_key("groq")
    tavily_key     = os.getenv("TAVILY_API_KEY", "")
    resume_path    = os.getenv("MASTER_RESUME_PDF", str(ROOT / "resume/master_resume.pdf"))
    apollo_key     = os.getenv("APOLLO_API_KEY", "")
    hunter_key     = os.getenv("HUNTER_API_KEY", "")
    clearbit_key   = os.getenv("CLEARBIT_API_KEY", "")
    scrapingbee_key = os.getenv("SCRAPINGBEE_API_KEY", "")
    gemini_key     = ai_keys.get_key("gemini")
    openrouter_key = ai_keys.get_key("openrouter")

    db = get_db()
    conn = None
    try:
        resume_data = db.get_resume_data()
        # The file in resume/ is the pre-accounts one: not a signed-in person's.
        resume_uploaded = os.path.exists(resume_path) if ai_keys.current_user() is None else bool(resume_data)
        conn = db._conn()

        # Email status via EmailSender (checks both Resend and Gmail)
        try:
            from email_module.sender import EmailSender
            sender = EmailSender()
            ps = sender.provider_status(auth_service.current_user_id())
            email_configured = ps.get("can_send", False)
            email_provider = ps.get("active_provider")
            email_account = ps.get("gmail", {}).get("account") or os.getenv("FROM_EMAIL")
            gmail_status = ps.get("gmail", {}).get("authenticated", False)
        except Exception:
            email_configured = False
            email_provider = None
            email_account = None
            gmail_status = False

        return jsonify({
            "status":           "online",
            "timestamp":        datetime.now().isoformat(),
            "resume_uploaded":  resume_uploaded,
            "resume_parsed":    bool(resume_data and resume_data.get("parse_status") == "success"),
            "resume_path":      resume_path if resume_uploaded and ai_keys.current_user() is None else None,
            "recruiters_count": len(db.get_all_recruiters(conn=conn)),
            "env_keys": {
                "GROQ_API_KEY":        bool(groq_key   and groq_key   != "gsk_xxxxxxxxxxxxx"),
                "TAVILY_API_KEY":      bool(tavily_key and tavily_key != "tvly_xxxxxxxxxxxxx"),
                "GEMINI_API_KEY":      bool(gemini_key),
                "OPENROUTER_API_KEY":  bool(openrouter_key),
                "SCRAPINGBEE_API_KEY": bool(scrapingbee_key),
                "APOLLO_API_KEY":      bool(apollo_key),
                "CLEARBIT_API_KEY":    bool(clearbit_key),
                "HUNTER_API_KEY":      bool(hunter_key),
            },
            "email": {
                "configured": email_configured,
                "from_email": email_account,
                "provider": email_provider,
                "gmail_status": "connected" if gmail_status else "not_authenticated",
                "health": (
                    "healthy" if email_configured else
                    "missing_configuration"
                ),
            },
            "recruiter_discovery": {
                "apollo": bool(apollo_key),
                "hunter": bool(hunter_key),
                "clearbit": bool(clearbit_key),
                "active": bool(apollo_key or hunter_key or clearbit_key),
            },
        })
    finally:
        if conn is not None:
            try:
                db._put_conn(conn)
            except Exception:
                pass


@app.route("/api/config")
def api_config():
    """Return pipeline config flags — for dry run banner, etc."""
    return jsonify({
        "dry_run":          os.getenv("DRY_RUN", "true").lower() == "true",
        "auto_apply":       os.getenv("AUTO_APPLY", "false").lower() == "true",
        "min_fit_score":    int(os.getenv("MIN_FIT_SCORE", "50")),
        "max_emails_per_run": int(os.getenv("MAX_EMAILS_PER_RUN", "10")),
        "max_per_day":      int(os.getenv("MAX_APPLICATIONS_PER_DAY", "20")),
        "scheduler_enabled": os.getenv("SCHEDULER_ENABLED", "true").lower() == "true",
        "scheduler_cron":   os.getenv("SCHEDULER_CRON", "0 9,12,15,18 * * *"),
    })


# ── Resume endpoints ─────────────────────────────────────────────────────────

@app.route("/api/upload-resume", methods=["POST"])
def api_upload_resume():
    # Legacy route preserved for backward compat; delegates to Master Resume Service
    # for versioned storage + active handling. Returns same shape plus id/active/status.
    file = request.files.get("file") or request.files.get("resume")
    if file is None:
        logger.warning(
            "[app] upload-resume 400: no file field. "
            f"files={list(request.files.keys())} form={list(request.form.keys())} "
            f"content_type={request.content_type!r}"
        )
        return jsonify({"error": "No file provided"}), 400
    try:
        from core.services.master_resume_service import get_master_resume_service
        svc = get_master_resume_service()
        rec = svc.upload(file, user_id=auth_service.current_user_id())
    except ValueError as ve:
        return jsonify({"error": str(ve)}), 400
    except RuntimeError as re_:
        logger.error("[app] Resume upload setup error: %s", re_)
        return jsonify({"error": "Resume storage not ready. Run migrations."}), 500
    except Exception as e:
        logger.error("[app] Resume upload failed: %s", type(e).__name__)
        return jsonify({"error": "Internal server error"}), 500

    # Update in-memory role inference only on READY; on FAILED keep previous active
    result = {
        "success": True,
        "id": rec.get("id"),
        "filename": rec.get("filename"),
        "size": rec.get("file_size"),
        "uploaded_at": rec.get("uploaded_at"),
        "parsed_at": rec.get("parsed_at"),
        "parse_status": "success" if rec.get("status") == "READY" else "failed",
        "status": rec.get("status"),
        "active": rec.get("active"),
    }
    if rec.get("status") == "READY":
        try:
            _remember_resume_insights(rec.get("skills_json"))
            result["inferred_roles"] = _inferred_roles()
            result["health"] = {
                "resume_parsed": True,
                "profile_generated": len(_inferred_roles()) > 0,
                "embedding_created": True,
                "ready_for_search": len(_inferred_roles()) > 0,
            }
        except Exception:
            result["inferred_roles"] = _inferred_roles()
            result["health"] = {"resume_parsed": True}
    else:
        result["error"] = result["parse_error"] = why_refused(rec)
        result["inferred_roles"] = _inferred_roles()
        result["health"] = {"resume_parsed": False}
        return jsonify(result), 400
    logger.info("[app] Master resume uploaded: id=%s filename=%s", rec.get("id"), rec.get("filename"))
    return jsonify(result)


def _build_search_query(roles: list[str], skills: list[str]) -> str:
    role_part = " OR ".join(f'"{r}"' for r in roles[:4])
    skill_part = " ".join(skills[:5])
    return f"({role_part}) {skill_part} India OR Remote Entry Level Internship"


@app.route("/api/resume-status")
def api_resume_status():
    resume_dir = ROOT / "resume"
    # Check if resume is parsed in DB
    data = _active_resume_record() or get_db().get_resume_data()
    parsed = data and data.get("parse_status") == "success"
    parsed_info = None
    if parsed:
        pj = data.get("parsed_json") or {}
        # Confidence lives inside parsed_json (the parser writes it there); the
        # top-level DB record has no "confidence" key, which is why this used to
        # read 0. Prefer the nested value, fall back to any top-level value.
        raw_conf = pj.get("confidence", data.get("confidence", data.get("parse_confidence", 0))) or 0
        parsed_info = {
            "name": pj.get("name", pj.get("full_name", "")),
            "email": pj.get("email", ""),
            "confidence": int(round(float(raw_conf))),
            "quality_score": pj.get("quality_score", data.get("quality_score", 0)),
            "skills_count": len(pj.get("skills", []) or []),
            "experience_count": len(pj.get("experience", []) or []),
            "education_count": len(pj.get("education", []) or []),
        }
    if ai_keys.current_user() is not None:  # the files below are from before accounts
        if not data:
            return jsonify({"uploaded": False, "parsed": False})
        return jsonify({"uploaded": True, "parsed": parsed_info or False, "filename": data.get("filename"),
                        "size": data.get("file_size"), "modified": data.get("uploaded_at")})
    for name in ["master_resume.pdf", "master_resume.docx", "master_resume.txt"]:
        path = resume_dir / name
        if path.exists():
            return jsonify({
                "uploaded": True, "parsed": parsed_info if parsed else False,
                "path": str(path), "filename": name,
                "size": path.stat().st_size,
                "modified": datetime.fromtimestamp(path.stat().st_mtime).isoformat(),
            })
    return jsonify({"uploaded": False, "parsed": False})


@app.route("/api/resume/parsed")
def api_resume_parsed():
    """Return full parsed resume data with consistent structure."""
    data = _active_resume_record() or get_db().get_resume_data()

    # If DB has valid parsed data, return it
    if data and data.get("parse_status") == "success":
        parsed_json = data.get("parsed_json") or {}
        skills_json = data.get("skills_json") or parsed_json.get("skills", [])
        roles_json = data.get("roles_json") or parsed_json.get("roles", [])
        # Phase 41: expose structured-edit version (None when unavailable).
        version = None
        try:
            from core.services.master_resume_service import get_master_resume_service
            _active = get_master_resume_service().get_active(user_id=auth_service.current_user_id())
            if _active:
                version = _active.get("version")
        except Exception:
            version = None
        return jsonify({
            "success": True,
            "filename": data.get("filename"),
            "file_size": data.get("file_size"),
            "uploaded_at": data.get("uploaded_at"),
            "parse_status": "success",
            "parsed_json": parsed_json,
            "skills_json": skills_json,
            "roles_json": roles_json,
            "version": version,
        })

    if ai_keys.current_user() is not None:  # the files below are from before accounts
        return jsonify({"success": False, "error": "No resume uploaded"}), 404

    # DB data is stale/failed or missing — re-parse from disk
    resume_dir = ROOT / "resume"
    for name in ["master_resume.pdf", "master_resume.docx", "master_resume.txt"]:
        path = resume_dir / name
        if path.exists():
            try:
                from agents.resume_parser_agent import ResumeParserAgent
                parsed = ResumeParserAgent().parse_file(str(path))
                resume_dict = parsed.model_dump() if parsed else {}
                # Persist successful parse to DB
                try:
                    get_db().save_resume_data({
                        "filename": name,
                        "file_size": path.stat().st_size,
                        "uploaded_at": datetime.fromtimestamp(path.stat().st_mtime).isoformat(),
                        "parsed_at": datetime.now().isoformat(),
                        "parse_status": "success",
                        "parsed_json": resume_dict,
                        "skills_json": parsed.skills if parsed else [],
                        "roles_json": parsed.roles if parsed else [],
                        "health": {"resume_parsed": True, "profile_generated": True, "embedding_created": True, "ready_for_search": True},
                    })
                except Exception as e:
                    logger.warning(f"[app] Failed to persist re-parsed resume: {e}")
                return jsonify({
                    "success": True,
                    "filename": name,
                    "file_size": path.stat().st_size,
                    "uploaded_at": datetime.fromtimestamp(path.stat().st_mtime).isoformat(),
                    "parse_status": "success",
                    "parsed_json": resume_dict,
                    "skills_json": parsed.skills if parsed else [],
                    "roles_json": parsed.roles if parsed else [],
                })
            except Exception as e:
                logger.error("Resume re-parse failed: %s", e, exc_info=True)
                return jsonify({"error": "Internal server error"}), 500

    return jsonify({"success": False, "error": "No resume uploaded"}), 404


def _active_resume_record():
    """The signed-in user's active master resume as a resume_data-shaped dict, or None."""
    try:
        from core.services.master_resume_service import get_master_resume_service
        rec = get_master_resume_service().get_active(user_id=auth_service.current_user_id())
    except Exception:
        return None
    if not rec or not rec.get("parsed_json"):
        return None
    return {"parse_status": "success", "parsed_json": rec.get("parsed_json"), "skills_json": rec.get("skills_json"),
            "roles_json": rec.get("roles_json"), "filename": rec.get("filename"), "file_size": rec.get("file_size"),
            "uploaded_at": rec.get("uploaded_at"), "version": rec.get("version")}


def _get_parsed_resume():
    """Helper: return (parsed_dict, skills_list, roles_list) or (None, [], [])."""
    data = _active_resume_record() or get_db().get_resume_data()
    if data and data.get("parse_status") == "success":
        parsed_json = data.get("parsed_json") or {}
        skills = data.get("skills_json") or parsed_json.get("skills", [])
        roles = data.get("roles_json") or parsed_json.get("roles", [])
        return parsed_json, skills, roles
    return None, [], []


@app.route("/api/resume/skills")
def api_resume_skills():
    parsed, skills, _ = _get_parsed_resume()
    if parsed is None:
        return jsonify({"success": False, "skills": []})
    # Support both list and categorized dict
    if isinstance(skills, list):
        return jsonify({"success": True, "skills": skills})
    if isinstance(skills, dict):
        all_skills = []
        for cat_skills in skills.values():
            all_skills.extend(cat_skills if isinstance(cat_skills, list) else [])
        return jsonify({"success": True, "skills": all_skills})
    return jsonify({"success": True, "skills": []})


@app.route("/api/resume/roles")
def api_resume_roles():
    parsed, _, roles = _get_parsed_resume()
    if parsed is None:
        return jsonify({"success": False, "roles": []})
    # Support scored_roles [{role, score}] or plain list
    scored = parsed.get("scored_roles") or roles
    if isinstance(scored, list) and len(scored) > 0 and isinstance(scored[0], dict) and "role" in scored[0]:
        return jsonify({"success": True, "roles": scored})
    if isinstance(roles, list):
        return jsonify({"success": True, "roles": roles})
    return jsonify({"success": True, "roles": []})


@app.route("/api/resume/experience")
def api_resume_experience():
    parsed, _, _ = _get_parsed_resume()
    if parsed is None:
        return jsonify({"success": False, "experience": []})
    exp = parsed.get("experience") or parsed.get("work_experience") or []
    if isinstance(exp, list):
        return jsonify({"success": True, "experience": exp})
    return jsonify({"success": True, "experience": []})


@app.route("/api/resume/education")
def api_resume_education():
    parsed, _, _ = _get_parsed_resume()
    if parsed is None:
        return jsonify({"success": False, "education": []})
    edu = parsed.get("education") or []
    if isinstance(edu, list):
        return jsonify({"success": True, "education": edu})
    return jsonify({"success": True, "education": []})


@app.route("/api/resume/health")
def api_resume_health():
    """Return resume health checks."""
    data = _active_resume_record() or get_db().get_resume_data()
    if data and data.get("health_json"):
        return jsonify({"success": True, "health": data["health_json"]})

    # Compute from current state
    resume_path = os.getenv("MASTER_RESUME_PDF", str(ROOT / "resume/master_resume.pdf"))
    uploaded = os.path.exists(resume_path) if ai_keys.current_user() is None else bool(data)
    return jsonify({
        "success": True,
        "health": {
            "resume_parsed": uploaded and bool(data),
            "profile_generated": bool(_inferred_roles()),
            "embedding_created": uploaded and bool(data),
            "ready_for_search": uploaded and bool(_inferred_roles()),
        }
    })


# ── Master Resume (active/history, versioned) ──────────────────────────────────
def _sanitize_resume_response(rec: dict | None) -> dict | None:
    if not rec:
        return None
    # Never expose absolute filesystem paths or secrets
    return {
        "id": rec.get("id"),
        "filename": rec.get("filename"),
        "active": bool(rec.get("active")),
        "status": rec.get("status") or ("READY" if rec.get("active") else "NONE"),
        "uploaded_at": rec.get("uploaded_at"),
        "parsed_at": rec.get("parsed_at"),
        "file_size": rec.get("file_size"),
        "parse_error": rec.get("parse_error") if rec.get("status") in ("FAILED", "INACTIVE") else None,
    }


@app.route("/api/resume", methods=["GET"])
def api_master_resume_get():
    try:
        from core.services.master_resume_service import get_master_resume_service
        rec = get_master_resume_service().get_active(user_id=auth_service.current_user_id())
        if not rec:
            return jsonify({"success": True, "resume": None, "status": "NONE"})
        return jsonify({"success": True, "resume": _sanitize_resume_response(rec), "status": rec.get("status")})
    except RuntimeError as e:
        logger.error("[app] Master resume setup error: %s", e)
        return jsonify({"error": "Resume storage not ready. Run migrations."}), 500
    except Exception as e:
        logger.error("[app] Master resume get failed: %s", type(e).__name__)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/resume/reparse", methods=["POST"])
def api_master_resume_reparse():
    try:
        from core.services.master_resume_service import get_master_resume_service
        rec = get_master_resume_service().reparse_active(user_id=auth_service.current_user_id())
        if not rec:
            return jsonify({"error": "No resume file to read. Upload your resume first."}), 404
        return jsonify({"success": True, "resume": _sanitize_resume_response(rec), "status": rec.get("status")})
    except Exception as e:
        logger.error("[app] Resume re-parse failed: %s", e)
        return jsonify({"error": "Couldn't read the resume again."}), 500


@app.route("/api/resumes", methods=["GET"])
def api_master_resume_list():
    try:
        from core.services.master_resume_service import get_master_resume_service
        rows = get_master_resume_service().list_all(user_id=auth_service.current_user_id())
        return jsonify({"success": True, "resumes": [_sanitize_resume_response(r) for r in rows]})
    except Exception as e:
        logger.error("[app] Master resume list failed: %s", type(e).__name__)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/resume", methods=["POST"])
def api_master_resume_upload():
    file = request.files.get("file") or request.files.get("resume")
    if file is None:
        return jsonify({"error": "No file provided"}), 400
    try:
        from core.services.master_resume_service import get_master_resume_service
        rec = get_master_resume_service().upload(file, user_id=auth_service.current_user_id())
    except ValueError as ve:
        return jsonify({"error": str(ve)}), 400
    except RuntimeError as e:
        logger.error("[app] Master resume setup error: %s", e)
        return jsonify({"error": "Resume storage not ready. Run migrations."}), 500
    except Exception as e:
        logger.error("[app] Master resume upload failed: %s", type(e).__name__)
        return jsonify({"error": "Internal server error"}), 500
    if rec.get("status") == "READY":
        try:
            _remember_resume_insights(rec.get("skills_json"))
        except Exception:
            pass
        return jsonify({"success": True, "resume": _sanitize_resume_response(rec), "status": rec.get("status")})
    return jsonify({"success": False, "resume": _sanitize_resume_response(rec), "error": why_refused(rec)}), 400


@app.route("/api/resume/replace", methods=["POST"])
def api_master_resume_replace():
    # Replace is same as upload: new file becomes active only after successful parse
    return api_master_resume_upload()


@app.route("/api/resume/parsed", methods=["PUT"])
def api_resume_parsed_update():
    """Save manual structured edits to the ACTIVE resume (Phase 41).

    Body: {"version": <int from last read>, "parsed_json": {...}}. Optimistic
    concurrency: 409 when the stored version moved (client must reload and
    re-apply). Never touches parser, files, history rows, or applications.
    """
    try:
        from core.services.master_resume_service import get_master_resume_service
        data = request.get_json(silent=True) or {}
        version = data.get("version")
        parsed = data.get("parsed_json")
        if not isinstance(version, int) or isinstance(version, bool):
            return jsonify({"success": False, "error": "version (integer from last read) is required"}), 400
        if not isinstance(parsed, dict) or not parsed:
            return jsonify({"success": False, "error": "parsed_json object is required"}), 400
        try:
            updated = get_master_resume_service().update_structured(parsed, version, user_id=auth_service.current_user_id())
        except LookupError:
            return jsonify({"success": False, "error": "No active resume"}), 404
        except ValueError as ve:
            msg = str(ve)
            if msg == "version_conflict":
                return jsonify({"success": False, "error": "Resume changed since you loaded it. Reload and re-apply your edits.", "conflict": True}), 409
            return jsonify({"success": False, "error": msg[:300]}), 400
        return jsonify({"success": True, "version": updated.get("version"),
                        "updated_at": updated.get("updated_at"),
                        "parsed_json": updated.get("parsed_json")})
    except Exception as e:
        logger.error("[app] Resume parsed update failed: %s", type(e).__name__)
        return jsonify({"success": False, "error": "Internal server error"}), 500


@app.route("/api/resume", methods=["DELETE"])
def api_master_resume_delete():
    try:
        from core.services.master_resume_service import get_master_resume_service
        rec = get_master_resume_service().remove_active(user_id=auth_service.current_user_id())
        _resume_insights.pop(auth_service.current_user_id(), None)
        if not rec:
            return jsonify({"success": True, "resume": None, "status": "NONE"})
        return jsonify({"success": True, "resume": _sanitize_resume_response(rec), "status": "NONE"})
    except RuntimeError as e:
        logger.error("[app] Master resume setup error: %s", e)
        return jsonify({"error": "Resume storage not ready. Run migrations."}), 500
    except Exception as e:
        logger.error("[app] Master resume delete failed: %s", type(e).__name__)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/resume/file/<int:resume_id>", methods=["GET"])
def api_master_resume_file(resume_id: int):
    try:
        from core.services.master_resume_service import get_master_resume_service, _resume_dir
        from core.services.master_resume_service import ROOT as _RESUME_ROOT
        rec = get_master_resume_service().get_by_id(resume_id, user_id=auth_service.current_user_id())
        if not rec or not rec.get("stored_path"):
            return jsonify({"error": "Resume not found"}), 404
        p = Path(rec["stored_path"])
        # Allow production resume/ and isolated MASTER_RESUME_DIR (tests); no traversal
        try:
            allowed = {_resume_dir().resolve(), (_RESUME_ROOT / "resume").resolve()}
            cand = (_RESUME_ROOT / p).resolve() if not p.is_absolute() else p.resolve()
            if not any(_is_within(cand, base) for base in allowed):
                return jsonify({"error": "Resume not found"}), 404
        except Exception:
            return jsonify({"error": "Resume not found"}), 404
        if not cand.is_file():
            data = get_master_resume_service().file_of(rec)  # the disk was wiped; the database has it
            if data is None:
                return jsonify({"error": "Resume not found"}), 404
            return Response(data, mimetype=rec.get("mime_type") or "application/octet-stream",
                            headers={"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff"})
        return send_from_directory(str(cand.parent), cand.name, as_attachment=False)
    except Exception as e:
        logger.error("[app] Master resume file failed: %s", type(e).__name__)
        return jsonify({"error": "Internal server error"}), 500


def _is_within(path: Path, base: Path) -> bool:
    try:
        path.relative_to(base)
        return True
    except Exception:
        return False


# ── Profile endpoints ─────────────────────────────────────────────────────────

@app.route("/api/profile", methods=["GET"])
def api_profile_get():
    """Return this person's profile + inferred roles."""
    profile = profile_store.load(auth_service.current_user_id())
    if not profile:
        return jsonify({"error": "profile.json not found"}), 404
    profile["inferred_roles"] = _inferred_roles() or profile.get("job_preferences", {}).get("target_roles", [])
    return jsonify({"success": True, "profile": profile})


@app.route("/api/profile", methods=["PUT"])
def api_profile_update():
    """Update profile preferences."""
    data = request.get_json() or {}
    user_id = auth_service.current_user_id()
    profile = profile_store.load(user_id)
    if not profile:
        return jsonify({"error": "profile.json not found"}), 404

    # Merge updates
    if "target_roles" in data:
        profile.setdefault("job_preferences", {})["target_roles"] = data["target_roles"]
    if "target_locations" in data:
        profile.setdefault("job_preferences", {})["target_locations"] = data["target_locations"]
    if "remote_ok" in data:
        profile.setdefault("job_preferences", {})["remote_ok"] = bool(data["remote_ok"])
    if "fulltime_only" in data:
        profile.setdefault("job_preferences", {})["fulltime_only"] = bool(data["fulltime_only"])
    if data.get("experience_level") in ("entry", "mid", "senior"):
        profile.setdefault("job_preferences", {})["experience_level"] = data["experience_level"]
    if "personal" in data:
        profile["personal"] = {**profile.get("personal", {}), **data["personal"]}

    try:
        profile_store.save(user_id, profile)
    except profile_store.ProfileStorageNotReady as e:
        logger.error("[app] Profile not saved: %s", e)
        return jsonify({"error": "Your preferences could not be saved: the server's database needs an update."}), 503
    _TODAY_CACHE.pop(user_id, None)  # rank again with the new preferences
    from core.services.fit_rules import clear_context
    clear_context()
    my_jobs.check()  # and check the saved jobs against them

    return jsonify({"success": True, "profile": profile})


# ── Search strategy ───────────────────────────────────────────────────────────

@app.route("/api/search-strategy")
def api_search_strategy():
    """Return current search strategy derived from resume."""
    strategy = _resume_insights.get(auth_service.current_user_id(), {}).get("strategy")
    if strategy:
        return jsonify({"success": True, "strategy": strategy})

    # Fallback to the saved profile
    profile = profile_store.load(auth_service.current_user_id())
    if profile:
        prefs = profile.get("job_preferences", {})
        skills = profile.get("skills", {})
        all_skills = (
            skills.get("languages", []) +
            skills.get("frameworks", []) +
            skills.get("tools", [])
        )
        roles = prefs.get("target_roles", ["Software Engineer"])
        return jsonify({
            "success": True,
            "strategy": {
                "roles": roles,
                "locations": prefs.get("target_locations", ["Remote"]),
                "keywords": all_skills[:10],
                "query": _build_search_query(roles, all_skills),
                "source": "profile.json (no resume parsed yet)",
            }
        })

    return jsonify({"success": False, "error": "No strategy available"}), 404


# ── Pipeline concurrency (one run at a time, shared with the scheduler) ───────

def _claim_run(run_id: str, triggered_by: str):
    """Record this run as the active one. Returns the error response to send if it can't start."""
    from core.services import run_claim
    try:
        if run_claim.claim_run(run_id, triggered_by):
            return None
    except Exception as e:
        logger.error("[app] Could not start run %s: %s", run_id, _sanitize_worker_error(e))
        return jsonify({"success": False, "error": "Couldn't start discovery: the database didn't answer. Try again in a minute."}), 503
    text, open_id = "Discovery is already running.", None
    try:
        active = run_claim.active_run()
        if active:
            text = f"Discovery is already running: {active['text']}. You can start another when it finishes."
            if _may_read_run(active["run_id"]):
                open_id = active["run_id"]
    except Exception as e:
        logger.warning("[app] Could not read the active run: %s", type(e).__name__)
    return jsonify({"success": False, "error": text, "run_id": open_id}), 409

# ── Pipeline ──────────────────────────────────────────────────────────────────

@app.route("/api/run-now", methods=["POST"])
def api_run_now():
    run_id = str(uuid.uuid4())[:8]
    if (refused := _claim_run(run_id, "scheduled")) is not None:
        return refused
    _run_pipeline_thread(run_id)
    return jsonify({"success": True, "run_id": run_id})


@app.route("/api/upload-jd", methods=["POST"])
def api_upload_jd():
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400
    file = request.files["file"]
    if not file.filename or not _allowed(file.filename, ALLOWED_JD):
        return jsonify({"error": "Invalid file type"}), 400

    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    filename = secure_filename(file.filename)
    filepath = os.path.join(app.config["UPLOAD_FOLDER"], filename)
    file.save(filepath)

    run_id = str(uuid.uuid4())[:8]
    if (refused := _claim_run(run_id, "upload")) is not None:
        return refused
    _run_pipeline_thread(run_id, job_file=filepath)
    return jsonify({"success": True, "run_id": run_id, "filename": filename})


@app.route("/api/paste-jd", methods=["POST"])
def api_paste_jd():
    data    = request.get_json() or {}
    jd_text = data.get("jd_text", "").strip()
    if len(jd_text) < 30:
        return jsonify({"error": "JD text too short (min 30 chars)"}), 400

    run_id = str(uuid.uuid4())[:8]
    if (refused := _claim_run(run_id, "paste")) is not None:
        return refused
    _run_pipeline_thread(run_id, job_text=jd_text)
    return jsonify({"success": True, "run_id": run_id})


@app.route("/api/jobs/paste-post", methods=["POST"])
def api_paste_post():
    """PRD R10: read a pasted India hiring post or walk-in with rules, list it only if it passes."""
    data = request.get_json() or {}
    text = str(data.get("text") or "").strip()
    link = str(data.get("link") or "").strip() or None
    if len(text) < 30:
        return jsonify({"success": False, "error": "Paste the whole post (at least 30 characters)."}), 400
    if link and not link.lower().startswith(("http://", "https://")):
        link = "https://" + link
    try:
        from core.services.hiring_posts import judge, read_post, to_job
        uid = auth_service.current_user_id()
        if uid is not None and not my_jobs.can_keep_private():
            return jsonify({"success": False, "error": "The server's database needs an update before posts can be added."}), 503
        post = read_post(text)
        listed, reasons = judge(post, link=link)
        out = {"success": True, "listed": listed, "reasons": reasons, "post": post.to_dict(), "job_id": None}
        if listed:
            job = to_job(post, text, link, uid=uid)
            db = get_db()
            db.insert_job(job)
            conn = db._conn()
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT id, real_score FROM jobs WHERE url = %s", (job["url"],))
                    row = cur.fetchone()
            finally:
                db._put_conn(conn)
            if row:
                out["job_id"], out["real_score"] = row[0], row[1]
            _TODAY_CACHE.pop(uid, None)
        return jsonify(out)
    except Exception as e:
        logger.error("Paste post failed: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "Could not read the post."}), 500


@app.route("/api/pipeline/progress")
@limiter.exempt  # every open tab asks every few seconds while a run works
def api_pipeline_progress():
    """The run in progress (or ?run_id=) with its steps after ?after=, wherever the run is working."""
    from core.services import run_progress
    after = request.args.get("after", 0, type=int)
    try:
        out = run_progress.snapshot(request.args.get("run_id"), after, _may_read_run, _final_event_from_run_log)
    except Exception as e:
        logger.error("[app] Could not read run progress: %s", type(e).__name__)
        return jsonify({"error": "Could not read the run's progress"}), 503
    if out["final"]:
        _TODAY_CACHE.pop(auth_service.current_user_id(), None)  # new jobs: rank again on the next look
    return jsonify(out)


@app.route("/api/pipeline/logs/<run_id>")
def api_pipeline_logs(run_id):
    """Return all pipeline events for a run, to whoever started it or the owner."""
    if not _may_read_run(run_id):
        return jsonify({"success": False, "error": "Run not found"}), 404
    events = get_db().get_pipeline_events(run_id)
    # Per-source health (Configured/Attempted/Succeeded/Failed) for Pipeline Status
    sources = []
    try:
        from core.services.job_source_service import get_job_source_service
        sources = get_job_source_service().get_source_runs(run_id)
    except Exception:
        sources = []
    return jsonify({"success": True, "events": events, "total": len(events), "sources": sources})


# ── Job Sources (Multi-Source Discovery) ─────────────────────────────────────
@app.route("/api/job-sources", methods=["GET"])
def api_job_sources_list():
    try:
        from core.services.job_source_service import get_job_source_service
        svc = get_job_source_service()
        objs = svc.list_sources()
        srcs = [s.to_dict() for s in objs]
        return jsonify({"success": True, "sources": srcs, "total": len(srcs),
                        "configured": len(srcs), "enabled": sum(1 for s in objs if s.enabled),
                        "can_edit": auth_service.is_owner(auth_service.current_user_id())})
    except Exception as e:
        logger.error("List job sources failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/job-sources", methods=["POST"])
@auth_service.owner_required
def api_job_sources_create():
    data = request.get_json() or {}
    url = (data.get("url") or "").strip()
    if not url:
        return jsonify({"success": False, "error": "url required"}), 400
    name = (data.get("name") or "").strip() or None
    enabled = bool(data.get("enabled", True))
    source_type = data.get("source_type")
    source_role = data.get("source_role")
    try:
        from core.services.job_source_service import get_job_source_service
        svc = get_job_source_service()
        js = svc.upsert(url=url, name=name, enabled=enabled, source_type=source_type, source_role=source_role)
        return jsonify({"success": True, "source": js.to_dict()})
    except ValueError as ve:
        return jsonify({"success": False, "error": str(ve)}), 400
    except Exception as e:
        logger.error("Create job source failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/job-sources/<source_id>", methods=["PUT"])
@auth_service.owner_required
def api_job_sources_update(source_id):
    data = request.get_json() or {}
    try:
        from core.services.job_source_service import get_job_source_service
        svc = get_job_source_service()
        js = svc.update(source_id, **{k: v for k, v in data.items() if k in ("name","url","enabled","source_type","adapter","source_role","primary_mode","direct_fetch_allowed","search_discovery_allowed","priority")})
        if not js:
            return jsonify({"success": False, "error": "Source not found"}), 404
        return jsonify({"success": True, "source": js.to_dict()})
    except Exception as e:
        logger.error("Update job source failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/job-sources/<source_id>", methods=["DELETE"])
@auth_service.owner_required
def api_job_sources_delete(source_id):
    try:
        from core.services.job_source_service import get_job_source_service
        svc = get_job_source_service()
        ok = svc.delete(source_id)
        if not ok:
            return jsonify({"success": False, "error": "Source not found"}), 404
        return jsonify({"success": True})
    except Exception as e:
        logger.error("Delete job source failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/job-sources/<source_id>/test", methods=["POST"])
@auth_service.owner_required
def api_job_sources_test(source_id):
    """Test a single source without inserting jobs (dry-run). Tests PRIMARY allowed mode first (010)."""
    try:
        from core.services.job_source_service import get_job_source_service
        from core.services.job_source_adapters import dispatch_with_policy
        svc = get_job_source_service()
        src = svc.get(source_id)
        if not src:
            return jsonify({"success": False, "error": "Source not found"}), 404
        profile = {}
        resume_data = None
        try:
            profile = profile_store.load()
            resume_data = _active_resume_record() or get_db().get_resume_data()
        except Exception:
            pass
        t0 = time.time()
        _dp = dispatch_with_policy(src, profile, resume_data)
        # dispatch_with_policy returns 8 values (jobs, cat, err, actual_mode,
        # fallback_used, primary_failure, provider_raw_count, provider_attempts).
        # Older 7/6 shapes tolerated for backward compat; anything else is UNKNOWN.
        provider_attempts: list = []
        if isinstance(_dp, tuple) and len(_dp) == 8:
            jobs, cat, err, actual_mode, fallback_used, primary_failure, provider_raw_count, provider_attempts = _dp
        elif isinstance(_dp, tuple) and len(_dp) == 7:
            jobs, cat, err, actual_mode, fallback_used, primary_failure, provider_raw_count = _dp
        elif isinstance(_dp, tuple) and len(_dp) == 6:
            jobs, cat, err, actual_mode, fallback_used, primary_failure = _dp
            provider_raw_count = len(jobs) if cat in ("SUCCESS", "NO_RESULTS") else 0
        else:
            jobs, cat, err, actual_mode, fallback_used, primary_failure, provider_raw_count = [], "UNKNOWN", "Invalid dispatch", "UNKNOWN", False, None, 0
        # Sanitize provider attempts for telemetry (no secrets, bounded) — mirrors orchestrator
        _prov_hist = []
        try:
            for pa in (provider_attempts or [])[:6]:
                if isinstance(pa, dict):
                    _prov_hist.append({
                        "provider": str(pa.get("provider") or "")[:20],
                        "attempts": int(pa.get("attempts") or 0),
                        "final_category": str(pa.get("final_category") or "")[:20],
                    })
        except Exception:
            _prov_hist = []
        duration = int((time.time() - t0) * 1000)
        status = "success" if cat in ("SUCCESS", "NO_RESULTS", "FILTERED") else "failed"
        # Truthful terminology mapping
        mode_label = {"SEARCH":"Search discovery","HTML":"Direct source","RSS":"RSS feed","JSON":"JSON/API","ATS":"ATS/API","SCRAPLING_HTTP":"Scraping HTTP","GITHUB_LIST":"GitHub job list","FRESHERFLOW":"FresherFlow feed","HIRASTRA":"Hirastra lists","JOBSPY":"JobSpy board"}.get(actual_mode, actual_mode)
        # Site-mismatch for this dry-run (observability only, do not drop)
        site_mismatch_count = 0
        site_mismatch_examples: list[dict] = []
        try:
            from urllib.parse import urlparse as _up
            def _belongs(jh: str, sh: str) -> bool:
                j = (jh or "").lower().strip()
                s = (sh or "").lower().strip()
                if not j or not s:
                    return True
                if j.startswith("www."):
                    j = j[4:]
                if s.startswith("www."):
                    s = s[4:]
                return j == s or j.endswith("." + s)
            sh = (src.host or "").lower()
            for _j in jobs:
                _u = str(_j.get("url") or "")
                try:
                    _jh = (_up(_u).netloc or "").lower().split(":")[0]
                    if _jh.startswith("www."):
                        _jh = _jh[4:]
                except Exception:
                    _jh = ""
                if _u and _u.lower().startswith("http") and _jh and not _belongs(_jh, sh):
                    site_mismatch_count += 1
                    if len(site_mismatch_examples) < 3:
                        site_mismatch_examples.append({"title": str(_j.get("title") or "")[:80], "url": _u[:200], "host": _jh})
        except Exception:
            site_mismatch_count = 0
            site_mismatch_examples = []
        # Gate counts for dry-run (no DB insert, just gate observability)
        non_job_filtered = 0
        jobs_normalized = len(jobs)
        try:
            from core.services.job_listing_gate import filter_listings as _fl
            _passing, _non = _fl(jobs)
            non_job_filtered = len(_non)
            jobs_normalized = len(_passing)
        except Exception:
            pass
        result = {
            "source_id": src.id,
            "source_role": getattr(src, "source_role", "UNKNOWN"),
            "primary_mode": getattr(src, "primary_mode", actual_mode),
            "mode": actual_mode,
            "mode_label": mode_label,
            "adapter": src.adapter if not fallback_used else __import__("core.services.job_source_adapters", fromlist=["_mode_to_adapter"])._mode_to_adapter(actual_mode),
            "status": status,
            "jobs_found": len(jobs),
            "provider_raw_count": int(provider_raw_count or 0),
            "llm_extracted_count": len(jobs),
            "jobs_normalized": jobs_normalized,
            "non_job_filtered": non_job_filtered,
            "site_mismatch_count": site_mismatch_count,
            "site_mismatch_examples": site_mismatch_examples,
            "jobs_new": 0,
            "jobs_duplicate": 0,
            "failure_category": cat,
            "error": err,
            "duration_ms": duration,
            "sample": jobs[:3],
            "fallback_used": fallback_used,
            "primary_failure": primary_failure,
            "provider_attempts": _prov_hist,
            "direct_fetch_allowed": bool(getattr(src, "direct_fetch_allowed", True)),
            "search_discovery_allowed": bool(getattr(src, "search_discovery_allowed", True)),
        }
        return jsonify({"success": True, "result": result})
    except Exception as e:
        logger.error("Test job source failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/job-sources/health", methods=["GET"])
def api_job_sources_health():
    """Aggregated health for Pipeline Status: Configured/Attempted/Succeeded/Failed + performance (33.4) + parser health (33.8)"""
    try:
        from core.services.job_source_service import get_job_source_service
        svc = get_job_source_service()
        srcs = svc.list_sources()
        enabled = [s for s in srcs if s.enabled]
        recent = svc.recent_source_runs(limit=100)
        # per-source performance aggregates from job_source_runs (33.4) + observability (013)
        perf_map = {}
        try:
            db = get_db()
            conn = db._conn()
            try:
                with conn.cursor() as cur:
                    # Try observability columns if migration 013 applied, else fallback
                    try:
                        cur.execute("""
                            SELECT source_id,
                                   COUNT(*) as attempts,
                                   SUM(CASE WHEN status='success' AND failure_category='SUCCESS' THEN 1 ELSE 0 END) as successes,
                                   SUM(CASE WHEN status='failed' OR failure_category NOT IN ('SUCCESS','NO_RESULTS','FILTERED') THEN 1 ELSE 0 END) as failures,
                                   COALESCE(SUM(jobs_found),0) as jobs_found,
                                   COALESCE(SUM(jobs_normalized),0) as jobs_normalized,
                                   COALESCE(SUM(jobs_new),0) as jobs_new,
                                   COALESCE(SUM(jobs_duplicate),0) as duplicates,
                                   COALESCE(AVG(duration_ms),0) as avg_duration,
                                   COALESCE(SUM(provider_raw_count),0) as provider_raw,
                                   COALESCE(SUM(site_mismatch_count),0) as site_mismatch
                            FROM job_source_runs GROUP BY source_id
                        """)
                    except Exception:
                        # Fallback without new columns (pre-migration)
                        conn.rollback()
                        cur.execute("""
                            SELECT source_id,
                                   COUNT(*) as attempts,
                                   SUM(CASE WHEN status='success' AND failure_category='SUCCESS' THEN 1 ELSE 0 END) as successes,
                                   SUM(CASE WHEN status='failed' OR failure_category NOT IN ('SUCCESS','NO_RESULTS') THEN 1 ELSE 0 END) as failures,
                                   COALESCE(SUM(jobs_found),0) as jobs_found,
                                   COALESCE(SUM(jobs_normalized),0) as jobs_normalized,
                                   COALESCE(SUM(jobs_new),0) as jobs_new,
                                   COALESCE(SUM(jobs_duplicate),0) as duplicates,
                                   COALESCE(AVG(duration_ms),0) as avg_duration
                            FROM job_source_runs GROUP BY source_id
                        """)
                    for row in cur.fetchall():
                        # row is tuple; handle both 9 and 11 columns
                        if len(row) == 11:
                            perf_map[row[0]] = {
                                "attempts": int(row[1] or 0),
                                "successes": int(row[2] or 0),
                                "failures": int(row[3] or 0),
                                "jobs_found": int(row[4] or 0),
                                "jobs_normalized": int(row[5] or 0),
                                "jobs_new": int(row[6] or 0),
                                "duplicates": int(row[7] or 0),
                                "avg_duration_ms": int(row[8] or 0),
                                "provider_raw_count": int(row[9] or 0),
                                "site_mismatch_count": int(row[10] or 0),
                            }
                        else:
                            perf_map[row[0]] = {
                                "attempts": int(row[1] or 0),
                                "successes": int(row[2] or 0),
                                "failures": int(row[3] or 0),
                                "jobs_found": int(row[4] or 0),
                                "jobs_normalized": int(row[5] or 0),
                                "jobs_new": int(row[6] or 0),
                                "duplicates": int(row[7] or 0),
                                "avg_duration_ms": int(row[8] or 0),
                                "provider_raw_count": 0,
                                "site_mismatch_count": 0,
                            }
                # success rate
                for v in perf_map.values():
                    v["success_rate"] = round((v["successes"]/v["attempts"]*100) if v["attempts"] else 0, 1)
            finally:
                db._put_conn(conn)
        except Exception:
            perf_map = {}
        # Provider histogram from recent run_log summaries (observability, no extra subsystem)
        provider_histogram: dict = {}
        try:
            db = get_db()
            conn = db._conn()
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT summary_json FROM run_log ORDER BY started_at DESC LIMIT 5")
                    for row in cur.fetchall():
                        sj = row[0]
                        if not sj:
                            continue
                        if isinstance(sj, str):
                            import json as _j
                            try:
                                sj = _j.loads(sj)
                            except Exception:
                                continue
                        hist = sj.get("provider_histogram") or {}
                        for prov, stats in hist.items():
                            if prov not in provider_histogram:
                                provider_histogram[prov] = {"provider": prov, "attempts": 0, "successes": 0, "rate_limited": 0, "auth": 0, "payment_required": 0, "provider_error": 0, "timeouts": 0, "unknown": 0}
                            for k in ("attempts","successes","rate_limited","auth","payment_required","provider_error","timeouts","unknown"):
                                provider_histogram[prov][k] += int(stats.get(k,0) or 0)
            finally:
                db._put_conn(conn)
        except Exception:
            provider_histogram = {}
        # Parser health: POSSIBLE_SCHEMA_CHANGE if current 0 jobs but previous avg >5 (33.8)
        health = []
        for s in srcs:
            d = s.to_dict()
            perf = perf_map.get(s.id, {"attempts":0,"successes":0,"failures":0,"jobs_found":0,"jobs_normalized":0,"jobs_new":0,"duplicates":0,"avg_duration_ms":0,"success_rate":0})
            # Determine parser anomaly: last run 0 jobs but historical avg >5 and previous successes >2
            anomaly = None
            if s.last_job_count == 0 and perf["successes"] >= 3 and perf["jobs_found"] > 0:
                # check recent runs for this source: last 3 successes avg
                try:
                    db = get_db()
                    conn = db._conn()
                    with conn.cursor() as cur:
                        cur.execute("SELECT jobs_found FROM job_source_runs WHERE source_id=%s AND status='success' ORDER BY started_at DESC LIMIT 5", (s.id,))
                        hist = [r[0] for r in cur.fetchall() if r[0] is not None]
                    db._put_conn(conn)
                    if len(hist) >= 3 and sum(hist[:3])/3 >= 5:
                        anomaly = "POSSIBLE_SCHEMA_CHANGE"
                except Exception:
                    pass
            health.append({
                "id": s.id, "name": s.name, "host": s.host, "url": s.url,
                "enabled": s.enabled, "adapter": s.adapter, "source_type": s.source_type,
                "source_role": getattr(s, "source_role", "UNKNOWN"),
                "primary_mode": getattr(s, "primary_mode", "AUTO"),
                "direct_fetch_allowed": bool(getattr(s, "direct_fetch_allowed", True)),
                "search_discovery_allowed": bool(getattr(s, "search_discovery_allowed", True)),
                "observed_mode": getattr(s, "observed_mode", None),
                "observed_success_count": int(getattr(s, "observed_success_count", 0) or 0),
                "is_builtin": d.get("is_builtin", s.id.startswith("builtin-")),
                "priority": getattr(s, "priority", 100) if hasattr(s, "priority") else 100,
                "last_run_at": s.last_run_at, "last_success_at": s.last_success_at,
                "last_failure_at": s.last_failure_at, "last_job_count": s.last_job_count,
                "failure_category": s.failure_category, "last_failure_category": d.get("last_failure_category"),
                "last_error": s.last_error,
                "performance": perf,
                "parser_health": anomaly,
            })
        return jsonify({
            "success": True,
            "configured": len(srcs),
            "enabled": len(enabled),
            "provider_histogram": provider_histogram,
            "sources": health,
            "recent_runs": recent[:20],
        })
    except Exception as e:
        logger.error("Job sources health failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500

# 33.2 / 33.3 Attribution API
@app.route("/api/jobs/<int:job_id>/sources", methods=["GET"])
def api_job_sources_for_job(job_id):
    """Return cross-source attribution for canonical job (33.2)"""
    try:
        from core.services.job_attribution_service import get_attribution_service
        svc = get_attribution_service()
        rows = svc.get_for_canonical_or_duplicate(job_id)
        # Truthful terminology: mode is SEARCH/HTML/RSS/JSON/ATS, adapter truthful
        sources = []
        for r in rows:
            sources.append({
                "source_id": r.get("source_id"),
                "name": r.get("source_name"),
                "label": describe(r)["name"],
                "through_search": describe(r)["through_search"],
                "host": r.get("host"),
                "mode": r.get("mode"),
                "adapter": r.get("adapter"),
                "url": r.get("source_url"),
                "first_seen": r.get("first_seen_at"),
                "last_seen": r.get("last_seen_at"),
            })
        # Also include primary source from jobs table for completeness
        job = get_db().get_job_by_id(job_id)
        primary = None
        best_url = None
        if job:
            # Prefer official employer URL over aggregator if attribution exists
            # Minimal heuristic: if host is not known job board, prefer it
            from core.services.job_attribution_service import get_attribution_service as _gas
            # Determine best application source (33.10) - prefer non-board host
            board_hosts = {"linkedin.com","indeed.com","glassdoor.com","dice.com","wellfound.com","builtin.com","naukri.com","remotive.com","remoteok.com","weworkremotely.com","ycombinator.com","arc.dev"}
            canonical_attribs = rows
            if canonical_attribs:
                # Prefer smallest is_duplicate? Actually prefer source where host not in board list
                non_board = [a for a in canonical_attribs if a.get("host") not in board_hosts]
                best = (non_board[0] if non_board else canonical_attribs[0]) if canonical_attribs else None
                if best:
                    best_url = best.get("source_url")
            primary = {"source": job.get("source"), "url": job.get("url"), "best_application_url": best_url}
        return jsonify({"success": True, "job_id": job_id, "sources": sources, "primary": primary, "count": len(sources)})
    except Exception as e:
        logger.error("Job sources for job failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/sources/latest-run", methods=["GET"])
def api_sources_latest_run():
    """What the latest discovery run read, skipped and failed to read, in plain words."""
    try:
        from core.services.source_status import latest_run_status
        return jsonify({"success": True, **latest_run_status()})
    except Exception as e:
        logger.error("Latest run status failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


# 33.5 / 33.6 Diversity + New Jobs
@app.route("/api/sources/diversity", methods=["GET"])
def api_sources_diversity():
    """Distribution of canonical jobs across sources (33.5), new since last run (33.6)"""
    try:
        db = get_db()
        # Diversity: count canonical jobs per primary source (is_duplicate_of IS NULL)
        conn = db._conn()
        try:
            from psycopg2.extras import RealDictCursor
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT source, COUNT(*) as cnt FROM jobs WHERE is_duplicate_of IS NULL GROUP BY source ORDER BY cnt DESC")
                rows = cur.fetchall()
                total = sum(r["cnt"] for r in rows) or 1
                diversity = [{"source": r["source"] or "unknown", "count": int(r["cnt"]), "pct": round(int(r["cnt"])/total*100,1)} for r in rows]
                # Concentration warning
                top_pct = diversity[0]["pct"] if diversity else 0
                warning = f"{top_pct}% of discovered opportunities came from one source." if top_pct >= 60 and total >= 10 else None
                # New since last run: use jobs_new from latest run_log (TEXT timestamps, not scraped_at)
                cur.execute("SELECT jobs_found, jobs_filtered, summary_json FROM run_log ORDER BY started_at DESC LIMIT 1")
                last_run = cur.fetchone()
                new_jobs = 0
                if last_run and last_run.get("summary_json"):
                    try:
                        summary = last_run["summary_json"]
                        if isinstance(summary, str):
                            import json as _j
                            summary = _j.loads(summary)
                        new_jobs = int(summary.get("jobs_new") or summary.get("jobs_filtered") or 0)
                    except Exception:
                        new_jobs = int(last_run.get("jobs_filtered") or 0)
            return jsonify({"success": True, "total_canonical": total, "diversity": diversity, "concentration_warning": warning, "new_jobs_last_run": new_jobs})
        finally:
            db._put_conn(conn)
    except Exception as e:
        logger.error("Diversity failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500



# ── Jobs ──────────────────────────────────────────────────────────────────────
@app.route("/api/jobs")
def api_jobs():
    try:
        # Phase 40: hidden jobs never consume result slots (SQL predicate).
        # Detail/history endpoints fetch by id and are unaffected.
        # Phase 42: q/experience filter in SQL BEFORE any cap.
        # Phase 43: server-side pagination over the filtered canonical
        # universe. Defaults preserve every existing caller (page 1, up to
        # 100 rows); invalid page/page_size are 400 (repo convention).
        q = (request.args.get("q") or "").strip() or None
        experience = request.args.get("experience") or None
        try:
            page = int(request.args.get("page", 1))
            page_size = int(request.args.get("page_size", 100))
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "page and page_size must be integers"}), 400
        if page < 1:
            return jsonify({"success": False, "error": "page must be >= 1"}), 400
        if page_size < 1 or page_size > 100:
            return jsonify({"success": False, "error": "page_size must be 1..100"}), 400
        # Discover filters; unknown values are ignored by job_filters (whitelisted).
        filters = {
            "job_type": request.args.get("job_type") or None,
            "posted_within": request.args.get("posted_within") or None,
            "location": request.args.get("location") or None,
            "category": request.args.get("category") or None,
            "big_tech": request.args.get("big_tech") in ("1", "true"),
        }
        sort = request.args.get("sort") or None
        show_hidden = request.args.get("show_hidden") in ("1", "true")
        pg = get_db().get_jobs_page(q=q, experience=experience, page=page, page_size=page_size,
                                    filters=filters, sort=sort, show_hidden=show_hidden,
                                    almost=request.args.get("view") == "almost",
                                    hidden_only=request.args.get("view") == "hidden")
        jobs = pg["jobs"]
        for j in jobs:  # real-job score reasons are stored as JSON text (migration 028)
            try:
                j["real_reasons"] = json.loads(j["real_reasons"]) if j.get("real_reasons") else []
            except (TypeError, ValueError):
                j["real_reasons"] = []
            try:
                j["fit_flags"] = json.loads(j["fit_flags"]) if j.get("fit_flags") else []
            except (TypeError, ValueError):
                j["fit_flags"] = []
        # Enrich with freshness/quality additive fields (backward compatible)
        try:
            from core.services.job_canonical_service import freshness_state, determine_source_reliability
            for j in jobs:
                j["company"] = _sanitize_company(j.get("company"))
                # Additive fields — do not break existing consumers
                j.setdefault("canonical_id", j.get("canonical_id"))
                j.setdefault("last_seen_at", j.get("last_seen_at") or j.get("scraped_at"))
                # Freshness derived from scraped_at/last_seen_at
                try:
                    j["freshness_state"] = freshness_state(j.get("scraped_at"), j.get("last_seen_at"))
                except Exception:
                    j["freshness_state"] = "UNKNOWN"
                j["source_reliability"] = j.get("source_reliability") or determine_source_reliability(j.get("source"), j.get("url"))
                j["is_duplicate"] = bool(j.get("is_duplicate_of"))
                j["canonical_job_id"] = j.get("is_duplicate_of")
        except Exception:
            for j in jobs:
                j["company"] = _sanitize_company(j.get("company"))
        add_found_on(jobs)
        # Phase 26: attach application_status in one batched query (no N+1)
        try:
            _enrich_jobs_with_application_status(jobs)
        except Exception:
            pass
        # Phase 26: total is canonical library size for KPI clarity, not just visible slice
        total_library = len(jobs)
        trust_hidden = hidden_by_you = 0
        try:
            conn2 = get_db()._conn()
            try:
                with conn2.cursor() as cur:
                    cur.execute("SELECT COUNT(*) FROM jobs WHERE is_duplicate_of IS NULL")
                    total_library = cur.fetchone()[0] or len(jobs)
                    _trust = get_db().trust_where(False)
                    if _trust:  # jobs kept out by the real-job check, for the "Show hidden jobs" switch
                        cur.execute(f"SELECT COUNT(*) FROM {my_jobs.source()} WHERE is_duplicate_of IS NULL AND hidden_at IS NULL AND NOT ({_trust})")
                        trust_hidden = cur.fetchone()[0] or 0
                    cur.execute(f"SELECT COUNT(*) FROM {my_jobs.source()} WHERE is_duplicate_of IS NULL AND hidden_at IS NOT NULL")
                    hidden_by_you = cur.fetchone()[0] or 0
            finally:
                get_db()._put_conn(conn2)
        except Exception:
            pass
        # Phase 43: filtered_total is the exact canonical visible universe
        # (from the same predicates as the page query); total_pages/has_*
        # describe navigation over it. total/total_library keep legacy meaning
        # (page length / all-canonical library count).
        filtered_total = pg["filtered_total"]
        page_size_eff = pg["page_size"]
        total_pages = (filtered_total + page_size_eff - 1) // page_size_eff if filtered_total else 0
        return jsonify({"success": True, "jobs": jobs, "total": len(jobs), "total_library": total_library, "visible": len(jobs), "filtered_total": filtered_total,
                        "page": pg["page"], "page_size": page_size_eff, "total_pages": total_pages,
                        "trust_hidden": trust_hidden, "hidden_by_you": hidden_by_you, "show_hidden": show_hidden,
                        "has_next": pg["page"] * page_size_eff < filtered_total,
                        "has_previous": pg["page"] > 1})
    except Exception as e:
        logger.error("List jobs failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


def _hide_unhide_job(job_id: int, hide: bool):
    """Shared hide/unhide core (Phase 40): canonical-family visibility flip.

    Idempotent; never deletes; touches only jobs.hidden_at. Returns
    (payload_dict, http_status).
    """
    try:
        res = get_db().set_job_hidden(job_id, hidden=hide)
    except Exception as e:
        logger.error("Job hide failed for %s: %s", job_id, e, exc_info=True)
        return {"success": False, "error": "Internal server error"}, 500
    if not res.get("found"):
        return {"success": False, "error": "Job not found"}, 404
    return {"success": True, "job_id": job_id,
            "canonical_job_id": res.get("canonical_job_id"),
            "hidden": res.get("hidden", hide), "affected": res.get("affected", 0)}, 200


@app.route("/api/jobs/<int:job_id>/hide", methods=["POST"])
def api_job_hide(job_id):
    """Dismiss a job from active discovery (soft hide, reversible).

    Hides the whole canonical family; applications/history/attribution and
    all other job fields are untouched.
    """
    payload, status = _hide_unhide_job(job_id, True)
    return jsonify(payload), status


@app.route("/api/jobs/<int:job_id>/unhide", methods=["POST"])
def api_job_unhide(job_id):
    """Restore a hidden job (and its canonical family) to active discovery."""
    payload, status = _hide_unhide_job(job_id, False)
    return jsonify(payload), status


@app.route("/api/jobs/<int:job_id>")
def api_job_detail(job_id):
    """Return full job details — triggers match analysis if not cached."""
    job = get_db().get_job_by_id(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    job["company"] = _sanitize_company(job.get("company"))

    # Parse match details if stored
    match_details = None
    if job.get("match_details_json"):
        try:
            match_details = json.loads(job["match_details_json"])
        except (json.JSONDecodeError, TypeError):
            pass

    # Phase 45: drop baselines computed against an older resume version
    # (stale evidence); recompute path below re-marks them. On recompute
    # failure the stale baseline is restored (never leave the job unscored).
    _rv = _active_resume_version()
    _stale_details = None
    if not _baseline_is_fresh(match_details, _rv):
        _stale_details = match_details if isinstance(match_details, dict) else None
        match_details = None

    # If no match details yet, compute on the fly
    if not match_details or "final_score" not in match_details:
        try:
            service = _build_match_service()
            required_skills_raw = job.get("required_skills", [])
            if isinstance(required_skills_raw, str):
                try:
                    required_skills = json.loads(required_skills_raw)
                except (json.JSONDecodeError, TypeError):
                    required_skills = [s.strip() for s in required_skills_raw.split(",") if s.strip()]
            elif isinstance(required_skills_raw, list):
                required_skills = required_skills_raw
            else:
                required_skills = []

            analysis = service.analyze(
                job_id=job_id,
                job_title=job.get("title", ""),
                job_location=job.get("location", ""),
                jd_text=job.get("jd_text", ""),
                required_skills=required_skills,
            )

            match_json = service.to_json(analysis)
            try:
                match_details = _stamp_baseline(json.loads(match_json), _rv)
                match_json = json.dumps(match_details)
            except Exception:
                match_details = json.loads(match_json)
            if _can_save_matches():
                get_db().update_job_match(job_id, match_json, fit_score=_writeback_fit_score(job, _stale_details, int(analysis.final_score)))
        except Exception as e:
            logger.warning("Background match failed for job %s: %s", job_id, e)
            if _stale_details is not None:
                match_details = _stale_details

    add_found_on([job])
    # Phase 26: attach application_status (single job, same batched logic)
    try:
        _enrich_jobs_with_application_status([job])
    except Exception:
        job.setdefault("application_status", None)
    return jsonify({
        "success": True,
        "job": job,
        "match": match_details,
        "application_status": job.get("application_status"),
    })


# Serve job-specific assets (resume / cover letter) safely from server-side paths
@app.route("/api/jobs/<int:job_id>/asset/<kind>")
def api_job_asset(job_id: int, kind: str):
    """Return an asset for a job: kind in ('resume', 'cover').
    Looks up the job record for stored filesystem path and streams the file.
    """
    job = get_db().get_job_by_id(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404

    # Common job fields that may contain asset paths
    candidates = [
        job.get("tailored_resume_path"),
        job.get("cover_letter_path"),
        job.get("cover_letter_asset"),
        job.get("resume_path"),
    ]

    chosen = None
    if kind == "resume":
        # prefer tailored resume, fall back to any resume_path
        chosen = job.get("tailored_resume_path") or job.get("resume_path")
    elif kind == "cover":
        chosen = job.get("cover_letter_path") or job.get("cover_letter_asset")
    else:
        return jsonify({"error": "Unsupported asset kind"}), 400

    if not chosen:
        return jsonify({"error": "No asset available for this job/kind"}), 404

    # Normalize and resolve to canonical path, then verify inside approved ROOT/resume or ROOT/uploads
    try:
        raw = Path(chosen)
        if not raw.is_absolute():
            # Resolve relative to project ROOT
            candidate = (ROOT / raw).resolve()
        else:
            candidate = raw.resolve()
        # Also handle legacy "./" prefix via ROOT join
        if chosen.startswith("./") or chosen.startswith("../"):
            candidate = (ROOT / Path(chosen)).resolve()
        # Approved roots
        approved_resume = (ROOT / "resume").resolve()
        approved_uploads = (ROOT / "uploads").resolve()
        # Must be inside approved_resume or approved_uploads
        try:
            is_inside = candidate.is_relative_to(approved_resume) or candidate.is_relative_to(approved_uploads)
        except AttributeError:
            # Python <3.9 fallback
            is_inside = str(candidate).startswith(str(approved_resume)) or str(candidate).startswith(str(approved_uploads))
        if not is_inside:
            return jsonify({"error": "Asset file not found"}), 404
        chosen_path = str(candidate)
    except Exception:
        return jsonify({"error": "Asset file not found"}), 404

    if not os.path.exists(chosen_path):
        return jsonify({"error": "Asset file not found"}), 404

    directory, filename = os.path.split(chosen_path)
    if not os.path.isdir(directory):
        return jsonify({"error": "Asset directory not found"}), 404

    # Serve the file; let browser decide inline vs download based on content-type
    try:
        return send_from_directory(directory, filename, as_attachment=False)
    except Exception as e:
        logger.error(f"[app] Failed to send asset {chosen_path}: {e}")
        return jsonify({"error": "Failed to serve asset"}), 500


@app.route("/api/jobs/<int:job_id>/match")
def api_job_match(job_id):
    """Return unified MatchAnalysis + additive MatchEngine2 MatchResult."""
    job = get_db().get_job_by_id(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404

    # Try stored match details (from pipeline) for baseline
    baseline = None
    if job.get("match_details_json"):
        try:
            details = json.loads(job["match_details_json"])
            if "final_score" in details or "skill_match" in details:
                baseline = details
        except (json.JSONDecodeError, TypeError):
            pass

    # Phase 45: drop final_score baselines computed against an older resume
    # version (skill_match-only legacy rows keep their existing acceptance).
    # On recompute failure the stale baseline is restored.
    _rv = _active_resume_version()
    _stale_baseline = None
    if isinstance(baseline, dict) and "final_score" in baseline and not _baseline_is_fresh(baseline, _rv):
        _stale_baseline = baseline
        baseline = None

    # Compute baseline on the fly if needed
    if baseline is None:
        try:
            service = _build_match_service()
            required_skills_raw = job.get("required_skills", [])
            if isinstance(required_skills_raw, str):
                try:
                    required_skills = json.loads(required_skills_raw)
                except (json.JSONDecodeError, TypeError):
                    required_skills = [s.strip() for s in required_skills_raw.split(",") if s.strip()]
            elif isinstance(required_skills_raw, list):
                required_skills = required_skills_raw
            else:
                required_skills = []

            analysis = service.analyze(
                job_id=job_id,
                job_title=job.get("title", ""),
                job_location=job.get("location", ""),
                jd_text=job.get("jd_text", ""),
                required_skills=required_skills,
            )
            match_json = service.to_json(analysis)
            try:
                baseline = _stamp_baseline(json.loads(match_json), _rv)
                match_json = json.dumps(baseline)
            except Exception:
                baseline = json.loads(match_json)
            try:
                if _can_save_matches():
                    get_db().update_job_match(job_id, match_json, fit_score=_writeback_fit_score(job, _stale_baseline, int(analysis.final_score)))
            except Exception:
                pass
        except Exception as e:
            logger.warning("Baseline match failed for job %s: %s", job_id, e)
            baseline = _stale_baseline if _stale_baseline is not None else {
                "final_score": job.get("fit_score", 0) or 0,
                "recommendation": "Apply" if (job.get("fit_score", 0) or 0) >= 70 else ("Consider" if (job.get("fit_score", 0) or 0) >= 50 else "Skip"),
                "explanation": "Match analysis temporarily unavailable",
            }

    # Additive MatchEngine2 result (deterministic, no scoring mutation)
    match_result = None
    try:
        from core.services.match_engine_adapters import CandidateAdapter, JobAdapter
        from core.services.match_engine2 import MatchEngine2
        from core.services.job_intelligence_service import get_job_intelligence_service

        cand_input = CandidateAdapter().adapt_safe()
        # Build job intelligence with provenance
        try:
            j_service = get_job_intelligence_service()
            job_profile = j_service.build_job_intelligence(job)
        except Exception:
            job_profile = None
        if job_profile is not None:
            job_input = JobAdapter().adapt(job_profile)
        else:
            # Fallback to legacy raw
            job_input = JobAdapter().adapt_from_legacy(
                job_id=job_id,
                job_title=job.get("title", ""),
                job_location=job.get("location", ""),
                jd_text=job.get("jd_text", ""),
                required_skills=baseline.get("all_required_skills") if isinstance(baseline, dict) else [],
            )
        engine = MatchEngine2()
        # Need baseline MatchAnalysis object for MatchResult baseline_analysis
        try:
            from core.models import MatchAnalysis as _MA
            baseline_obj = _MA.model_validate(_model_baseline(baseline)) if isinstance(baseline, dict) and "final_score" in baseline else None
        except Exception:
            baseline_obj = None
        mr = engine.analyze(cand_input, job_input, baseline_analysis=baseline_obj)
        # Minimal evidence — do not expose full resume/JD
        match_result = {
            "inventory_status": mr.inventory_status.value if hasattr(mr.inventory_status, "value") else str(mr.inventory_status),
            "analysis_completeness": mr.analysis_completeness,
            "data_completeness": mr.data_completeness,
            "match_confidence": mr.match_confidence,
            "engine_version": mr.engine_version,
            "requirement_evaluations": [e.model_dump() for e in mr.requirement_evaluations],
            "experience_evaluations": [e.model_dump() for e in mr.experience_evaluations],
            "role_evaluations": [e.model_dump() for e in mr.role_evaluations],
            "location_evaluations": [e.model_dump() for e in mr.location_evaluations],
            "seniority_evaluations": [e.model_dump() for e in mr.seniority_evaluations],
        }
        # Analysis completeness deterministic: fraction of DETERMINED dimensions
        try:
            from core.models.match_engine import ExperienceAvailability, RoleAvailability, LocationAvailability, SeniorityAvailability

            dims = [
                cand_input.skill_inventory_status.value == "determined",
                cand_input.experience_availability.value == "determined",
                cand_input.role_availability.value == "determined",
                cand_input.location_availability.value == "determined",
                cand_input.seniority_availability.value == "determined",
            ]
            match_result["analysis_completeness"] = round(sum(1 for d in dims if d) / len(dims), 2)
        except Exception:
            pass
    except Exception as e:
        logger.warning("MatchEngine2 evaluation failed for job %s: %s", job_id, e)

    resp = {"success": True, "match": baseline, "baseline_analysis": baseline}
    if match_result is not None:
        resp["match_result"] = match_result
    return jsonify(resp)


def _in_parallel(*fns):
    """Run independent reads at the same time and return their results in order.

    Each read is one or two Neon round trips; one after another they were most
    of a fresh server's first Today call. Each runs in a copy of the caller's
    context, so the Flask request and the signed-in user's AI keys carry over.
    An exception from a read is raised here, as if it had run inline."""
    import contextvars
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=len(fns)) as ex:
        futures = [ex.submit(contextvars.copy_context().run, fn) for fn in fns]
        return [f.result() for f in futures]


def _ranked_feed(company=None):
    """Rank the full eligible job feed (Phase 44 semantics); returns (items, filtered_total).

    Shared by /api/jobs/prioritized and the Today shortlist so both rank the same way."""
    from core.services.application_priority_service import get_priority_service
    from core.services.match_engine_adapters import CandidateAdapter, JobAdapter
    from core.services.match_engine2 import MatchEngine2
    from core.services.job_intelligence_service import get_job_intelligence_service
    from core.services.candidate_intelligence_service import get_candidate_intelligence_service
    from core.services.master_resume_service import get_master_resume_service
    from core.models import MatchAnalysis as _MA

    def _recruiter_job_ids():
        # Preload recruiters for tie-breaker
        try:
            recruiters = get_db().get_all_recruiters()
            return {r.get("job_id") for r in recruiters if r.get("job_id") and r.get("email")}
        except Exception:
            return set()

    def _active_resume():
        # Read once for both the candidate profile and the staleness guard below.
        try:
            return get_master_resume_service().get_active(), None
        except Exception as e:
            return None, e

    def _jobs_and_recruiters():
        # Phase 44: full eligible universe (canonical + visible + company
        # filter applied BEFORE ranking). Never a recency-capped subset.
        # One after the other on purpose: both use the DB client's pool, which keeps
        # a single idle connection, and a second one would cost a ~2 s handshake.
        return get_db().get_feed_candidates(company=company), _recruiter_job_ids()

    # The resume comes from the services' own pool (db.pg_pool), so it overlaps.
    (jobs, recruiter_job_ids), (active, active_err) = _in_parallel(_jobs_and_recruiters, _active_resume)
    filtered_total = len(jobs)

    if active_err is None:
        cand_input = CandidateAdapter().adapt_safe(
            resume_data=get_candidate_intelligence_service().resume_data_from_active(active))
    else:
        cand_input = CandidateAdapter().adapt_safe()  # its own lookup and legacy fallback
    j_service = get_job_intelligence_service()
    engine = MatchEngine2()
    pri_service = get_priority_service()

    # Phase 45: active resume version once per request for the staleness guard.
    _rv = _resume_version_of(active) if active_err is None else None

    # Fresh baselines are saved in one batch after the loop: saving them one
    # by one cost ~0.75 s per job on Neon (313 s cold after a discovery run).
    pending_writes = []
    svc = None
    items = []
    for job in jobs:
        job_id = job.get("id")
        # Baseline
        baseline = None
        if job.get("match_details_json"):
            try:
                d = json.loads(job["match_details_json"])
                if "final_score" in d:
                    baseline = d
            except Exception:
                pass
        # Phase 45: baselines computed against an older resume version are
        # stale — recompute once (re-marked on persist). On recompute
        # failure the previous baseline is restored (never unscored).
        _stale = None
        if not _baseline_is_fresh(baseline, _rv):
            _stale = baseline if isinstance(baseline, dict) else None
            baseline = None
        if baseline is None:
            try:
                if svc is None:
                    svc = _build_match_service()
                rs = job.get("required_skills", [])
                if isinstance(rs, str):
                    try:
                        rs = json.loads(rs)
                    except Exception:
                        rs = [s.strip() for s in rs.split(",") if s.strip()]
                elif not isinstance(rs, list):
                    rs = []
                analysis = svc.analyze(job_id=job_id, job_title=job.get("title",""), job_location=job.get("location",""), jd_text=job.get("jd_text",""), required_skills=rs)
                baseline = _stamp_baseline(json.loads(svc.to_json(analysis)), _rv)
                # Phase 44 write-through: persist freshly computed baselines so
                # later calls never rescore the same job. The pipeline's AI
                # fit_score is kept (see _writeback_fit_score).
                pending_writes.append((job_id, json.dumps(baseline),
                                       _writeback_fit_score(job, _stale, int(baseline.get("final_score", 0) or 0))))
            except Exception:
                baseline = _stale if _stale is not None else {"final_score": job.get("fit_score",0) or 0}

        # MatchResult
        try:
            job_profile = j_service.build_job_intelligence(job)
            job_input = JobAdapter().adapt(job_profile)
        except Exception:
            job_input = JobAdapter().adapt_from_legacy(job_id=job_id, job_title=job.get("title",""), job_location=job.get("location",""))

        try:
            baseline_obj = _MA.model_validate(_model_baseline(baseline)) if isinstance(baseline, dict) and "final_score" in baseline else None
        except Exception:
            baseline_obj = None
        try:
            mr = engine.analyze(cand_input, job_input, baseline_analysis=baseline_obj)
        except Exception:
            continue

        has_desc = bool(job.get("jd_text") and job.get("jd_text","").strip())
        # Phase 6 contract: freshness age from original discovery (scraped_at), NOT last_seen_at
        disc = job.get("scraped_at") or job.get("discovered_date") or job.get("discovered_at")
        pri = pri_service.evaluate(
            job_id=job_id,
            match_result=mr,
            discovered_date=disc,
            has_description=has_desc,
            source=job.get("source"),
            application_url=job.get("url") or job.get("application_url"),
            recruiter_email_exists=(job_id in recruiter_job_ids),
        )
        items.append((job_id, pri, job, baseline, mr))

    if pending_writes and _can_save_matches():
        try:
            get_db().update_job_matches(pending_writes)
        except Exception as e:
            logger.warning("Feed: could not save %d baselines: %s", len(pending_writes), e)

    # Sort via service rank (tier order + recruiter + timestamp). For tie-break timestamp we may use last_seen_at for "recently observed" ordering, but tier (freshness) already decided via scraped_at.
    # Reuse service rank for ordering
    # Build tuples for rank
    rank_input = []
    for job_id, pri, job, baseline, mr in items:
        disc = job.get("scraped_at") or job.get("discovered_date") or job.get("scraped_at")
        rank_input.append((job_id, mr, disc, bool(job.get("jd_text")), job.get("source"), job.get("url"), job_id in recruiter_job_ids))
    ranked = pri_service.rank(rank_input)
    # Map ranked order to jobs
    order = {job_id: idx for idx, (job_id, _) in enumerate(ranked)}
    items_sorted = sorted(items, key=lambda x: order.get(x[0], 999))

    out = []
    for job_id, pri, job, baseline, mr in items_sorted:
        # Enrich job with Phase 9 additive fields
        try:
            from core.services.job_canonical_service import freshness_state, determine_source_reliability
            job["freshness_state"] = freshness_state(job.get("scraped_at"), job.get("last_seen_at"))
            job["source_reliability"] = job.get("source_reliability") or determine_source_reliability(job.get("source"), job.get("url"))
            job["is_duplicate"] = bool(job.get("is_duplicate_of"))
            job["canonical_job_id"] = job.get("is_duplicate_of")
            job["canonical_id"] = job.get("canonical_id")
            job["last_seen_at"] = job.get("last_seen_at") or job.get("scraped_at")
        except Exception:
            pass
        out.append({
            "job": job,
            "baseline_analysis": baseline,
            "match_result": {
                "requirement_evaluations": [e.model_dump() for e in mr.requirement_evaluations],
                "experience_evaluations": [e.model_dump() for e in mr.experience_evaluations],
                "role_evaluations": [e.model_dump() for e in mr.role_evaluations],
                "location_evaluations": [e.model_dump() for e in mr.location_evaluations],
                "seniority_evaluations": [e.model_dump() for e in mr.seniority_evaluations],
                "analysis_completeness": mr.analysis_completeness,
            },
            "priority": pri.model_dump(),
        })
    return out, filtered_total


@app.route("/api/jobs/prioritized")
def api_jobs_prioritized():
    """Return jobs sorted by Application Priority (HOT→WARM→COLD→REVIEW).

    Phase 44: global ranking over the full eligible universe (canonical +
    visible, optional server-side company filter), then server-side page.
    Baselines prefer persisted match_details_json; freshly computed baselines
    are written back (fill-if-absent) so later pages never rescore the same
    job. Ranking semantics (MatchEngine2 + priority rank) unchanged.
    """
    try:

        company = (request.args.get("company") or "").strip() or None
        try:
            page = int(request.args.get("page", 1))
            page_size = int(request.args.get("page_size", 30))
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "page and page_size must be integers"}), 400
        if page < 1:
            return jsonify({"success": False, "error": "page must be >= 1"}), 400
        if page_size < 1 or page_size > 100:
            return jsonify({"success": False, "error": "page_size must be 1..100"}), 400

        out, filtered_total = _ranked_feed(company)
        # Phase 44: slice the GLOBALLY ranked list (never rank a page slice).
        total_pages = (filtered_total + page_size - 1) // page_size if filtered_total else 0
        page_items = out[(page - 1) * page_size:page * page_size]
        return jsonify({"success": True, "jobs": page_items, "total": len(page_items),
                        "filtered_total": filtered_total, "page": page, "page_size": page_size,
                        "total_pages": total_pages,
                        "has_next": page * page_size < filtered_total,
                        "has_previous": page > 1})
    except Exception as e:
        logger.error("Prioritized failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/followups")
def api_followups():
    """Replies, follow-ups due and unsent drafts for Today (PRD phase 3)."""
    try:
        from core.services.reply_tracker import view
        return jsonify({"success": True, **view(auth_service.current_user_id())})
    except Exception as e:
        logger.error("Follow-ups failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/followups/sync", methods=["POST"])
def api_followups_sync():
    """Check Gmail headers now for sent emails, replies and bounces."""
    try:
        from core.services.reply_tracker import sync, view
        uid = auth_service.current_user_id()
        result = sync(uid)
        return jsonify({"success": result.get("ok", False), "sync": result, **view(uid)})
    except Exception as e:
        logger.error("Reply sync failed: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "Could not check Gmail. Reconnect Gmail in Settings and try again."}), 502


@app.route("/api/coming-up")
def api_coming_up():
    """Booked interviews and walk-ins still ahead, for the For you page."""
    try:
        from core.services.coming_up import upcoming
        return jsonify(upcoming(auth_service.current_user_id()))
    except Exception as e:
        logger.error("Coming up failed: %s", type(e).__name__)
        return jsonify({"error": "Could not load your interviews and walk-ins"}), 500


_TODAY_CACHE: dict = {}  # {user_id: (time, ranked jobs, runs finished by then)}
_TODAY_TTL = 600


def _runs_finished() -> int | None:
    """Changes when a run ends, wherever it worked: a list ranked before it is out of date."""
    try:
        conn = get_db()._read_conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM run_log WHERE LOWER(status) <> 'running'")
                return cur.fetchone()[0]
        finally:
            get_db()._put_conn(conn)
    except Exception:
        return None


@app.route("/api/today")
def api_today():
    """Today's shortlist (PRD R9): 10 to 20 ranked jobs with why each fits."""
    try:
        from core.services.today_service import build_shortlist, DEFAULT_SIZE
        try:
            size = int(request.args.get("size", DEFAULT_SIZE))
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "size must be an integer"}), 400
        # Ranking takes a few seconds (Neon round trips plus scoring every job), so keep
        # it for 10 minutes; applications are re-read on every call so an applied job drops at once.
        refresh = request.args.get("refresh") == "1"
        user_id = auth_service.current_user_id()
        cached = _TODAY_CACHE.get(user_id)
        runs = _runs_finished()
        if refresh or not cached or time.time() - cached[0] > _TODAY_TTL or cached[2] != runs:
            _TODAY_CACHE[user_id] = cached = (time.time(), _ranked_feed()[0], runs)
        ranked = cached[1]
        resume_skills = None
        try:
            parsed = (_active_resume_record() or get_db().get_resume_data() or {}).get("parsed_json") or {}
            if isinstance(parsed, str):
                parsed = json.loads(parsed)
            resume_skills = parsed.get("skills") or []
        except Exception as e:
            logger.warning("Today: could not read resume skills: %s", e)
        applied = set()
        apps = []
        try:
            from core.services.application_service import get_application_service
            apps = get_application_service().list_applications(limit=1000, user_id=auth_service.current_user_id())
            applied = {a.get("job_id") for a in apps if a.get("job_id")}
        except Exception as e:
            logger.warning("Today: could not read applications: %s", e)
        # Jobs hidden or found closed since the ranking was cached drop out too.
        try:
            ids = [(i.get("job") or {}).get("id") for i in ranked]
            ids = [i for i in ids if i]
            if ids:
                conn = get_db()._conn()
                try:
                    conn.autocommit = True  # one read: no BEGIN/ROLLBACK round trips
                    with conn.cursor() as cur:
                        cur.execute(f"SELECT id FROM {my_jobs.source()} WHERE id = ANY(%s) AND (hidden_at IS NOT NULL OR closed_at IS NOT NULL)", (ids,))
                        applied |= {r[0] for r in cur.fetchall()}
                finally:
                    get_db()._put_conn(conn)
        except Exception as e:
            logger.warning("Today: could not re-check hidden jobs: %s", e)
        out = build_shortlist(ranked, applied, size=size, resume_skills=resume_skills)
        numbers = None
        try:  # applied this week and reply rate (PRD phase 4)
            from core.services.today_service import week_numbers
            from core.services.reply_tracker import load_outreach
            numbers = week_numbers(apps, load_outreach(auth_service.current_user_id()))
        except Exception as e:
            logger.warning("Today: could not count applications and replies: %s", e)
        return jsonify({"success": True, "ranked_at": datetime.fromtimestamp(cached[0], timezone.utc).isoformat(),
                        "numbers": numbers, **out})
    except Exception as e:
        logger.error("Today shortlist failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/jobs/<int:job_id>/priority")
def api_job_priority(job_id):
    """Return ApplicationPriority for a single job."""
    job = get_db().get_job_by_id(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    try:
        from core.services.application_priority_service import get_priority_service
        from core.services.match_engine_adapters import CandidateAdapter, JobAdapter
        from core.services.match_engine2 import MatchEngine2
        from core.services.job_intelligence_service import get_job_intelligence_service
        from core.models import MatchAnalysis as _MA

        cand_input = CandidateAdapter().adapt_safe()
        j_service = get_job_intelligence_service()
        try:
            job_profile = j_service.build_job_intelligence(job)
            job_input = JobAdapter().adapt(job_profile)
        except Exception:
            job_input = JobAdapter().adapt_from_legacy(job_id=job_id, job_title=job.get("title",""), job_location=job.get("location",""))

        # Baseline
        baseline = None
        if job.get("match_details_json"):
            try:
                d = json.loads(job["match_details_json"])
                if "final_score" in d:
                    baseline = d
            except Exception:
                pass
        # Phase 45: stale baselines (older resume version) recompute; this
        # endpoint never persists. On recompute failure the previous baseline
        # is restored (availability never worse than before).
        _rv = _active_resume_version()
        _stale = None
        if not _baseline_is_fresh(baseline, _rv):
            _stale = baseline if isinstance(baseline, dict) else None
            baseline = None
        if baseline is None:
            try:
                svc = _build_match_service()
                rs = job.get("required_skills", [])
                if isinstance(rs, str):
                    try:
                        rs = json.loads(rs)
                    except Exception:
                        rs = []
                analysis = svc.analyze(job_id=job_id, job_title=job.get("title",""), job_location=job.get("location",""), jd_text=job.get("jd_text",""), required_skills=rs if isinstance(rs, list) else [])
                baseline = _stamp_baseline(json.loads(svc.to_json(analysis)), _rv)
            except Exception:
                baseline = _stale if _stale is not None else {"final_score": job.get("fit_score", 0) or 0}

        try:
            baseline_obj = _MA.model_validate(_model_baseline(baseline)) if isinstance(baseline, dict) and "final_score" in baseline else None
        except Exception:
            baseline_obj = None
        mr = MatchEngine2().analyze(cand_input, job_input, baseline_analysis=baseline_obj)
        disc = job.get("discovered_date") or job.get("scraped_at")
        has_desc = bool(job.get("jd_text") and job.get("jd_text","").strip())
        try:
            recruiters = get_db().get_all_recruiters()
            rec_exists = any(r.get("job_id")==job_id and r.get("email") for r in recruiters)
        except Exception:
            rec_exists = False
        pri = get_priority_service().evaluate(job_id, mr, disc, has_desc, job.get("source"), job.get("url"), rec_exists)
        return jsonify({"success": True, "priority": pri.model_dump(), "match_result": {
            "requirement_evaluations": [e.model_dump() for e in mr.requirement_evaluations],
            "experience_evaluations": [e.model_dump() for e in mr.experience_evaluations],
            "role_evaluations": [e.model_dump() for e in mr.role_evaluations],
            "location_evaluations": [e.model_dump() for e in mr.location_evaluations],
            "seniority_evaluations": [e.model_dump() for e in mr.seniority_evaluations],
        }})
    except Exception as e:
        logger.error("Priority failed for %s: %s", job_id, e, exc_info=True)
        return jsonify({"error": str(e)}), 500


@app.route("/api/jobs/<int:job_id>/opportunity-intelligence")
def api_job_opportunity_intelligence(job_id):
    """Phase 16: informational Opportunity Intelligence foundation (UNKNOWN unless computed)."""
    try:
        from core.services.opportunity_intelligence_service import _fetch_job_record
        job = _fetch_job_record(job_id)
    except Exception:
        job = None
    if not job:
        # Fall back to default pool for backward compat (production), then 404
        try:
            job = get_db().get_job_by_id(job_id)
        except Exception:
            job = None
    if not job:
        return jsonify({"error": "Job not found"}), 404
    try:
        from core.services.opportunity_intelligence_service import get_opportunity_intelligence_service
        svc = get_opportunity_intelligence_service()
        result = svc.get_for_job(job_id)
        if result is None:
            return jsonify({"error": "Job not found"}), 404
        return jsonify({"success": True, "opportunity_intelligence": result.to_response()})
    except Exception as e:
        logger.error("Opportunity intelligence failed for %s: %s", job_id, type(e).__name__)
        return jsonify({"error": "Internal server error"}), 500


# ── Applications (Phase 7 P0) ────────────────────────────────────────────────

@app.route("/api/applications", methods=["GET"])
def api_applications():
    try:
        from core.services.application_service import get_application_service
        svc = get_application_service()
        apps = svc.list_applications(limit=1000, user_id=auth_service.current_user_id())
        return jsonify({"success": True, "applications": apps})
    except Exception as e:
        logger.error("List applications failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/applications", methods=["POST"])
def api_applications_create():
    data = request.get_json(silent=True) or {}
    job_id = data.get("job_id")
    if not job_id:
        return jsonify({"error": "job_id required"}), 400
    try:
        int(job_id)
    except (TypeError, ValueError):
        return jsonify({"error": "job_id must be a valid integer"}), 400
    try:
        from core.services.application_service import get_application_service
        svc = get_application_service()
        if data.get("applied"):
            return jsonify({"success": True, "application": svc.applied_to(int(job_id), user_id=auth_service.current_user_id())}), 201
        app_row = svc.create_application(job_id=int(job_id), application_method=data.get("application_method", "MANUAL"), user_id=auth_service.current_user_id())
        return jsonify({"success": True, "application": app_row}), 201
    except ValueError as e:
        msg = str(e)
        code = 409 if "already exists" in msg else 400
        return jsonify({"error": msg}), code
    except Exception as e:
        logger.error("Create application failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/applications/board", methods=["GET"])
def api_applications_board():
    """Applications grouped into Saved, Applied, Interview, Offer and Closed (PRD phase 3)."""
    try:
        from core.services.application_service import get_application_service
        return jsonify({"success": True, **get_application_service().board(user_id=auth_service.current_user_id())})
    except Exception as e:
        logger.error("Applications board failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/applications/<int:app_id>/move", methods=["POST"])
def api_application_move(app_id):
    data = request.get_json(silent=True) or {}
    column = data.get("column")
    if not column:
        return jsonify({"error": "column required"}), 400
    try:
        from core.services.application_service import get_application_service
        app_row = get_application_service().move_to_column(
            app_id, column, outcome=data.get("outcome"), reason=data.get("reason"),
            user_id=auth_service.current_user_id())
        return jsonify({"success": True, "application": app_row})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Move application failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/applications/<int:app_id>", methods=["GET"])
def api_application_get(app_id):
    try:
        from core.services.application_service import get_application_service
        svc = get_application_service()
        app_row = svc.detail(app_id, user_id=auth_service.current_user_id())
        if not app_row:
            return jsonify({"error": "Application not found"}), 404
        timeline = svc.get_timeline(app_id, user_id=auth_service.current_user_id())
        return jsonify({"success": True, "application": app_row, "timeline": timeline})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Get application failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/applications/<int:app_id>", methods=["DELETE"])
def api_application_remove(app_id):
    """Take a saved job off the board."""
    from core.services.application_service import get_application_service
    try:
        get_application_service().remove(app_id, user_id=auth_service.current_user_id())
        return jsonify({"success": True})
    except NotFoundError as e:
        return jsonify({"error": str(e)}), 404
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Remove application failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/applications/<int:app_id>/details", methods=["PUT"])
def api_application_details(app_id):
    """The person's own notes, deadline and pay."""
    from core.services.application_service import get_application_service
    try:
        row = get_application_service().save_details(app_id, request.get_json(silent=True) or {}, user_id=auth_service.current_user_id())
        return jsonify({"success": True, "application": row})
    except NotFoundError as e:
        return jsonify({"error": str(e)}), 404
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except psycopg2.errors.UndefinedColumn:
        return jsonify({"error": "The server's database needs an update before this can be saved."}), 503
    except Exception as e:
        logger.error("Save details failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/sent-emails")
def api_sent_emails():
    """Emails this person sent with Applyr, for one job with ?job_id=."""
    from core.services import sent_mail
    try:
        rows = sent_mail.sent(auth_service.current_user_id(), request.args.get("job_id", type=int))
    except Exception as e:
        logger.error("Sent emails failed: %s", type(e).__name__)
        return jsonify({"error": "Could not load your sent emails."}), 500
    if rows is None:
        return jsonify({"error": "The server's database needs an update first."}), 503
    return jsonify({"success": True, "emails": rows})


@app.route("/api/applications/<int:app_id>", methods=["PATCH"])
def api_application_patch(app_id):
    data = request.get_json(silent=True) or {}
    state = data.get("state")
    if not state:
        return jsonify({"error": "state required"}), 400
    try:
        from core.services.application_service import get_application_service
        svc = get_application_service()
        app_row = svc.patch_state(app_id, state, user_id=auth_service.current_user_id())
        return jsonify({"success": True, "application": app_row})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Patch failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/applications/<int:app_id>/apply", methods=["POST"])
def api_application_apply(app_id):
    data = request.get_json(silent=True) or {}
    try:
        from core.services.application_service import get_application_service
        svc = get_application_service()
        # Capture snapshots if available (match/priority) — optional
        app_row = svc.apply_application(app_id, application_method=data.get("application_method", "MANUAL"), user_id=auth_service.current_user_id())
        return jsonify({"success": True, "application": app_row})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Apply failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/applications/<int:app_id>/outcome", methods=["POST"])
def api_application_outcome(app_id):
    data = request.get_json(silent=True) or {}
    outcome = data.get("outcome")
    if not outcome:
        return jsonify({"error": "outcome required"}), 400
    try:
        from core.services.application_service import get_application_service
        svc = get_application_service()
        app_row = svc.set_outcome(app_id, outcome, reason=data.get("reason"), user_id=auth_service.current_user_id())
        return jsonify({"success": True, "application": app_row})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Outcome failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/applications/<int:app_id>/events", methods=["POST"])
def api_application_events(app_id):
    data = request.get_json(silent=True) or {}
    event_type = data.get("event_type") or data.get("type")
    if not event_type:
        return jsonify({"error": "event_type required"}), 400
    try:
        from core.services.application_service import get_application_service
        svc = get_application_service()
        ev = svc.add_event(app_id, event_type, actor=data.get("actor", "user"), payload=json.dumps(data.get("payload", {})) if data.get("payload") else None, user_id=auth_service.current_user_id())
        return jsonify({"success": True, "event": ev}), 201
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Add event failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/applications/<int:app_id>/timeline", methods=["GET"])
def api_application_timeline(app_id):
    try:
        from core.services.application_service import get_application_service
        svc = get_application_service()
        timeline = svc.get_timeline(app_id, user_id=auth_service.current_user_id())
        return jsonify({"success": True, "timeline": timeline})
    except Exception as e:
        logger.error("Get timeline failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/applications/studio/<int:job_id>", methods=["POST", "GET"])
@limiter.limit("30 per hour", methods=["POST"])
def api_application_studio(job_id):
    """Application Studio — per-job preparation workspace (Phase 10). POST generates, GET returns latest."""
    if request.method == "GET":
        # Return latest studio run for this job if exists
        try:
            from core.services.studio_service import get_studio_service
            ctx = get_studio_service().latest(job_id, user_id=auth_service.current_user_id())
            if ctx is None:
                return jsonify({"success": False, "error": "No studio run found"}), 404
            return jsonify({"success": True, "studio": ctx})
        except Exception as e:
            logger.error("Studio GET failed: %s", e, exc_info=True)
            return jsonify({"error": "Internal server error"}), 500
    # POST — orchestrate
    try:
        from core.services.studio_service import get_studio_service
        svc = get_studio_service()
        ctx = svc.build(job_id, user_id=auth_service.current_user_id())
        # Persist (bounded snapshots)
        try:
            sid = svc.persist(ctx)
            ctx["studio_run_id"] = sid
        except Exception as e:
            logger.warning("Studio persist failed (non-fatal): %s", e)
        return jsonify({"success": True, "studio": ctx})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Studio failed for %s: %s", job_id, e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/applications/studio/<int:job_id>/chat", methods=["GET", "POST"])
@limiter.limit("60 per hour", methods=["POST"])
def api_studio_chat(job_id):
    """Chat-based refinement of a studio run's cover letter."""
    from core.services.studio_service import get_studio_service
    svc = get_studio_service()
    user_id = auth_service.current_user_id()
    if request.method == "GET":
        try:
            return jsonify({"success": True, "messages": svc.get_chat_history(job_id, user_id=user_id)})
        except Exception as e:
            logger.error("Studio chat history failed for %s: %s", job_id, e, exc_info=True)
            return jsonify({"error": "Internal server error"}), 500
    data = request.get_json(silent=True) or {}
    message = (data.get("message") or "").strip()
    if not message:
        return jsonify({"error": "message is required"}), 400
    try:
        result = svc.refine(job_id, message, user_id=user_id)
        return jsonify({"success": True, **result})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Studio refine failed for %s: %s", job_id, e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/applications/studio/<int:job_id>/<any(letter, resume):what>", methods=["PUT"])
def api_studio_edit(job_id, what):
    """Save the letter or this job's resume as the person changed it. A resume with text null goes back to Applyr's."""
    from core.services.studio_service import get_studio_service
    text = (request.get_json(silent=True) or {}).get("text")
    svc, uid = get_studio_service(), auth_service.current_user_id()
    try:
        if what == "letter":
            return jsonify({"success": True, **svc.edit_letter(job_id, str(text or ""), user_id=uid)})
        return jsonify({"success": True, "resume": svc.edit_resume(job_id, None if text is None else str(text), user_id=uid)})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Saving the edited %s failed for %s: %s", what, job_id, e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/applications/studio/<int:job_id>/<any(letter, resume):what>.<any(pdf, docx):kind>")
@limiter.limit("60 per hour")
def api_studio_file(job_id, what, kind):
    """The saved letter or resume as a PDF or Word file."""
    from core.services import documents
    from core.services.studio_service import get_studio_service
    try:
        ctx = get_studio_service().latest(job_id, user_id=auth_service.current_user_id()) or {}
        text = (ctx.get("cover_letter") or {}).get("text") if what == "letter" else (ctx.get("tailored_resume") or {}).get("preview")
        if not text:
            return jsonify({"error": "There's nothing to download yet."}), 404
        return send_file(io.BytesIO(documents.make(text, what, kind)), mimetype=documents.MIME[kind], as_attachment=True, download_name=f"{what}.{kind}")
    except Exception as e:
        logger.error("Making a %s for %s failed: %s", kind, job_id, e, exc_info=True)
        return jsonify({"error": "The file couldn't be made. Try the other format."}), 500


@app.route("/api/applications/studio/<int:job_id>/versions", methods=["GET"])
def api_studio_versions(job_id):
    """Version history of a job's cover letter (append-only studio_runs)."""
    try:
        from core.services.studio_service import get_studio_service
        svc = get_studio_service()
        versions = svc.list_versions(job_id, user_id=auth_service.current_user_id())
        return jsonify({"success": True, "versions": versions})
    except Exception as e:
        logger.error("Studio versions failed for %s: %s", job_id, e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/applications/studio/<int:job_id>/versions/<int:studio_run_id>/restore", methods=["POST"])
def api_studio_restore_version(job_id, studio_run_id):
    """Undo: restore an earlier cover-letter version as the new latest version."""
    try:
        from core.services.studio_service import get_studio_service
        svc = get_studio_service()
        result = svc.restore_version(job_id, studio_run_id, user_id=auth_service.current_user_id())
        return jsonify({"success": True, **result})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Studio restore failed for %s/%s: %s", job_id, studio_run_id, e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


# ── Interviews & Follow-ups (Phase 11) ────────────────────────────────────────

@app.route("/api/applications/<int:app_id>/interviews", methods=["GET", "POST"])
def api_application_interviews(app_id):
    if request.method == "GET":
        try:
            from core.services.interview_store_service import get_interview_store_service
            svc = get_interview_store_service()
            items = svc.list_for_application(app_id, user_id=auth_service.current_user_id())
            return jsonify({"success": True, "interviews": items})
        except NotFoundError as e:
            return jsonify({"error": str(e)}), 404
        except Exception as e:
            logger.error("List interviews failed: %s", e, exc_info=True)
            return jsonify({"error": "Internal server error"}), 500
    # POST
    data = request.get_json(silent=True) or {}
    stage = (data.get("stage") or "OTHER").strip().upper()
    scheduled_at = data.get("scheduled_at")
    notes = data.get("notes")
    if notes and len(notes) > 2000:
        return jsonify({"error": "Notes too long"}), 400
    if scheduled_at:
        try:
            at = datetime.fromisoformat(scheduled_at.replace("Z", "+00:00"))
        except (AttributeError, ValueError):
            return jsonify({"error": "That isn't a valid date and time"}), 400
        away = (at if at.tzinfo else at.replace(tzinfo=timezone.utc)) - datetime.now(timezone.utc)
        if not -90 < away.days < 366:
            return jsonify({"error": "Check the date: it's more than a year ahead or 3 months ago."}), 400
    try:
        from core.services.interview_store_service import get_interview_store_service
        svc = get_interview_store_service()
        row = svc.create(app_id, stage=stage, scheduled_at=scheduled_at, notes=notes, user_id=auth_service.current_user_id())
        return jsonify({"success": True, "interview": row}), 201
    except NotFoundError as e:
        return jsonify({"error": str(e)}), 404
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Create interview failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/interviews/<int:interview_id>/complete", methods=["POST"])
def api_interview_complete(interview_id):
    data = request.get_json(silent=True) or {}
    notes = data.get("notes")
    try:
        from core.services.interview_store_service import get_interview_store_service
        svc = get_interview_store_service()
        row = svc.complete(interview_id, notes=notes, user_id=auth_service.current_user_id())
        return jsonify({"success": True, "interview": row})
    except NotFoundError as e:
        return jsonify({"error": str(e)}), 404
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Complete interview failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/interviews/<int:interview_id>/cancel", methods=["POST"])
def api_interview_cancel(interview_id):
    try:
        from core.services.interview_store_service import get_interview_store_service
        svc = get_interview_store_service()
        row = svc.cancel(interview_id, user_id=auth_service.current_user_id())
        return jsonify({"success": True, "interview": row})
    except NotFoundError as e:
        return jsonify({"error": str(e)}), 404
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Cancel interview failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/applications/<int:app_id>/interview-prep", methods=["GET", "POST"])
def api_application_interview_prep(app_id):
    try:
        from core.services.interview_prep_service import get_interview_prep_service
        svc = get_interview_prep_service()
        kit = svc.generate_for_application(app_id, requesting_user_id=auth_service.current_user_id())
        return jsonify({"success": True, "prep": kit})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Interview prep failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/applications/<int:app_id>/follow-ups", methods=["GET", "POST"])
def api_application_followups(app_id):
    if request.method == "GET":
        try:
            from core.services.follow_up_service import get_follow_up_service
            svc = get_follow_up_service()
            items = svc.list_for_application(app_id, user_id=auth_service.current_user_id())
            return jsonify({"success": True, "follow_ups": items})
        except NotFoundError as e:
            return jsonify({"error": str(e)}), 404
        except Exception as e:
            logger.error("List follow-ups failed: %s", e, exc_info=True)
            return jsonify({"error": "Internal server error"}), 500
    data = request.get_json(silent=True) or {}
    ftype = (data.get("follow_up_type") or data.get("type") or "POST_APPLICATION").strip().upper()
    channel = (data.get("channel") or "EMAIL").strip().upper()
    scheduled_at = data.get("scheduled_at")
    subject = data.get("subject")
    preview = data.get("message_preview") or data.get("preview")
    if data.get("write"):  # a first version from the person's own facts
        from core.services.follow_up_service import get_follow_up_service
        try:
            made = get_follow_up_service().suggest(app_id, user_id=auth_service.current_user_id())
        except NotFoundError as e:
            return jsonify({"error": str(e)}), 404
        ftype, subject, preview = made["follow_up_type"], made["subject"], made["message_preview"]
    try:
        from core.services.follow_up_service import get_follow_up_service
        svc = get_follow_up_service()
        row = svc.create(app_id, follow_up_type=ftype, channel=channel, scheduled_at=scheduled_at, subject=subject, message_preview=preview, user_id=auth_service.current_user_id())
        return jsonify({"success": True, "follow_up": row}), 201
    except NotFoundError as e:
        return jsonify({"error": str(e)}), 404
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Create follow-up failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/follow-ups/<int:follow_up_id>", methods=["PATCH"])
def api_followup_update(follow_up_id):
    """Save the text, or say it was sent or isn't wanted."""
    data = request.get_json(silent=True) or {}
    from core.services.follow_up_service import get_follow_up_service
    try:
        row = get_follow_up_service().update(follow_up_id, auth_service.current_user_id(), subject=data.get("subject"),
                                             message=data.get("message"), status=data.get("status"))
        return jsonify({"success": True, "follow_up": row})
    except NotFoundError as e:
        return jsonify({"error": str(e)}), 404
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Update follow-up failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/follow-ups/<int:follow_up_id>/review", methods=["POST"])
def api_followup_review(follow_up_id):
    try:
        from core.services.follow_up_service import get_follow_up_service
        svc = get_follow_up_service()
        row = svc.review(follow_up_id, user_id=auth_service.current_user_id())
        return jsonify({"success": True, "follow_up": row})
    except NotFoundError as e:
        return jsonify({"error": str(e)}), 404
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Review follow-up failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/follow-ups/<int:follow_up_id>/approve", methods=["POST"])
def api_followup_approve(follow_up_id):
    try:
        from core.services.follow_up_service import get_follow_up_service
        svc = get_follow_up_service()
        row = svc.approve(follow_up_id, user_id=auth_service.current_user_id())
        return jsonify({"success": True, "follow_up": row})
    except NotFoundError as e:
        return jsonify({"error": str(e)}), 404
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Approve follow-up failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/follow-ups/<int:follow_up_id>/send", methods=["POST"])
def api_followup_send(follow_up_id):
    # Only allowed after APPROVED — never auto-send
    try:
        from core.services.follow_up_service import get_follow_up_service
        svc = get_follow_up_service()
        row = svc.mark_sent(follow_up_id, user_id=auth_service.current_user_id())
        return jsonify({"success": True, "follow_up": row})
    except NotFoundError as e:
        return jsonify({"error": str(e)}), 404
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Send follow-up failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


# ── Emails ────────────────────────────────────────────────────────────────────

@app.route("/api/emails")
def api_emails():
    try:
        emails = get_db().get_unsent_emails()
        for e in emails:
            e["company"] = _sanitize_company(e.get("company"))
        return jsonify({"success": True, "emails": emails, "total": len(emails)})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


_SENDING: set = set()  # (account, job) being sent right now
_SENDING_LOCK = threading.Lock()


def _asked_not_to_be_written_to(email: str) -> bool:
    from core.services.contacts import store
    try:
        return store.is_suppressed(email)
    except Exception as e:  # before migration 027 nobody could ask
        logger.warning("[app] opt-outs unavailable: %s", type(e).__name__)
        return False


@app.route("/api/emails/send", methods=["POST"])
def api_emails_send():
    """Bug 3 — manually send approved draft emails via EmailSender.

    Works regardless of DRY_RUN (DRY_RUN only governs auto-send at the end of a
    pipeline run, not explicit user sends from the review page). Each approved
    item may carry an edited subject/body; on success the job is marked 'sent'.
    """
    data = request.get_json(silent=True) or {}
    items = data.get("items") or []
    if not items:
        return jsonify({"success": False, "error": "No emails approved to send"}), 400

    user_id = auth_service.current_user_id()
    try:
        from email_module.sender import EmailSender
        sender = EmailSender()
    except Exception as e:
        return jsonify({"success": False, "error": f"Email sender unavailable: {e}"}), 500

    if not (sender.configured or sender.gmail_ready(user_id)):
        return jsonify({"success": False,
                        "error": "Email not configured — connect Gmail in Settings first."}), 400

    db = get_db()
    sent = 0
    failed = []
    for it in items:
        jid = it.get("id")
        job = db.get_job_by_id(jid) if jid is not None else None
        if not job:
            failed.append({"id": jid, "reason": "Job not found"})
            continue
        if (user_id, jid) in _SENDING or job.get("status") == "sent":  # two tabs, or a second press
            failed.append({"id": jid, "company": _sanitize_company(job.get("company")), "reason": "Already sent"})
            continue
        recipient = (job.get("hr_email") or "").strip()
        if recipient and _asked_not_to_be_written_to(recipient):
            failed.append({"id": jid, "company": _sanitize_company(job.get("company")),
                           "reason": "This person has asked not to be contacted through Applyr"})
            continue
        if not recipient:
            failed.append({"id": jid, "company": _sanitize_company(job.get("company")),
                           "reason": "No recruiter email — find a contact first"})
            continue
        subject = (it.get("subject") or job.get("email_subject") or "").strip()
        body = (it.get("body") or job.get("email_body") or "").strip()
        if not body:
            failed.append({"id": jid, "company": _sanitize_company(job.get("company")),
                           "reason": "Empty email body"})
            continue
        attachments = [p for p in (job.get("tailored_resume_path"), job.get("cover_letter_path"))
                       if p and os.path.exists(p)]
        # The text says a resume is attached, so one always is: the tailored file, else the person's own.
        resume = None
        if job.get("tailored_resume_path") not in attachments:
            from core.services.master_resume_service import get_master_resume_service
            resume = get_master_resume_service().active_file(user_id)
            if not resume:
                failed.append({"id": jid, "company": _sanitize_company(job.get("company")),
                               "reason": "Your resume file is missing. Add it again on the Resume page."})
                continue
        with _SENDING_LOCK:
            if (user_id, jid) in _SENDING:
                failed.append({"id": jid, "company": _sanitize_company(job.get("company")), "reason": "Already sent"})
                continue
            _SENDING.add((user_id, jid))
        try:
            ok = sender.send(to=recipient, subject=subject, body=body, attachments=attachments, user_id=user_id,
                             **({"files": [resume]} if resume else {}))
        except Exception as e:
            ok = False
            logger.error(f"[app] send failed for job {jid}: {e}")
        if ok:
            db.mark_job_applied(jid, subject=subject, body=body)
            sent += 1
        else:
            failed.append({"id": jid, "company": _sanitize_company(job.get("company")),
                           "reason": "Send failed (check provider/logs)"})
        _SENDING.discard((user_id, jid))  # from here its saved status says whether it went

    return jsonify({"success": True, "sent": sent, "failed": failed, "total": len(items)})


# ── History ───────────────────────────────────────────────────────────────────

@app.route("/api/logs")
def api_logs():
    try:
        runs = get_db().get_recent_run_logs(limit=20, started_by=_runs_shown_to())
        return jsonify({"success": True, "runs": runs})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ── Recruiters ────────────────────────────────────────────────────────────────

@app.route("/api/recruiters")
def api_recruiters():
    """Return discovered recruiters with confidence and API status."""
    try:
        recruiters = get_db().get_all_recruiters()
        api_status = {
            "clearbit": bool(os.getenv("CLEARBIT_API_KEY")),
            "hunter": bool(os.getenv("HUNTER_API_KEY")),
        }
        warnings = []
        if not api_status["clearbit"]:
            warnings.append("Clearbit API Missing — Limited company discovery")
        if not api_status["hunter"]:
            warnings.append("Hunter API Missing — Limited email discovery")
        if not api_status["clearbit"] and not api_status["hunter"]:
            warnings.append("Running in Limited Discovery Mode")

        return jsonify({
            "success": True,
            "recruiters": recruiters,
            "total": len(recruiters),
            "api_status": api_status,
            "warnings": warnings,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ── Analytics ─────────────────────────────────────────────────────────────────

@app.route("/api/analytics")
def api_analytics():
    conn = None
    try:
        db       = get_db()
        shown_to = _runs_shown_to()  # before taking a connection: it uses its own
        conn     = db._conn()
        all_jobs = db.get_all_jobs(limit=100, conn=conn)
        runs     = db.get_recent_run_logs(limit=50, conn=conn, started_by=shown_to)
        from core.services.funded_startups import count_recent
        startups_funded = count_recent(conn)
        user_id  = auth_service.current_user_id()

        # FIX 1: headline stats come from LIVE COUNT queries against the tables
        # (not the 100-row cached slice, not a run-scoped value) so the Home
        # dashboard always reflects what's actually in the DB. Every value is a
        # plain int (never None) — see FIX 2.
        with conn.cursor() as cur:
            # Phase 26: canonical library count (is_duplicate_of IS NULL) vs visible slice distinction
            try:
                cur.execute("SELECT count(*) FROM jobs WHERE is_duplicate_of IS NULL")
                total = cur.fetchone()[0] or 0
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                cur.execute("SELECT count(*) FROM jobs")
                total = cur.fetchone()[0] or 0
            cur.execute(f"SELECT count(*) FROM {my_jobs.source()} WHERE fit_score >= 70 AND is_duplicate_of IS NULL AND closed_at IS NULL "
                        "AND hidden_at IS NULL AND (fit_flags IS NULL OR fit_flags = '[]')")
            strong_matches = cur.fetchone()[0] or 0
            # Phase 26: Ready to Send is existing application backlog, not jobs table draft
            try:
                cur.execute("SELECT count(*) FROM applications WHERE current_state = 'READY_TO_APPLY' "
                            "AND user_id IS NOT DISTINCT FROM %s", (user_id,))
                drafted = cur.fetchone()[0] or 0
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                cur.execute("SELECT count(*) FROM jobs WHERE status IN ('sent','draft','ready')")
                drafted = cur.fetchone()[0] or 0
            emails_sent = db.sent_count(conn=conn)
            cur.execute("SELECT count(*) FROM recruiters")
            recruiters_found = cur.fetchone()[0] or 0
            cur.execute(f"SELECT COALESCE(AVG(fit_score), 0) FROM {my_jobs.source()}")
            avg = float(cur.fetchone()[0] or 0)

        # Everything about applications comes from this account's own history.
        # (application_tracker is an older table with no owner: never count from it.)
        from core.services.outcome_analytics_service import get_outcome_analytics_service
        from core.services.reply_tracker import load_outreach, summarise
        outcomes = get_outcome_analytics_service()
        applications = outcomes.applications(user_id)
        funnel = outcomes.funnel(rows=applications)
        percent = lambda rate: round((rate or 0) * 100, 1)
        applications_by_source = {}
        status_counts = {}
        for a in applications:
            if a["submitted"]:
                applications_by_source[a["source"]] = applications_by_source.get(a["source"], 0) + 1
            status_counts[a["state"].lower()] = status_counts.get(a["state"].lower(), 0) + 1

        sources = {}
        for j in all_jobs:
            # FIX 1: never a None key — a None source made jsonify(sort_keys) raise
            # "'<' not supported between NoneType and str" and 500'd the whole endpoint.
            src = j.get("source") or "unknown"
            sources[src] = sources.get(src, 0) + 1

        dry_run = os.getenv("DRY_RUN", "true").lower() == "true"
        referral_contacts = len(db.get_company_contacts(limit=100, conn=conn))

        return jsonify({"success": True, "analytics": {
            "total_jobs": total,
            "strong_matches": strong_matches,
            "recruiters_found": recruiters_found,
            "applications_drafted": drafted,
            "applications_submitted": funnel["applications_submitted"],
            # FIX 2: explicit integer stat-card counts (never null)
            "responses": funnel["response_count"],
            "interviews": funnel["interview_count"],
            "offers": funnel["offer_count"],
            "emails_drafted": len(db.get_unsent_emails()),
            "emails_sent": emails_sent,
            "avg_score": round(avg, 1),
            "total_runs": len(runs),
            "source_distribution": sources,
            "startup_matches": startups_funded,
            "referral_opportunities": referral_contacts,
            "official_careers_applications": sum(1 for j in all_jobs if (j.get("source") or "").lower() in ("company_careers", "greenhouse", "lever", "ashby", "workday")),
            "followups_due": len(summarise(load_outreach(user_id))["follow_ups_due"]),
            "interviews_scheduled": funnel["interview_count"],
            "offers_received": funnel["offer_count"],
            "applications_by_source": applications_by_source,
            "application_status_breakdown": status_counts,
            "interview_conversion_rate": percent(funnel["application_to_interview_rate"]),
            "company_response_rate": percent(funnel["application_to_response_rate"]),
            "weekly_activity": outcomes.weekly_activity(rows=applications),
            "dry_run": dry_run,
        }})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        if conn is not None:
            try:
                db._put_conn(conn)
            except Exception:
                pass


# ── Outcome Analytics (Phase 12) ────────────────────────────────────────────

@app.route("/api/analytics/overview", methods=["GET"])
def api_analytics_overview():
    try:
        from core.services.outcome_analytics_service import get_outcome_analytics_service
        svc = get_outcome_analytics_service()
        return jsonify({"success": True, "funnel": svc.funnel(user_id=auth_service.current_user_id()), "time": svc.time_metrics(user_id=auth_service.current_user_id())})
    except Exception as e:
        logger.error("Analytics overview failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/analytics/funnel", methods=["GET"])
def api_analytics_funnel():
    try:
        from core.services.outcome_analytics_service import get_outcome_analytics_service
        return jsonify({"success": True, "funnel": get_outcome_analytics_service().funnel(user_id=auth_service.current_user_id())})
    except Exception as e:
        logger.error("Funnel failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/analytics/sources", methods=["GET"])
def api_analytics_sources():
    try:
        from core.services.outcome_analytics_service import get_outcome_analytics_service
        return jsonify({"success": True, "sources": get_outcome_analytics_service().source_performance(user_id=auth_service.current_user_id())})
    except Exception as e:
        logger.error("Sources failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/analytics/priority", methods=["GET"])
def api_analytics_priority():
    try:
        from core.services.outcome_analytics_service import get_outcome_analytics_service
        return jsonify({"success": True, "priority": get_outcome_analytics_service().priority_insights(user_id=auth_service.current_user_id())})
    except Exception as e:
        logger.error("Priority analytics failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/analytics/insights", methods=["GET"])
def api_analytics_insights():
    try:
        from core.services.outcome_analytics_service import get_outcome_analytics_service
        return jsonify({"success": True, "insights": get_outcome_analytics_service().insights(user_id=auth_service.current_user_id())})
    except Exception as e:
        logger.error("Insights failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/feedback", methods=["GET", "POST"])
def api_feedback():
    if request.method == "GET":
        try:
            from core.services.feedback_service import get_feedback_service
            app_id = request.args.get("application_id", type=int)
            items = get_feedback_service().list(application_id=app_id, user_id=auth_service.current_user_id())
            return jsonify({"success": True, "feedback": items})
        except Exception as e:
            logger.error("List feedback failed: %s", e, exc_info=True)
            return jsonify({"error": "Internal server error"}), 500
    data = request.get_json(silent=True) or {}
    try:
        from core.services.feedback_service import get_feedback_service
        row = get_feedback_service().create(application_id=data.get("application_id"), job_id=data.get("job_id"), signal_type=data.get("signal_type"), value=data.get("value"), user_id=auth_service.current_user_id())
        return jsonify({"success": True, "feedback": row}), 201
    except NotFoundError as e:
        return jsonify({"error": str(e)}), 404
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("Create feedback failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


# ── Scheduler / Automation (Phase 13) ───────────────────────────────────────

@app.route("/api/scheduler/status", methods=["GET"])
def api_scheduler_status():
    try:
        from core.services.scheduler_service import get_scheduler_service
        return jsonify({"success": True, **get_scheduler_service().get_status(_runs_shown_to())})
    except Exception as e:
        logger.error("Scheduler status failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/scheduler/runs", methods=["GET"])
def api_scheduler_runs():
    try:
        from core.services.scheduler_service import get_scheduler_service
        limit = min(int(request.args.get("limit", 20)), 50)
        runs = get_scheduler_service().get_run_history(limit=limit, started_by=_runs_shown_to())
        return jsonify({"success": True, "runs": runs, "total": len(runs)})
    except Exception as e:
        logger.error("Scheduler runs failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/scheduler/trigger", methods=["POST"])
def api_scheduler_trigger():
    try:
        from core.services.scheduler_service import get_scheduler_service
        run_id = get_scheduler_service().trigger_run(triggered_by="manual")
        if not run_id:
            return jsonify({"success": False, "error": "Another run is already active"}), 409
        return jsonify({"success": True, "run_id": run_id, "message": "Pipeline run started"})
    except Exception as e:
        logger.error("Scheduler trigger failed: %s", e, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


# ── Startup Discovery ────────────────────────────────────────────────────────

@app.route("/api/candidate/intelligence", methods=["GET"])
def api_candidate_intelligence():
    """Return canonical Candidate Intelligence profile."""
    try:
        from core.services.candidate_intelligence_service import get_candidate_intelligence_service
        svc = get_candidate_intelligence_service()
        canonical_profile = svc.build_candidate_intelligence(user_id=auth_service.current_user_id())
        return jsonify({"success": True, "intelligence": canonical_profile.dict()})
    except Exception as e:
        logger.error(f"[app] Candidate Intelligence error: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 500



# ── Career Copilot & Interview Prep ───────────────────────────────────────────


@app.route("/api/copilot/chat", methods=["POST"])
@limiter.limit("60 per hour")
def api_copilot_chat():
    try:
        data = request.get_json(silent=True) or {}
        user_message = data.get("message", "").strip()
        history = data.get("history", [])
        job_id = data.get("job_id")

        # Load profile context
        profile = profile_store.load(auth_service.current_user_id())

        # Enhance with resume data
        resume_data = _active_resume_record() or get_db().get_resume_data()
        if resume_data and resume_data.get("parsed_json"):
            pj = resume_data["parsed_json"]
            profile["inferred_roles"] = resume_data.get("roles_json") or pj.get("roles", [])
            profile["skills"] = resume_data.get("skills_json") or pj.get("skills", [])

        # Load job context if job_id provided
        job_context = None
        if job_id:
            job_context = get_db().get_job_by_id(job_id)

        from core.services.copilot_service import get_copilot_service
        service = get_copilot_service()
        result = service.ask_copilot(
            user_message=user_message,
            history=history,
            candidate_profile=profile,
            job_context=job_context,
        )
        return jsonify({"success": True, **result})
    except Exception as e:
        logger.error(f"[app] Copilot error: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/interview/prep", methods=["POST"])
@limiter.limit("30 per hour")
def api_interview_prep():
    try:
        data = request.get_json(silent=True) or {}
        job_id = data.get("job_id")
        title = data.get("title", "")
        company = data.get("company", "")
        jd_text = data.get("jd_text", "")

        if job_id:
            job = get_db().get_job_by_id(job_id)
            if job:
                title = title or job.get("title", "")
                company = company or job.get("company", "")
                jd_text = jd_text or job.get("jd_text", "")

        if not title:
            title = "Software Engineer"
        if not company:
            company = "Target Company"

        # Load candidate skills
        candidate_skills = []
        resume_data = _active_resume_record() or get_db().get_resume_data()
        if resume_data:
            candidate_skills = resume_data.get("skills_json") or []
            if isinstance(candidate_skills, dict):
                all_s = []
                for v in candidate_skills.values():
                    if isinstance(v, list):
                        all_s.extend(v)
                candidate_skills = all_s

        from core.services.interview_service import get_interview_service
        service = get_interview_service()
        prep_kit = service.generate_prep_kit(
            job_title=title,
            company=company,
            jd_text=jd_text,
            candidate_skills=candidate_skills if isinstance(candidate_skills, list) else [],
        )
        return jsonify({"success": True, "prep": prep_kit})
    except Exception as e:
        logger.error(f"[app] Interview prep error: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/interview/evaluate", methods=["POST"])
@limiter.limit("30 per hour")
def api_interview_evaluate():
    try:
        data = request.get_json(silent=True) or {}
        question = data.get("question", "").strip()
        user_answer = data.get("user_answer", "").strip()
        expected_topic = data.get("expected_topic", "").strip()

        from core.services.interview_service import get_interview_service
        service = get_interview_service()
        evaluation = service.evaluate_answer(
            question=question,
            user_answer=user_answer,
            expected_topic=expected_topic,
        )
        return jsonify({"success": True, "evaluation": evaluation})
    except Exception as e:
        logger.error(f"[app] Interview evaluation error: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 500


# ── Email Status & Test ──────────────────────────────────────────────────────


@app.route("/api/email/status")
def api_email_status():
    """Return email provider configuration status using EmailSender."""
    try:
        from email_module.sender import EmailSender
        sender = EmailSender()
        ps = sender.provider_status(auth_service.current_user_id())
        resend_configured = ps.get("resend", {}).get("configured", False)
        gs = ps.get("gmail", {})
        gmail_configured = gs.get("authenticated", False)
        gmail_account = gs.get("account") or os.getenv("FROM_EMAIL")
        gmail_status = "connected" if gmail_configured else "not_authenticated"
        configured = ps.get("can_send", False)
        provider = ps.get("active_provider")
    except Exception as e:
        logger.warning(f"[app] EmailSender error: {e}")
        resend_configured = False
        gs = {}
        gmail_configured = bool(os.path.exists(os.getenv("GMAIL_CREDENTIALS_PATH", "./email_module/credentials.json")))
        gmail_account = None
        gmail_status = "error"
        configured = gmail_configured
        provider = "gmail" if gmail_configured else None

    return jsonify({
        "success": True,
        "configured": configured,
        "provider": provider,
        "from_email": gmail_account or os.getenv("FROM_EMAIL"),
        "resend_configured": resend_configured,
        "gmail": {
            "configured": gmail_configured,
            "account": gmail_account,
            "status": gmail_status,
            "has_credentials": gs.get("credentials", False) if isinstance(gs, dict) else False,
            "has_token": gs.get("token", False) if isinstance(gs, dict) else False,
            "token_expired": False,
        },
    })


def _with_reason(result: dict) -> dict:
    """A failed test email always carries an `error` the page can show."""
    if result.get("success") or result.get("error"):
        return result
    provider = (result.get("status") or {}).get("active_provider") or result.get("provider")
    if not provider or provider == "none":
        return {**result, "error": "No email account is connected. Connect Gmail in Settings first."}
    return {**result, "error": "The email provider didn't accept the message."}


@app.route("/api/email/test", methods=["POST"])
def api_email_test():
    """Send a test email to verify provider configuration."""
    try:
        body = request.get_json(silent=True) or {}
        to = body.get("to") or os.getenv("FROM_EMAIL")
        user_id = auth_service.current_user_id()

        # Try this user's Gmail first
        gmail = get_gmail_service()
        if gmail.is_ready(user_id):
            result = gmail.send_test(user_id=user_id, to=to)
            return jsonify(_with_reason(result))

        # Fallback to Resend
        from email_module.sender import EmailSender
        sender = EmailSender()
        result = sender.send_test(to=to, user_id=user_id)
        return jsonify(_with_reason(result))
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


# ── Granular Email Health (for Settings page diagnostics) ─────────────────────

@app.route("/api/email-status")
def api_email_diagnostics():
    """Granular email health check for Settings page."""
    try:
        from email_module.sender import EmailSender
        sender = EmailSender()
        return jsonify({"success": True, **sender.provider_status(auth_service.current_user_id())})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/email-test", methods=["POST"])
def api_email_diagnostics_test():
    """'Send Test Email' button on Settings page."""
    try:
        from email_module.sender import EmailSender
        data = request.get_json(silent=True) or {}
        to   = data.get("to")
        sender = EmailSender()
        result = sender.send_test(to=to, user_id=auth_service.current_user_id())
        return jsonify({"success": result["success"], **result})
    except Exception as e:
        logger.error(f"[app] Email test failed: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 500


# ── Gmail OAuth ───────────────────────────────────────────────────────────────

@app.route("/api/gmail/auth-url", methods=["GET"])
def api_gmail_auth_url():
    """Generate Google OAuth authorization URL."""
    gmail = get_gmail_service()
    if not gmail.has_credentials_file:
        return jsonify({
            "success": False,
            "error": "Gmail isn't set up on this server. Its owner needs to add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET.",
        }), 400

    redirect_uri = public_base_url() + "/api/gmail/callback"
    auth_url, error = gmail.get_auth_url(redirect_uri, user_id=auth_service.current_user_id())
    if error:
        return jsonify({"success": False, "error": error}), 500

    return jsonify({"success": True, "auth_url": auth_url})


def _gmail_result_page(title: str, message: str, status: int = 200):
    """What the tab Google returns to shows. It closes itself when Gmail was connected."""
    close = "<script>window.close()</script>" if status == 200 else ""
    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{escape(title)} - Applyr</title></head>"
        "<body style='background:#0B0D10;color:#EDEEF0;display:flex;align-items:center;justify-content:center;"
        "min-height:100vh;margin:0;padding:24px;box-sizing:border-box;font-family:sans-serif;flex-direction:column;"
        "gap:8px;text-align:center'>"
        f"<h1 style='font-size:18px;margin:0'>{escape(title)}</h1>"
        f"<p style='font-size:14px;color:#8B919A;margin:0'>{escape(message)}</p>{close}</body></html>"
    ), status, {"Content-Type": "text/html; charset=utf-8"}


@app.route("/api/gmail/callback", methods=["GET"])
def api_gmail_callback():
    """Handle Gmail OAuth callback — exchange code for token."""
    failed = "Gmail wasn't connected"
    code = request.args.get("code")
    if request.args.get("error") or not code:
        return _gmail_result_page(
            failed, "Google didn't give Applyr access. To try again, open Settings and choose Connect Gmail.", 400)

    success, message = get_gmail_service().handle_callback(
        code, request.args.get("state") or "", public_base_url() + "/api/gmail/callback")
    if not success:  # the service has logged why
        return _gmail_result_page(
            failed, "The link may have expired. Open Settings and choose Connect Gmail again.", 400)
    return _gmail_result_page("Gmail connected", f"{message}. You can close this tab and return to Applyr.")


@app.route("/api/gmail/status", methods=["GET"])
def api_gmail_status():
    """Return Gmail connection status — never exposes tokens."""
    gmail = get_gmail_service()
    try:
        status = gmail.get_status(auth_service.current_user_id())
        return jsonify({"success": True, **status})
    except Exception as e:
        return jsonify({"success": False, "status": "error", "error": str(e)})


@app.route("/api/gmail/disconnect", methods=["POST"])
def api_gmail_disconnect():
    """Revoke Gmail token and disconnect."""
    gmail = get_gmail_service()
    gmail.revoke_token(auth_service.current_user_id())
    return jsonify({"success": True, "status": "disconnected"})


@app.route("/api/onboarding")
def api_onboarding():
    """Where this person is in setting up, and what their resume already answers."""
    from core.services import onboarding
    try:
        return jsonify({"success": True, **onboarding.status(auth_service.current_user_id())})
    except Exception as e:
        logger.error("[app] Onboarding status failed: %s", type(e).__name__)
        return jsonify({"success": False, "error": "Couldn't load your setup."}), 500


# ── Setup Wizard Status ──────────────────────────────────────────────────────

@app.route("/api/setup/status")
def api_setup_status():
    """Return setup completion status for onboarding wizard."""
    resume_dir = ROOT / "resume"

    resume_data = None
    try:
        resume_data = _active_resume_record() or get_db().get_resume_data()
    except Exception:
        pass

    resume_parsed = bool(resume_data and resume_data.get("parse_status") == "success")
    if ai_keys.current_user() is None:
        resume_uploaded = any((resume_dir / name).exists()
                              for name in ["master_resume.pdf", "master_resume.docx", "master_resume.txt"])
    else:  # those files are from before accounts, not this person's
        resume_uploaded = bool(resume_data)

    # Any one AI provider key (yours from Settings, or the server's) is enough.
    groq_ok = any(ai_keys.get_key(p) for p in ai_keys.PROVIDERS)

    tavily_key = os.getenv("TAVILY_API_KEY", "")
    tavily_ok = bool(tavily_key and tavily_key != "tvly_xxxxxxxxxxxxx")

    gemini_ok = bool(ai_keys.get_key("gemini"))

    try:
        from email_module.sender import EmailSender
        sender = EmailSender()
        ps = sender.provider_status(auth_service.current_user_id())
        email_ok = ps.get("can_send", False)
        from_email = ps.get("gmail", {}).get("account") or os.getenv("FROM_EMAIL", "")
    except Exception:
        email_ok = False

    hunter_key = os.getenv("HUNTER_API_KEY", "")
    clearbit_key = os.getenv("CLEARBIT_API_KEY", "")
    recruiter_ok = bool(hunter_key or clearbit_key)

    steps = [
        {"id": "resume_uploaded", "label": "Resume Uploaded", "ok": resume_uploaded,
         "message": "Resume uploaded" if resume_uploaded else "No resume uploaded"},
        {"id": "resume_parsed", "label": "Resume Parsed", "ok": resume_parsed,
         "message": "Resume parsed successfully" if resume_parsed else "Resume not yet parsed"},
        {"id": "groq", "label": "AI Key Added", "ok": groq_ok,
         "message": "AI provider key ready" if groq_ok else "Add a Groq, OpenRouter or Gemini key in Settings"},
        {"id": "tavily", "label": "Tavily Connected", "ok": tavily_ok,
         "message": "Tavily API connected" if tavily_ok else "Tavily API key missing"},
        {"id": "gemini", "label": "Gemini Backup", "ok": gemini_ok,
         "message": "Gemini configured" if gemini_ok else "Gemini key missing (optional)"},
        {"id": "email", "label": "Email Configured", "ok": email_ok,
         "message": f"Email ready ({from_email})" if email_ok else "Email not configured — set RESEND_API_KEY"},
        {"id": "recruiter", "label": "Recruiter Discovery", "ok": recruiter_ok,
         "message": "Recruiter discovery active" if recruiter_ok else "Limited — no Hunter or Clearbit key"},
    ]

    completed = sum(1 for s in steps if s["ok"])
    total = len(steps)
    percent = round(completed / total * 100) if total > 0 else 0

    return jsonify({
        "success": True,
        "steps": steps,
        "completed": completed,
        "total": total,
        "percent": percent,
        "ready": percent >= 60,  # Ready to run if most critical steps are done
    })


# ── Contact finder (core/services/contacts) ──────────────────────────────────
from core.services.contacts.routes import bp as contacts_bp  # noqa: E402
# Not the search status: the page asks for it every 1.5 seconds while a search runs.
limiter.limit("120 per hour", exempt_when=lambda: request.endpoint == "contacts.get_search")(contacts_bp)
app.register_blueprint(contacts_bp)
app.view_functions["contacts.opt_out"] = limiter.limit("10 per hour")(app.view_functions["contacts.opt_out"])
from core.services.funded_startups import bp as funded_bp  # noqa: E402
from core.services.scheduled_account import bp as scheduled_account_bp  # noqa: E402
app.register_blueprint(funded_bp)
app.register_blueprint(scheduled_account_bp)


# ── Run ───────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    # Startup validation
    logger.info("=" * 50)
    logger.info("Applyr API — Starting up")

    # Gmail check
    gmail = get_gmail_service()
    if gmail.has_credentials_file:
        status = gmail.get_status()
        if status.get("status") == "connected":
            account = status.get("account") or "unknown"
            logger.info("[Gmail] Connected — account: %s", account)
        elif status.get("status") == "expired_token":
            logger.warning("[Gmail] Token expired — will auto-refresh on send")
        elif status.get("status") == "not_authenticated":
            logger.warning("[Gmail] Credentials found but not authenticated — use Settings > Connect Gmail")
        else:
            logger.warning("[Gmail] Not configured — status: %s", status.get("status"))
    else:
        logger.info("[Gmail] Not configured — set GMAIL_CREDENTIALS_PATH")

    # Resend check
    resend_key = os.getenv("RESEND_API_KEY", "")
    from_email = os.getenv("FROM_EMAIL", "")
    if resend_key and from_email:
        logger.info("[Resend] Configured — from: %s", from_email)
    else:
        logger.info("[Resend] Not configured")

    # Discovery runs live inside this process, so a run still marked "running" now died
    # with the last process (a restart or crash). Left as is, it would block every later run.
    try:
        from core.services.auth_service import db_conn
        with db_conn() as _c, _c.cursor() as _cur:
            _cur.execute("UPDATE run_log SET status = 'failed', finished_at = COALESCE(finished_at, %s), "
                         "error_summary = COALESCE(error_summary, 'Interrupted: the app stopped during the run') "
                         "WHERE LOWER(status) = 'running'", (datetime.now().isoformat(),))
            if _cur.rowcount:
                logger.warning("[Startup] Marked %d interrupted discovery run(s) as failed", _cur.rowcount)
            _c.commit()
    except Exception as e:
        logger.warning("[Startup] Could not clear interrupted runs (non-fatal): %s", e)

    # Phase 13: Start scheduler singleton
    try:
        from core.services.scheduler_service import init_scheduler
        scheduler_started = init_scheduler()
        if scheduler_started:
            logger.info("[Scheduler] Started — runs at 09:00, 12:00, 15:00, 18:00 IST")
        else:
            logger.info("[Scheduler] Not started — SCHEDULER_ENABLED=false or APScheduler missing")
    except Exception as e:
        logger.warning("[Scheduler] Init failed (non-fatal): %s", e)

    port = int(os.getenv("FLASK_PORT", 5000))
    logger.info("Starting server on http://localhost:%d", port)
    logger.info("=" * 50)

    app.run(
        debug=os.getenv("DEBUG", "true").lower() == "true",
        use_reloader=False,
        host="0.0.0.0",
        port=port,
        threaded=True,  # serve the SSE stream + UI polls + background run concurrently
    )

