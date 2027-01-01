"""Bring-your-own-key resolution for AI providers.

Where a provider's key comes from, in order:
  1. the signed-in user's own key (saved encrypted from Settings), for work
     done in their request or in a pipeline run they started;
  2. on a single-user install (one account in `users`), that account's keys,
     so scheduled runs work after you paste keys in Settings;
  3. the server's environment (.env), for operators who prefer env keys.

Keys are stored encrypted (Fernet, derived from SECRET_KEY) as one JSON object
per user in users.encrypted_llm_api_key; users.llm_provider lists which
providers are set. Older rows holding a single bare key still read correctly.
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import threading
import time
from contextlib import contextmanager
from typing import Iterator, Optional

import requests

logger = logging.getLogger("applyr.ai.keys")

# provider -> (env var, placeholder values that mean "not set")
PROVIDERS: dict[str, tuple[str, set[str]]] = {
    "groq": ("GROQ_API_KEY", {"gsk_xxxxxxxxxxxxx"}),
    "openrouter": ("OPENROUTER_API_KEY", set()),
    "gemini": ("GEMINI_API_KEY", set()),
}

_current_user: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar("applyr_key_user", default=None)
_CACHE: dict[object, tuple[float, object]] = {}
_CACHE_TTL = 60.0
_LOCK = threading.Lock()


# ── storage ───────────────────────────────────────────────────────────────────
def _db():
    from core.services import auth_service
    return auth_service


def _decode(ciphertext: Optional[str], provider_col: Optional[str]) -> dict[str, str]:
    if not ciphertext:
        return {}
    plain = _db().decrypt_api_key(ciphertext)
    if not plain:
        return {}
    try:
        data = json.loads(plain)
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if k in PROVIDERS and isinstance(v, str) and v}
    except ValueError:
        pass
    # Legacy row: one bare key for llm_provider (default groq).
    prov = (provider_col or "groq").split(",")[0].strip() or "groq"
    return {prov: plain} if prov in PROVIDERS else {}


def stored_keys(user_id: int) -> dict[str, str]:
    """Decrypted {provider: key} for a user, cached briefly."""
    hit = _CACHE.get(("user", user_id))
    if hit and time.monotonic() - hit[0] < _CACHE_TTL:
        return dict(hit[1])  # type: ignore[arg-type]
    keys: dict[str, str] = {}
    try:
        with _db().db_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT encrypted_llm_api_key, llm_provider FROM users WHERE id=%s", (user_id,))
                row = cur.fetchone()
        if row:
            keys = _decode(row[0], row[1])
    except Exception as e:
        logger.warning(f"[keys] could not read stored keys: {type(e).__name__}")
    _CACHE[("user", user_id)] = (time.monotonic(), keys)
    return dict(keys)


def _write(user_id: int, keys: dict[str, str]) -> None:
    enc = _db().encrypt_api_key(json.dumps(keys)) if keys else None
    providers = ",".join(sorted(keys)) or None
    with _db().db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE users SET encrypted_llm_api_key=%s, llm_provider=%s WHERE id=%s",
                        (enc, providers, user_id))
        conn.commit()
    clear_cache()


def save_key(user_id: int, provider: str, api_key: str) -> None:
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider {provider!r}")
    keys = stored_keys(user_id)
    keys[provider] = api_key.strip()
    _write(user_id, keys)


def remove_key(user_id: int, provider: Optional[str] = None) -> None:
    keys = stored_keys(user_id)
    if provider:
        keys.pop(provider, None)
    else:
        keys = {}
    _write(user_id, keys)


def clear_cache() -> None:
    _CACHE.clear()


def _single_user_id() -> Optional[int]:
    """The only account on a self-hosted install, else None."""
    hit = _CACHE.get("single")
    if hit and time.monotonic() - hit[0] < _CACHE_TTL:
        return hit[1]  # type: ignore[return-value]
    uid = None
    try:
        with _db().db_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM users ORDER BY id LIMIT 2")
                rows = cur.fetchall()
        if len(rows) == 1:
            uid = rows[0][0]
    except Exception:
        uid = None
    _CACHE["single"] = (time.monotonic(), uid)
    return uid


def single_user_id() -> Optional[int]:
    """The only account on this install, else None. Work and data that name no
    owner (scheduled runs, data from before sign-in existed) are that person's."""
    return _single_user_id()


