from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable


OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"


def explain_openrouter_error(message: str) -> str:
    if "user not found" in str(message).lower():
        return "OpenRouter အကောင့် သို့မဟုတ် model route ကို အတည်ပြု၍ မရပါ။"
    return str(message)

class OpenRouterError(RuntimeError):
    def __init__(self, message: str, *, billed: bool = False, status: int | None = None):
        super().__init__(message)
        self.billed = billed
        self.status = status


@dataclass
class OpenRouterResponse:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    finish_reason: str | None = None
    error_type: str | None = None
    error_message: str | None = None
    billed: bool = False


def _number(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


class OpenRouterClient:
    def __init__(self, api_key: str, *, timeout_seconds: float = 240,
                 opener: Callable[..., Any] | None = None,
                 base_url: str = OPENROUTER_URL):
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds
        self.opener = opener or urllib.request.urlopen
        self.base_url = base_url

    def generate(self, prompt: str, *, model: str, max_output_tokens: int | None = None,
                 provider: dict[str, Any] | None = None, **_: Any) -> dict[str, Any]:
        body: dict[str, Any] = {"model": model, "messages": [{"role": "user", "content": prompt}]}
        if max_output_tokens is not None:
            body["max_tokens"] = max_output_tokens
        if provider:
            provider = dict(provider)
            max_price = provider.get("max_price")
            if isinstance(max_price, (int, float)):
                provider["max_price"] = {"prompt": float(max_price), "completion": float(max_price)}
            body["provider"] = provider
        request = urllib.request.Request(
            self.base_url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self.opener(request, timeout=self.timeout_seconds) as response:
                status = int(getattr(response, "status", 200))
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = int(exc.code)
            message = _error_message(raw) or str(exc.reason)
            raise OpenRouterError(explain_openrouter_error(message), billed=status >= 500, status=status) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise OpenRouterError(str(exc), billed=False) from exc
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OpenRouterError("OpenRouter returned invalid JSON", billed=status >= 500, status=status) from exc
        if status >= 400 or data.get("error"):
            error = data.get("error") if isinstance(data.get("error"), dict) else {}
            raise OpenRouterError(explain_openrouter_error(str(error.get("message") or "OpenRouter request failed")), billed=status >= 500, status=status)
        choices = data.get("choices") or []
        message = choices[0].get("message", {}) if choices else {}
        text = message.get("content", "") if isinstance(message, dict) else ""
        usage = data.get("usage") or {}
        cost = _number(data.get("cost"))
        if cost is None:
            cost = _number(usage.get("cost"))
        return {"text": text or "", "input_tokens": int(usage.get("prompt_tokens", 0) or 0),
                "output_tokens": int(usage.get("completion_tokens", 0) or 0),
                "cost_usd": cost, "finish_reason": choices[0].get("finish_reason") if choices else None,
                "sources": [], "grounding_used": False}


def _error_message(raw: bytes) -> str:
    try:
        data = json.loads(raw.decode("utf-8"))
        error = data.get("error", data)
        return str(error.get("message", "")) if isinstance(error, dict) else str(error)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ""
