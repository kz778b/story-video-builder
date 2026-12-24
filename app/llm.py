from dataclasses import dataclass, field
from typing import Any, Protocol
import re
import threading
import time

from .jobs import JobStore
from .quota import DailyModelCounter
from .settings import cost_usage_path, model_usage_path, settings
from .model_router import OpenRouterClient, OpenRouterError
from .costs import CostLedger, calculate_cost, utc_timestamp

def sanitize_error(message: str) -> str:
    message = re.sub(r"(?i)(api[_ -]?key|token|authorization|bearer)\s*[:=]\s*[^\s,;}]+", r"\1=[REDACTED]", str(message))
    message = re.sub(r"AIza[0-9A-Za-z_-]{20,}|sk-[0-9A-Za-z_-]{16,}", "[REDACTED]", message)
    return message[:300]


def explain_provider_error(message: str) -> str:
    safe = sanitize_error(message)
    if "User location is not supported for the API use" in safe:
        return (
            "Gemini API က လက်ရှိအသုံးပြုနေသော နေရာဒေသကို မထောက်ပံ့ပါ။ "
            "ထောက်ပံ့သောဒေသရှိ Google project/API key သုံးပါ၊ သို့မဟုတ် offline စမ်းသပ်ရန် "
            "stub_mode: true ပြောင်းပါ။"
        )
    if "User not found" in safe:
        return "OpenRouter အကောင့် သို့မဟုတ် API key အတည်ပြုမှု မအောင်မြင်ပါ။ Model route ကို အစားထိုးမထားဘဲ ပြင်ဆင်ပါ။"
    if "OPENROUTER_API_KEY" in safe:
        return "OPENROUTER_API_KEY မတွေ့ပါ။ .env ထဲတွင် ထည့်ပါ။"
    lower = safe.lower()
    if "timeout" in lower or "timed out" in lower or "deadline" in lower:
        return (
            "Gemini API က သတ်မှတ်ချိန်အတွင်း အဖြေမပြန်ပါ (timeout)။ "
            "ကွန်ရက်/VPN ကို စစ်ပြီး ထပ်စမ်းပါ။"
        )
    if any(marker in lower for marker in ("429", "quota", "resource_exhausted", "rate limit", "too many requests")):
        return "Gemini API အသုံးပြုမှု ကန့်သတ်ချက် ပြည့်နေပါသည် (quota/rate limit)။ ခဏစောင့်ပြီး ထပ်စမ်းပါ။"
    return safe


def _run_with_deadline(fn: Any, timeout_seconds: float | None) -> Any:
    """Run a blocking provider call and return control at the wall-clock deadline."""
    if not timeout_seconds or timeout_seconds <= 0:
        return fn()
    result: dict[str, Any] = {}

    def runner() -> None:
        try:
            result["value"] = fn()
        except BaseException as exc:  # re-raised in the caller thread
            result["error"] = exc

    thread = threading.Thread(target=runner, daemon=True, name="llm-provider-deadline")
    thread.start()
    thread.join(timeout_seconds)
    if thread.is_alive():
        raise TimeoutError(f"provider call exceeded {timeout_seconds:g}s wall-clock deadline")
    if "error" in result:
        raise result["error"]
    return result.get("value")


def _diagnostic_suffix(payload: dict[str, Any]) -> str:
    """Short, safe diagnostic tail for empty or incomplete responses."""
    if not isinstance(payload, dict):
        return ""
    parts: list[str] = []
    if payload.get("finish_reason"):
        parts.append(f"finish_reason={payload['finish_reason']}")
    native = payload.get("native_finish_reason")
    if native and str(native) != str(payload.get("finish_reason")):
        parts.append(f"native_finish_reason={native}")
    if payload.get("output_tokens"):
        parts.append(f"completion_tokens={payload['output_tokens']}")
    if payload.get("reasoning_tokens"):
        parts.append(f"reasoning_tokens={payload['reasoning_tokens']}")
    return f" [{', '.join(parts)}]" if parts else ""


