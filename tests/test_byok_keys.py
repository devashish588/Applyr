"""BYOK key resolution (offline: the users table is faked)."""
import json
from contextlib import contextmanager

import pytest

from core.ai import keys
from core.services import auth_service


class FakeDB:
    """users table: id -> (encrypted_llm_api_key, llm_provider)."""

    def __init__(self, rows):
        self.rows = dict(rows)

    @contextmanager
    def conn(self):
        db = self

        class Cur:
            def execute(self, sql, params=()):
                self.sql, self.params = sql, params
                if sql.startswith("SELECT id FROM users"):
                    self.out = [(uid,) for uid in sorted(db.rows)][:2]
                elif sql.startswith("SELECT encrypted_llm_api_key"):
                    r = db.rows.get(params[0])
                    self.out = [r] if r else []
                elif sql.startswith("UPDATE users"):
                    enc, prov, uid = params
                    db.rows[uid] = (enc, prov)

            def fetchone(self):
                return self.out[0] if self.out else None

            def fetchall(self):
                return self.out

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class Conn:
            def cursor(self):
                return Cur()

            def commit(self):
                pass

        yield Conn()


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    for env, _ in keys.PROVIDERS.values():
        monkeypatch.delenv(env, raising=False)
    fake = FakeDB({})
    monkeypatch.setattr(auth_service, "db_conn", fake.conn)
    keys.clear_cache()
    yield fake
    keys.clear_cache()


def test_env_only(db, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_server")
    assert keys.resolve("groq") == ("gsk_server", "server")
    assert keys.resolve("gemini") == ("", None)
    monkeypatch.setenv("GROQ_API_KEY", "gsk_xxxxxxxxxxxxx")  # template placeholder
    assert keys.resolve("groq") == ("", None)


def test_user_key_beats_server_key_and_is_encrypted(db, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_server")
    db.rows = {1: (None, None), 2: (None, None)}
    keys.save_key(1, "groq", "gsk_mine_123456")
    enc, prov = db.rows[1]
    assert "gsk_mine" not in enc and prov == "groq"
    assert keys.resolve("groq") == ("gsk_server", "server")  # two users: no single-user fallback
    with keys.acting_as(1):
        assert keys.resolve("groq") == ("gsk_mine_123456", "user")
        assert keys.resolve("gemini") == ("", None)
    with keys.acting_as(2):
        assert keys.resolve("groq") == ("gsk_server", "server")


def test_single_user_install_uses_saved_keys_without_request(db):
    db.rows = {7: (None, None)}
    keys.save_key(7, "openrouter", "sk-or-abcdefgh")
    keys.save_key(7, "gemini", "AIzaabcdefgh")
    assert db.rows[7][1] == "gemini,openrouter"
    assert keys.get_key("openrouter") == "sk-or-abcdefgh"
    keys.remove_key(7, "openrouter")
    assert keys.get_key("openrouter") == "" and keys.get_key("gemini") == "AIzaabcdefgh"
    keys.remove_key(7)
    assert db.rows[7] == (None, None) and keys.get_key("gemini") == ""


def test_legacy_single_key_row_still_reads(db):
    db.rows = {3: (auth_service.encrypt_api_key("gsk_legacy_key"), "groq")}
    with keys.acting_as(3):
        assert keys.get_key("groq") == "gsk_legacy_key"
    db.rows = {3: (auth_service.encrypt_api_key(json.dumps({"gemini": "AIzaX1234567", "bogus": "x"})), "gemini")}
    keys.clear_cache()
    assert keys.stored_keys(3) == {"gemini": "AIzaX1234567"}


def test_unknown_provider_rejected(db):
    with pytest.raises(ValueError):
        keys.save_key(1, "openai", "sk-123456789")
    assert keys.resolve("openai") == ("", None)


def test_providers_resolve_per_call_and_gemini_key_not_in_url(db, monkeypatch):
    from core.ai.providers.gemini import GeminiProvider
    from core.ai.providers.groq import GroqProvider
    g = GroqProvider()
    assert g.health_check() is False
    monkeypatch.setenv("GROQ_API_KEY", "gsk_later")
    assert g.api_key == "gsk_later" and g.health_check() is True  # no restart needed

    sent = {}

    class Resp:
        status_code = 200

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": "hi"}]}}], "usageMetadata": {}}

    def fake_post(url, headers=None, json=None, timeout=None):
        sent.update(url=url, headers=headers)
        return Resp()

    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSECRET123")
    from core.ai.providers import gemini as gmod
    monkeypatch.setattr(gmod.requests, "post", fake_post)
    from core.ai.schemas import AIRequest
    try:
        GeminiProvider().generate(AIRequest(task="t", messages=[{"role": "user", "content": "hi"}]))
    except Exception:
        pass  # response parsing details don't matter here
    assert "AIzaSECRET123" not in sent["url"] and sent["headers"]["x-goog-api-key"] == "AIzaSECRET123"


def test_check_key_maps_status_codes(monkeypatch):
    class R:
        def __init__(self, code):
            self.status_code = code

    for code, ok in [(200, True), (401, False), (403, False), (429, True), (500, False)]:
        monkeypatch.setattr(keys.requests, "get", lambda *a, _c=code, **k: R(_c))
        assert keys.check_key("groq", "gsk_x")[0] is ok
    def boom(*a, **k):
        raise keys.requests.ConnectionError()
    monkeypatch.setattr(keys.requests, "get", boom)
    assert keys.check_key("gemini", "x") == (False, "Could not reach the provider to check this key. Try again.")
