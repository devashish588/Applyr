"""Whose profile and job preferences to use.

Each account has its own row in user_profiles (migration 031). Without an
account (local single-user mode) the profile is the profile.json file, which is
personal and never committed; until it exists the profile is empty.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

from psycopg2 import errors
from psycopg2.extras import Json

from core.ai import keys as ai_keys

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[2]


class ProfileStorageNotReady(RuntimeError):
    """The user_profiles table is missing: migration 031 has not been run."""


def file_path() -> Path:
    return Path(os.getenv("PROFILE_PATH") or ROOT / "profile.json")


def _from_file() -> Dict[str, Any]:
    try:
        return json.loads(file_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        logger.warning("[profile] could not read the profile file: %s", type(e).__name__)
        return {}


def _new_profile(name: Optional[str], email: Optional[str]) -> Dict[str, Any]:
    return {
        "personal": {"name": name or "", "email": email or ""},
        "skills": {"languages": [], "frameworks": [], "tools": [], "certifications": []},
        "job_preferences": {"target_roles": [], "target_locations": [], "remote_ok": True, "fulltime_only": False},
        "experience_summary": "",
        "key_achievements": [],
    }


def load(user_id: Optional[int] = None) -> Dict[str, Any]:
    """The profile of this account, or of whoever the current work is for."""
    uid = user_id if user_id is not None else ai_keys.current_user()
    if uid is None:
        return _from_file() or _new_profile(None, None)
    from core.services.auth_service import db_conn
    try:
        with db_conn(autocommit=True) as conn, conn.cursor() as cur:
            cur.execute("SELECT profile_json FROM user_profiles WHERE user_id = %s", (uid,))
            row = cur.fetchone()
        if row:
            return row[0]
    except errors.UndefinedTable:
        logger.warning("[profile] user_profiles is missing: run db/migrations/031_per_user_data.sql")
    # First use. On an install with one account, profile.json is that person's:
    # save a copy as theirs, so it stays theirs if someone else signs up later.
    if ai_keys.single_user_id() == uid:
        profile = _from_file()
        if profile:
            try:
                save(uid, profile)
            except ProfileStorageNotReady:
                pass
            return profile
    with db_conn(autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("SELECT name, email FROM users WHERE id = %s", (uid,))
        row = cur.fetchone() or (None, None)
    return _new_profile(*row)


def save(user_id: Optional[int], profile: Dict[str, Any]) -> None:
    if user_id is None:
        file_path().write_text(json.dumps(profile, indent=2), encoding="utf-8")
        return
    from core.services.auth_service import db_conn
    try:
        with db_conn(autocommit=True) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO user_profiles (user_id, profile_json) VALUES (%s, %s) "
                "ON CONFLICT (user_id) DO UPDATE SET profile_json = EXCLUDED.profile_json, updated_at = NOW()",
                (user_id, Json(profile)))
    except errors.UndefinedTable as e:
        raise ProfileStorageNotReady("run db/migrations/031_per_user_data.sql") from e


def load_for_library() -> Dict[str, Any]:
    """The profile behind the shared job library's rules: the owner's, else the local one."""
    return load(ai_keys.owner_user_id())