def _call_diagnostics(payload: Any, *, model: str, route: str, attempts: int,
                      error: BaseException | None = None) -> dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    input_tokens = int(data.get("input_tokens", usage.get("prompt_tokens", 0)) or 0)
    output_tokens = int(data.get("output_tokens", usage.get("completion_tokens", 0)) or 0)
    reasoning_tokens = int(data.get("reasoning_tokens", usage.get("reasoning_tokens", 0)) or 0)
    return {
        "model": model, "route": route, "attempts": attempts,
        "finish_reason": data.get("finish_reason"),
        "native_finish_reason": data.get("native_finish_reason"),
        "input_tokens": input_tokens, "output_tokens": output_tokens,
        "reasoning_tokens": reasoning_tokens,
        "thoughts_tokens": int(data.get("thoughts_tokens", 0) or 0),
        "usage": usage or {"prompt_tokens": input_tokens, "completion_tokens": output_tokens,
                           "reasoning_tokens": reasoning_tokens},
        "cost_usd": float(data.get("cost_usd") or 0.0),
        "error_type": data.get("error_type") or (type(error).__name__ if error else None),
        "error_message": sanitize_error(str(error)) if error else "",
    }


@dataclass
class LLMResult:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    attempts: int = 1
    provider: str = "stub"
    model: str = "stub"
    sources: list[dict[str, str]] = field(default_factory=list)
    grounding_available: bool = False
    grounding_error: str | None = None
    finish_reason: str | None = None
    thoughts_tokens: int = 0
    prompt_feedback: Any = None
    error_type: str | None = None
    error_message: str | None = None
    requested_model: str | None = None
    fallback_used: bool = False
    route: str = "stub"
    cost_usd: float = 0.0
    cost_source: str = "estimate"
    role: str | None = None
    reasoning_tokens: int = 0
    native_finish_reason: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)


class Provider(Protocol):
    def generate(self, prompt: str, **kwargs: Any) -> dict[str, Any]: ...
    def generate_vision(self, prompt: str, images: list[tuple[str, bytes]], **kwargs: Any) -> dict[str, Any]: ...

class StubProvider:
    def generate(self, prompt: str, **kwargs: Any) -> dict[str, Any]:
        return {"text": "Stub response; no external model call was made.", "input_tokens": 0,
                "output_tokens": 0, "finish_reason": "STOP", "thoughts_tokens": 0,
                "sources": [], "grounding_used": False}

    def generate_vision(self, prompt: str, images: list[tuple[str, bytes]], **kwargs: Any) -> dict[str, Any]:
        return {"text": "A consistent simple stickman character with a round head, expressive eyes and mouth, thin dark outlines, a compact body, and clean articulated limbs. The character uses restrained flat colours with minimal shading and clear readable gestures. Keep proportions and line weight consistent across scenes; preserve the same face, body construction, and accessories whenever the character appears in every scene and pose.", "input_tokens": 0, "output_tokens": 0, "finish_reason": "STOP", "thoughts_tokens": 0, "sources": [], "grounding_used": False}