def owner_user_id() -> Optional[int]:
    """Whose install this is: the only account, or with several the one the owner chose
    (core/services/scheduled_account.py), else the oldest that has a resume. Scheduled runs and the shared library's rules follow this person."""
    uid = single_user_id()
    if uid is not None:
        return uid
    try:
        with _db().db_conn() as conn:
            with conn.cursor() as cur:
                # A chosen account that has since removed its resume can't be searched for.
                cur.execute("SELECT to_regclass('scheduled_account') IS NOT NULL")
                if cur.fetchone()[0]:
                    cur.execute("SELECT s.user_id FROM scheduled_account s WHERE s.chosen_at IS NOT NULL AND EXISTS "
                                "(SELECT 1 FROM resumes r WHERE r.user_id = s.user_id AND r.active = TRUE)")
                    if (chosen := cur.fetchone()):
                        return chosen[0]
                cur.execute("SELECT MIN(user_id) FROM resumes WHERE active = TRUE AND user_id IS NOT NULL")
                return cur.fetchone()[0]
    except Exception:
        return None


# ── resolution ────────────────────────────────────────────────────────────────
def _env_key(provider: str) -> str:
    env, placeholders = PROVIDERS[provider]
    v = os.getenv(env, "").strip()
    return "" if v in placeholders else v


def resolve(provider: str) -> tuple[str, Optional[str]]:
    """(key, origin) where origin is "user", "server" or None when missing."""
    if provider not in PROVIDERS:
        return "", None
    for uid in (_current_user.get(), _single_user_id()):
        if uid is not None:
            k = stored_keys(uid).get(provider)
            if k:
                return k, "user"
    k = _env_key(provider)
    return (k, "server") if k else ("", None)


def get_key(provider: str) -> str:
    return resolve(provider)[0]


@contextmanager
def acting_as(user_id: Optional[int]) -> Iterator[None]:
    """Use this user's keys for AI calls made inside the block."""
    token = _current_user.set(user_id)
    try:
        yield
    finally:
        _current_user.reset(token)


def current_user() -> Optional[int]:
    return _current_user.get()


def set_current_user(user_id: Optional[int]):
    return _current_user.set(user_id)


def reset_current_user(token) -> None:
    _current_user.reset(token)


# ── live check ────────────────────────────────────────────────────────────────
def check_key(provider: str, api_key: str, timeout: float = 10.0) -> tuple[bool, str]:
    """Ask the provider whether a key works, without spending tokens.

    Returns (ok, message). A network failure is reported as not verified,
    not as an invalid key.
    """
    try:
        if provider == "groq":
            r = requests.get("https://api.groq.com/openai/v1/models",
                             headers={"Authorization": f"Bearer {api_key}"}, timeout=timeout)
        elif provider == "openrouter":
            r = requests.get("https://openrouter.ai/api/v1/key",
                             headers={"Authorization": f"Bearer {api_key}"}, timeout=timeout)
        elif provider == "gemini":
            r = requests.get("https://generativelanguage.googleapis.com/v1beta/models",
                             headers={"x-goog-api-key": api_key}, timeout=timeout)
        else:
            return False, "Unknown provider"
    except requests.RequestException:
        return False, "Could not reach the provider to check this key. Try again."
    if r.status_code == 200:
        return True, "Key works"
    if r.status_code in (400, 401, 403):
        return False, "The provider rejected this key"
    if r.status_code == 429:
        return True, "Key accepted (provider is rate-limiting right now)"
    return False, f"Provider answered {r.status_code}; try again later"
