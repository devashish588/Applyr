"""AI provider failures seen in a real discovery run: OpenRouter's model name sent to
Groq and Gemini on fallback, Gemini's bad-key 400 retried as a server error, and
rate limits retried after half a second instead of when the provider says."""
from unittest.mock import MagicMock, PropertyMock, patch

import pytest

from core.ai.errors import AuthenticationError, RateLimitError
from core.ai.gateway import AIGateway
from core.ai.providers.gemini import GeminiProvider
from core.ai.providers.groq import GroqProvider
from core.ai.schemas import AIRequest, AIResponse


def _resp(status, body=None, headers=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = body or {}
    r.headers = headers or {}
    r.text = str(body)
    if status >= 400:
        import requests
        r.raise_for_status.side_effect = requests.HTTPError(f"{status} Client Error")
    return r


class _Fake:
    def __init__(self, name, fail=None):
        self.name, self.fail, self.models = name, fail, []

    def health_check(self):
        return True

    def generate(self, req):
        self.models.append(req.model_preference)
        if self.fail:
            raise self.fail
        return AIResponse(text="ok", provider=self.name, model=req.model_preference or "own", request_id="r")


def test_model_name_goes_only_to_the_provider_it_was_chosen_for():
    gw = AIGateway()
    gw.providers = {"groq": _Fake("groq"), "openrouter": _Fake("openrouter", AuthenticationError("expired")),
                    "gemini": _Fake("gemini")}
    res = gw.generate(AIRequest(prompt="hi", provider_preference="openrouter", model_preference="openai/gpt-4o"))
    assert gw.providers["openrouter"].models == ["openai/gpt-4o"]
    assert gw.providers["groq"].models == [None]  # falls back with its own model
    assert res.provider == "groq"


def test_model_name_without_a_provider_choice_is_not_sent_to_every_provider():
    gw = AIGateway()
    gw.providers = {"groq": _Fake("groq", AuthenticationError("bad")), "openrouter": _Fake("openrouter"),
                    "gemini": _Fake("gemini")}
    gw.generate(AIRequest(prompt="hi", model_preference="openai/gpt-4o"))
    assert gw.providers["groq"].models == ["openai/gpt-4o"]  # the first provider tried keeps it
    assert gw.providers["openrouter"].models == [None]


@patch("requests.post")
def test_gemini_bad_key_is_an_auth_error(post):
    post.return_value = _resp(400, {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.",
                                              "status": "INVALID_ARGUMENT",
                                              "details": [{"reason": "API_KEY_INVALID"}]}})
    p = GeminiProvider()
    with patch.object(GeminiProvider, "api_key", new_callable=PropertyMock, return_value="bad"), \
            pytest.raises(AuthenticationError):
        p.generate(AIRequest(prompt="hi"))


@patch("requests.post")
def test_rate_limit_carries_the_providers_wait(post):
    post.return_value = _resp(429, {"error": {"message": "Rate limit reached"}}, {"retry-after": "7"})
    p = GroqProvider()
    with patch.object(GroqProvider, "api_key", new_callable=PropertyMock, return_value="k"), \
            pytest.raises(RateLimitError) as e:
        p.generate(AIRequest(prompt="hi"))
    assert e.value.retry_after == 7.0


def test_gateway_waits_as_long_as_the_provider_asks(monkeypatch):
    slept = []
    monkeypatch.setattr("core.ai.gateway.time.sleep", lambda s: slept.append(s))
    err = RateLimitError("429")
    err.retry_after = 7.0

    class _Once(_Fake):
        def generate(self, req):
            if not self.models:
                self.models.append(1)
                raise err
            return AIResponse(text="ok", provider=self.name, model="m", request_id="r")

    gw = AIGateway()
    gw.providers = {"groq": _Once("groq"), "openrouter": _Fake("openrouter"), "gemini": _Fake("gemini")}
    assert gw.generate(AIRequest(prompt="hi")).provider == "groq"
    assert slept == [7.0]