class GeminiProvider:
    def __init__(self, model: str, api_key: str, timeout_seconds: float):
        self.api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds

    def _client(self, timeout_seconds: float | None = None):
        from google import genai
        seconds = self.timeout_seconds if timeout_seconds is None else timeout_seconds
        # A fresh client per request avoids sharing SDK transports across worker threads.
        return genai.Client(api_key=self.api_key, http_options={"timeout": int(seconds * 1000)})

    @staticmethod
    def _usage(response: Any) -> tuple[int, int, int]:
        usage = getattr(response, "usage_metadata", None)
        return (int(getattr(usage, "prompt_token_count", 0) or 0),
                int(getattr(usage, "candidates_token_count", 0) or 0),
                int(getattr(usage, "thoughts_token_count", 0) or 0))

    @staticmethod
    def _sources(response: Any) -> list[dict[str, str]]:
        sources: list[dict[str, str]] = []
        candidates = getattr(response, "candidates", None) or []
        metadata = getattr(candidates[0], "grounding_metadata", None) if candidates else None
        chunks = getattr(metadata, "grounding_chunks", None) or []
        for chunk in chunks:
            web = getattr(chunk, "web", None)
            uri = getattr(web, "uri", None) if web else None
            title = getattr(web, "title", "") if web else ""
            if uri and uri not in {item["url"] for item in sources}:
                sources.append({"title": str(title or uri), "url": str(uri)})
        return sources

    @staticmethod
    def _supports_thinking(model: str) -> bool:
        return "flash-lite" not in model.lower() and "flash_lite" not in model.lower()

    def generate(self, prompt: str, *, model: str | None = None, grounded: bool = False, json_mode: bool = False,
                 response_schema: Any = None, max_output_tokens: int | None = None, thinking_budget: int | None = None, timeout_seconds: float | None = None,
                 video_url: str | None = None, reasoning_max_tokens: int | None = None) -> dict[str, Any]:
        from google.genai import types
        kwargs: dict[str, Any] = {}
        contents: Any = prompt
        if video_url:
            contents = [prompt, types.Part.from_uri(file_uri=video_url, mime_type="video/mp4")]
            kwargs["tools"] = [types.Tool(google_search=types.GoogleSearch())]
        if json_mode:
            kwargs["responseMimeType"] = "application/json"
        if response_schema is not None:
            kwargs["responseSchema"] = response_schema
        if max_output_tokens is not None:
            kwargs["maxOutputTokens"] = max_output_tokens
        if thinking_budget is not None and self._supports_thinking(model or self.model):
            try:
                kwargs["thinkingConfig"] = types.ThinkingConfig(thinkingBudget=thinking_budget)
            except AttributeError:
                pass
        seconds = self.timeout_seconds if timeout_seconds is None else float(timeout_seconds)
        client = self._client(seconds)

        def request():
            try:
                return client.models.generate_content(
                    model=model or self.model, contents=contents, config=types.GenerateContentConfig(**kwargs)
                )
            finally:
                close = getattr(client, "close", None)
                if callable(close):
                    close()

        response = _run_with_deadline(request, seconds)
        input_tokens, output_tokens, thoughts_tokens = self._usage(response)
        candidates = getattr(response, "candidates", None) or []
        finish = getattr(candidates[0], "finish_reason", None) if candidates else None
        feedback = getattr(response, "prompt_feedback", None)
        sources = self._sources(response)
        return {"text": getattr(response, "text", "") or "", "input_tokens": input_tokens,
                "output_tokens": output_tokens, "thoughts_tokens": thoughts_tokens,
                "finish_reason": str(finish) if finish is not None else None,
                "prompt_feedback": str(feedback) if feedback else None, "sources": sources,
                "grounding_used": bool(sources)}

    def generate_vision(self, prompt: str, images: list[tuple[str, bytes]], **kwargs: Any) -> dict[str, Any]:
        from google.genai import types
        contents: list[Any] = [prompt]
        contents.extend(types.Part.from_bytes(data=data, mime_type=mime) for mime, data in images)
        client = self._client(kwargs.get("timeout_seconds"))
        try:
            response = client.models.generate_content(model=self.model, contents=contents, config=types.GenerateContentConfig(maxOutputTokens=kwargs.get("max_output_tokens", 1000)))
        finally:
            close = getattr(client, "close", None)
            if callable(close): close()
        input_tokens, output_tokens, thoughts_tokens = self._usage(response)
        candidates = getattr(response, "candidates", None) or []
        finish = getattr(candidates[0], "finish_reason", None) if candidates else None
        return {"text": getattr(response, "text", "") or "", "input_tokens": input_tokens, "output_tokens": output_tokens, "thoughts_tokens": thoughts_tokens, "finish_reason": str(finish) if finish is not None else None, "sources": [], "grounding_used": False}

    def generate_with_grounding(self, prompt: str, **kwargs: Any) -> dict[str, Any]:
        try:
            result = self.generate(prompt, grounded=True, **kwargs)
            if not result["text"]:
                result["error_type"] = "EmptyResponse"
                result["error_message"] = "Gemini returned no text"
            return result
        except Exception as exc:
            return {"text": "", "input_tokens": 0, "output_tokens": 0, "thoughts_tokens": 0,
                    "sources": [], "grounding_used": False, "error_type": type(exc).__name__,
                    "error_message": str(exc)}

