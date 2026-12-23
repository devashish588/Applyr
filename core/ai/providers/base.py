"""
Abstract AI Provider Interface — Applyr 2.0
===========================================

Base class for Groq, OpenRouter, and Gemini provider adapters.
"""

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional
from core.ai.schemas import AIRequest, AIResponse


class BaseAIProvider(ABC):
    """Abstract provider adapter interface."""

    def __init__(self, name: str):
        self.name = name

    @property
    def api_key(self) -> str:
        """Resolved on every call: the user's own key (BYOK) first, then the server's env.
        A key set directly on the provider (tests, one-off scripts) wins."""
        explicit = getattr(self, "_explicit_key", None)
        if explicit is not None:
            return explicit
        from core.ai.keys import get_key
        return get_key(self.name)

    @api_key.setter
    def api_key(self, value: str) -> None:
        self._explicit_key = value

    @staticmethod
    def _retry_after(resp) -> Optional[float]:
        """Seconds the provider asks us to wait after a 429, when it says."""
        try:
            v = (resp.headers or {}).get("retry-after") or (resp.headers or {}).get("Retry-After")
            return float(v) if v not in (None, "") else None
        except (TypeError, ValueError):
            return None

    def _rate_limited(self, resp, label: str):
        from core.ai.errors import RateLimitError
        err = RateLimitError(f"{label} rate limit exceeded (HTTP 429)")
        err.retry_after = self._retry_after(resp)
        return err

    @abstractmethod
    def generate(self, request: AIRequest) -> AIResponse:
        """Send request to provider API and return normalized AIResponse."""
        pass

    @abstractmethod
    def health_check(self) -> bool:
        """Lightweight check verifying if provider API key & endpoint are configured."""
        pass

    @staticmethod
    def _normalize_messages(request: AIRequest) -> List[Dict[str, str]]:
        """Normalize prompt or message list into standard OpenAI-compatible role dicts."""
        if request.messages:
            result = []
            for m in request.messages:
                if isinstance(m, dict):
                    role = m.get("role", "user")
                    if role in ("human", "user"):
                        role = "user"
                    elif role in ("ai", "assistant"):
                        role = "assistant"
                    elif role in ("system",):
                        role = "system"
                    result.append({"role": role, "content": str(m.get("content", ""))})
                elif hasattr(m, "type") and hasattr(m, "content"):
                    role = getattr(m, "type", "user")
                    if role == "human":
                        role = "user"
                    elif role == "ai":
                        role = "assistant"
                    result.append({"role": role, "content": str(getattr(m, "content", ""))})
            return result

        messages = []
        if request.system_prompt:
            messages.append({"role": "system", "content": request.system_prompt})
        if request.prompt:
            messages.append({"role": "user", "content": request.prompt})
        if not messages:
            messages.append({"role": "user", "content": "Hello"})
        return messages