class OpenRouterProvider:
    def __init__(self, config: dict[str, Any]):
        key = config.get("openrouter_api_key")
        if not key:
            raise RuntimeError("OPENROUTER_API_KEY မတွေ့ပါ။ .env ထဲတွင် ထည့်ပါ။")
        router = config.get("openrouter") if isinstance(config.get("openrouter"), dict) else {}
        self.client = OpenRouterClient(key, timeout_seconds=float(router.get("timeout_seconds", 240)))
        self.config = config

    def generate(self, prompt: str, **kwargs: Any) -> dict[str, Any]:
        model = str(kwargs.get("model") or "")
        router = self.config.get("openrouter") if isinstance(self.config.get("openrouter"), dict) else {}
        provider = router.get("deepseek_provider") if model.startswith("deepseek/") else None
        return self.client.generate(prompt, model=model, max_output_tokens=kwargs.get("max_output_tokens"),
                                    provider=provider,
                                    reasoning_max_tokens=kwargs.get("reasoning_max_tokens"))

    def generate_vision(self, prompt: str, images: list[tuple[str, bytes]], **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("OpenRouter image calls are not enabled in this stage")

def provider_from_config(config: dict[str, Any]) -> Provider:
    if config.get("stub_mode", True):
        return StubProvider()
    if config.get("provider") == "gemini":
        key = config.get("gemini_api_key")
        if not key:
            raise RuntimeError(
                "GEMINI_API_KEY မတွေ့ပါ။ stub_mode: false ဖြစ်သောကြောင့် "
                ".env ထဲတွင် GEMINI_API_KEY ထည့်ပါ၊ သို့မဟုတ် offline စမ်းသပ်ရန် "
                "stub_mode: true ပြောင်းပါ။"
            )
        return GeminiProvider(config["model"], key, float(config.get("timeout_seconds", 90)))
    raise RuntimeError(f"Unsupported LLM provider: {config.get('provider')}")

class LLM:
    def __init__(self, store: JobStore, config: dict[str, Any] | None = None, provider: Provider | None = None, counter: DailyModelCounter | None = None):
        self.store, self.config = store, config or settings()
        self.provider = provider or provider_from_config(self.config)
        counter_path = self.config.get("quota_counter_path")
        self.counter = counter or DailyModelCounter(counter_path or model_usage_path())
        self.ledger = CostLedger(self.config.get("cost_usage_path") or cost_usage_path())
        self._openrouter: OpenRouterProvider | None = None

    def resolve_model(self, job_type: str | None = None, model: str | None = None) -> str:
        if model:
            return model
        models = self.config.get("models")
        roles = self.config.get("roles")
        if job_type and isinstance(roles, dict) and roles.get(job_type):
            return str(roles[job_type])
        if job_type and isinstance(models, dict) and models.get(job_type):
            return str(models[job_type])
        return str(self.config.get("model", "gemini-2.5-flash"))

    def _fallback_model(self, primary: str) -> str | None:
        roles = self.config.get("roles")
        if isinstance(roles, dict) and primary in {str(value) for value in roles.values()}:
            if primary.startswith("google/"):
                return primary
            return None
        models = self.config.get("models")
        if not isinstance(models, dict):
            return None
        bulk = models.get("bulk")
        quality = models.get("quality")
        if primary == bulk and quality and quality != primary:
            return str(quality)
        if primary == quality and bulk and bulk != primary:
            return str(bulk)
        return None

    def generate_vision(self, job_id: str, stage: str, prompt: str, images: list[tuple[str, bytes]], *, max_output_tokens: int = 1000) -> LLMResult:
        started = time.monotonic()
        payload = self.provider.generate_vision(prompt, images, max_output_tokens=max_output_tokens)
        if not payload.get("text"):
            raise RuntimeError("EmptyResponse: vision provider returned no text")
        result = LLMResult(payload["text"], payload.get("input_tokens", 0), payload.get("output_tokens", 0), 1, self.config.get("provider", "stub") if not isinstance(self.provider, StubProvider) else "stub", self.config.get("model", "stub") if not isinstance(self.provider, StubProvider) else "stub", [], False, None, payload.get("finish_reason"), payload.get("thoughts_tokens", 0))
        self._safe_log(job_id, stage, result, started)
        return result

    def _log(self, job_id: str, stage: str, result: LLMResult, started: float) -> None:
        input_rate = float(self.config.get("cost_per_million_input_tokens", 0))
        output_rate = float(self.config.get("cost_per_million_output_tokens", 0))
        configured_prices = self.config.get("openrouter", {}).get("prices", {}) if isinstance(self.config.get("openrouter"), dict) else {}
        pricing = configured_prices.get(result.model, {}) if isinstance(configured_prices, dict) else {}
        calculated = calculate_cost(result.input_tokens, result.output_tokens, pricing)
        if result.cost_source == "api":
            cost = float(result.cost_usd or 0.0)
            source = "api"
        else:
            cost = result.cost_usd if result.cost_usd else calculated
            source = result.cost_source if result.cost_usd else ("estimate" if pricing else "unknown")
        usage = result.usage or {"prompt_tokens": result.input_tokens, "completion_tokens": result.output_tokens,
                                 "total_tokens": result.input_tokens + result.output_tokens,
                                 "reasoning_tokens": result.reasoning_tokens}
        record = {"stage": stage, "role": result.role or stage, "provider": result.provider, "model": result.model,
            "route": result.route, "attempts": result.attempts, "elapsed_seconds": round(time.monotonic() - started, 3),
            "timestamp": utc_timestamp(), "input_tokens": result.input_tokens, "output_tokens": result.output_tokens,
            "thoughts_tokens": result.thoughts_tokens, "reasoning_tokens": result.reasoning_tokens,
            "finish_reason": result.finish_reason, "native_finish_reason": result.native_finish_reason,
            "usage": usage,
            "prompt_feedback": result.prompt_feedback, "grounding_used": result.grounding_available,
            "source_count": len(result.sources), "error_type": result.error_type,
            "error_message": result.error_message, "requested_model": result.requested_model,
            "fallback_used": result.fallback_used, "cost_usd": round(cost, 10), "cost_source": source,
            "estimated_cost": round(cost, 10)}
        try:
            self.store.log_usage(job_id, record)
        except FileNotFoundError:
            # Synthetic stages such as idea-flow have no job folder; the shared
            # cost ledger below is still the source of truth.
            pass
        except Exception as exc:
            print(f"WARNING: usage logging failed for stage={stage}: {sanitize_error(str(exc))}", flush=True)
        try:
            self.ledger.append({**record, "job_id": job_id})
        except Exception as exc:
            print(f"WARNING: cost logging failed: {sanitize_error(str(exc))}", flush=True)

    def _safe_log(self, job_id: str, stage: str, result: LLMResult, started: float) -> None:
        try:
            self._log(job_id, stage, result, started)
        except Exception as exc:
            print(f"WARNING: usage logging failed for stage={stage}: {sanitize_error(str(exc))}", flush=True)

    @staticmethod
    def _is_quota_error(error: BaseException | str) -> bool:
        text = str(error).lower()
        return any(marker in text for marker in ("429", "quota", "resource_exhausted", "rate limit", "too many requests", "404", "not_found", "not found", "model not found"))

    @staticmethod
    def _is_invalid_argument_error(error: BaseException | str) -> bool:
        text = str(error).lower()
        return "400" in text and ("invalid_argument" in text or "invalid argument" in text)

    def generate(self, job_id: str, stage: str, prompt: str, grounded: bool = False,
                 json_mode: bool = False, response_schema: Any = None, max_output_tokens: int | None = None,
                 thinking_budget: int | None = None, retry_empty: bool = False,
                 timeout_seconds: float | None = None, job_type: str | None = None,
                 model: str | None = None, video_url: str | None = None,
                 reasoning_max_tokens: int | None = None, max_attempts: int | None = None,
                 allow_fallback: bool = True) -> LLMResult:
        retry = self.config.get("retry", {})
        primary_model = self.resolve_model(job_type, model)
        if isinstance(self.provider, StubProvider):
            primary_model = "stub"
        fallback_model = self._fallback_model(primary_model) if allow_fallback else None
        budget = max_output_tokens
        primary_attempts = (max(1, int(max_attempts)) if max_attempts
                            else min(2 if retry_empty else int(retry.get("max_attempts", 3)), 2 if retry_empty else 99))
        started = time.monotonic()
        last_error: Exception | None = None
        last_payload: dict[str, Any] = {}
        last_route = "unknown"
        last_model = primary_model
        last_attempt = 0
        fallback_used = False
        abort_routing = False
        models_to_try = [primary_model]
        if fallback_model:
            models_to_try.append(fallback_model)
        for model_index, requested_model in enumerate(models_to_try):
            max_attempts = 1 if model_index else primary_attempts
            for attempt in range(1, max_attempts + 1):
                route = "unknown"
                try:
                    self.counter.increment(requested_model)
                    call_provider: Provider = self.provider
                    route = "stub" if isinstance(call_provider, StubProvider) else "ai-studio"
                    if not isinstance(self.provider, StubProvider) and (requested_model.startswith("deepseek/") or requested_model.startswith("openai/") or (requested_model.startswith("google/") and model_index > 0)):
                        if self._openrouter is None:
                            self._openrouter = OpenRouterProvider(self.config)
                        call_provider = self._openrouter
                        route = "openrouter"
                    call_model = requested_model.split("/", 1)[1] if route == "ai-studio" and requested_model.startswith("google/") else requested_model
                    if hasattr(call_provider, "generate"):
                        payload = call_provider.generate(prompt, model=call_model, grounded=grounded, json_mode=json_mode,
                                                         response_schema=response_schema, max_output_tokens=budget,
                                                         thinking_budget=thinking_budget, timeout_seconds=timeout_seconds,
                                                         video_url=video_url,
                                                         reasoning_max_tokens=reasoning_max_tokens)
                    else:
                        payload = {"text": ""}
                    text = payload.get("text", "")
                    finish_reason = str(payload.get("finish_reason") or "")
                    provider_name = "stub" if isinstance(call_provider, StubProvider) else ("openrouter" if route == "openrouter" else self.config.get("provider", "gemini"))
                    payload_usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {
                        "prompt_tokens": int(payload.get("input_tokens", 0) or 0),
                        "completion_tokens": int(payload.get("output_tokens", 0) or 0),
                        "reasoning_tokens": int(payload.get("reasoning_tokens", 0) or 0),
                    }
                    if "MAX_TOKENS" in finish_reason:
                        if attempt < max_attempts:
                            # A truncated call may already be billed. Record its
                            # diagnostics before the budget-doubling retry.
                            truncated = LLMResult(
                                text="", input_tokens=int(payload.get("input_tokens", 0) or 0),
                                output_tokens=int(payload.get("output_tokens", 0) or 0),
                                attempts=attempt, provider=provider_name, model=requested_model,
                                finish_reason=payload.get("finish_reason"),
                                thoughts_tokens=int(payload.get("thoughts_tokens", 0) or 0),
                                error_type="IncompleteResponse",
                                error_message="MAX_TOKENS after doubled output budget",
                                requested_model=primary_model, fallback_used=fallback_used,
                                route=route, cost_usd=float(payload.get("cost_usd") or 0),
                                cost_source="api" if payload.get("cost_usd") is not None else "estimate",
                                role=job_type or stage,
                                reasoning_tokens=int(payload.get("reasoning_tokens", 0) or 0),
                                native_finish_reason=payload.get("native_finish_reason"),
                                usage=payload_usage,
                            )
                            self._safe_log(job_id, stage, truncated, started)
                            budget = (budget or 8192) * 2
                            time.sleep(float(retry.get("backoff_seconds", 0.5)))
                            continue
                        error = RuntimeError(
                            "IncompleteResponse: MAX_TOKENS (output limit reached)"
                            if max_attempts <= 1 else
                            "IncompleteResponse: MAX_TOKENS after doubled output budget"
                        )
                        error.partial_text = text
                        error.payload = payload
                        raise error
                    error_type = payload.get("error_type")
                    error_message = sanitize_error(payload.get("error_message", "")) if payload.get("error_message") else None
                    if error_type and self._is_invalid_argument_error(f"{error_type} {error_message or ''}"):
                        raise RuntimeError(f"{error_type}: {error_message or 'invalid argument'}")
                    if error_type and self._is_quota_error(f"{error_type} {error_message or ''}"):
                        raise RuntimeError(f"{error_type}: {error_message or 'quota exhausted'}")
                    if not text:
                        error_type = error_type or "EmptyResponse"
                        error_message = error_message or "Provider returned no text"
                        diagnostics = dict(payload)
                        diagnostics["error_type"] = error_type
                        diagnostics["error_message"] = error_message
                        empty_message = f"{error_type}: {error_message}{_diagnostic_suffix(diagnostics)}"
                        if route == "openrouter":
                            reported_cost = payload.get("cost_usd")
                            try:
                                zero_cost = reported_cost is not None and float(reported_cost) == 0.0
                            except (TypeError, ValueError):
                                zero_cost = False
                            # Retry an empty OpenRouter call once only when it is
                            # explicitly free and the caller opted in to empty retries.
                            empty_error: Exception = OpenRouterError(
                                empty_message, billed=not (retry_empty and zero_cost)
                            )
                        else:
                            empty_error = RuntimeError(empty_message)
                        empty_error.payload = diagnostics
                        raise empty_error
                    result = LLMResult(text, payload.get("input_tokens", 0), payload.get("output_tokens", 0),
                        attempt, provider_name, requested_model, payload.get("sources", []), bool(payload.get("grounding_used")),
                        payload.get("grounding_error"), payload.get("finish_reason"), payload.get("thoughts_tokens", 0),
                        payload.get("prompt_feedback"), error_type, error_message, primary_model, fallback_used,
                        route, float(payload.get("cost_usd") or 0), "api" if payload.get("cost_usd") is not None else "estimate", job_type or stage)
                    result.reasoning_tokens = int(payload.get("reasoning_tokens", 0) or 0)
                    result.native_finish_reason = payload.get("native_finish_reason")
                    result.usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {
                        "prompt_tokens": result.input_tokens, "completion_tokens": result.output_tokens,
                        "total_tokens": result.input_tokens + result.output_tokens,
                        "reasoning_tokens": result.reasoning_tokens,
                    }
                    self._safe_log(job_id, stage, result, started)
                    return result
                except Exception as exc:
                    last_error = exc
                    last_route = route
                    last_model = requested_model
                    last_attempt = attempt
                    raw_payload = getattr(exc, "payload", None)
                    last_payload = raw_payload if isinstance(raw_payload, dict) else {}
                    diagnostics = _call_diagnostics(last_payload, model=requested_model, route=route,
                                                    attempts=attempt, error=exc)
                    failed = LLMResult(
                        text="", input_tokens=diagnostics["input_tokens"],
                        output_tokens=diagnostics["output_tokens"], attempts=attempt,
                        provider=self.config.get("provider", "stub"), model=requested_model,
                        finish_reason=diagnostics["finish_reason"],
                        thoughts_tokens=diagnostics["thoughts_tokens"],
                        error_type=diagnostics["error_type"],
                        error_message=diagnostics["error_message"],
                        requested_model=primary_model, fallback_used=fallback_used,
                        route=route, cost_usd=diagnostics["cost_usd"],
                        cost_source="api" if last_payload.get("cost_usd") is not None else "estimate",
                        role=job_type or stage,
                        reasoning_tokens=diagnostics["reasoning_tokens"],
                        native_finish_reason=diagnostics["native_finish_reason"],
                        usage=diagnostics["usage"],
                    )
                    self._safe_log(job_id, stage, failed, started)
                    if isinstance(exc, OpenRouterError) and exc.billed:
                        abort_routing = True
                        break
                    if self._is_quota_error(exc):
                        if model_index == 0 and fallback_model:
                            fallback_used = True
                            break
                        raise RuntimeError(explain_provider_error(str(exc))) from exc
                    if self._is_invalid_argument_error(exc):
                        abort_routing = True
                        break
                    if attempt < max_attempts:
                        budget = (budget or 8192) * 2
                        time.sleep(float(retry.get("backoff_seconds", 0.5)) * attempt)
                    else:
                        abort_routing = True
            if abort_routing:
                break
            if fallback_used and model_index == 0:
                continue
        message = (f"LLM provider failed after quota fallback: " if fallback_used else f"LLM provider failed after {primary_attempts} attempts: ")
        failure = RuntimeError(message + (explain_provider_error(str(last_error)) if last_error else "unknown provider error"))
        failure.partial_text = getattr(last_error, "partial_text", "")
        failure.diagnostics = _call_diagnostics(last_payload, model=last_model, route=last_route,
                                                attempts=last_attempt, error=last_error)
        raise failure from last_error
