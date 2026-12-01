from dataclasses import dataclass, field
from typing import Any, Protocol
import time

from .jobs import JobStore
from .settings import settings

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

class Provider(Protocol):
    def generate(self, prompt: str) -> tuple[str, int, int]: ...

class StubProvider:
    def generate(self, prompt: str) -> tuple[str, int, int]:
        return "Stub response; no external model call was made.", 0, 0

    def generate_with_grounding(self, prompt: str) -> dict[str, Any]:
        return {"text": self.generate(prompt)[0], "input_tokens": 0, "output_tokens": 0,
                "sources": [], "grounding_available": False,
                "grounding_error": "stub_mode is enabled; Google Search grounding was not used."}

class GeminiProvider:
    def __init__(self, model: str, api_key: str, timeout_seconds: float):
        from google import genai
        self.client = genai.Client(api_key=api_key, http_options={"timeout": int(timeout_seconds * 1000)})
        self.model = model

    @staticmethod
    def _usage(response: Any) -> tuple[int, int]:
        usage = getattr(response, "usage_metadata", None)
        return (int(getattr(usage, "prompt_token_count", 0) or 0),
                int(getattr(usage, "candidates_token_count", 0) or 0))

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

    def generate(self, prompt: str) -> tuple[str, int, int]:
        response = self.client.models.generate_content(model=self.model, contents=prompt)
        input_tokens, output_tokens = self._usage(response)
        return getattr(response, "text", "") or "", input_tokens, output_tokens

    def generate_with_grounding(self, prompt: str) -> dict[str, Any]:
        from google.genai import types
        try:
            response = self.client.models.generate_content(
                model=self.model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    tools=[types.Tool(google_search=types.GoogleSearch())]
                ),
            )
            sources = self._sources(response)
            return {"text": getattr(response, "text", "") or "",
                    "input_tokens": input_tokens, "output_tokens": output_tokens,
                    "sources": sources, "grounding_available": bool(sources),
                    "grounding_error": None if sources else "no_grounding_chunks"}
        except Exception as grounding_error:
            # Some keys/models do not support the Google Search tool. Retry the
            # same prompt without grounding rather than failing the whole job.
            text, input_tokens, output_tokens = self.generate(prompt)
            return {"text": text, "input_tokens": input_tokens, "output_tokens": output_tokens,
                    "sources": [], "grounding_available": False,
                    "grounding_error": type(grounding_error).__name__}

def provider_from_config(config: dict[str, Any]) -> Provider:
    if config.get("stub_mode", True):
        return StubProvider()
    if config.get("provider") == "gemini":
        key = config.get("gemini_api_key")
        if not key:
            raise RuntimeError("GEMINI_API_KEY is required when stub_mode is false")
        return GeminiProvider(config["model"], key, float(config.get("timeout_seconds", 60)))
    raise RuntimeError(f"Unsupported LLM provider: {config.get('provider')}")

class LLM:
    def __init__(self, store: JobStore, config: dict[str, Any] | None = None, provider: Provider | None = None):
        self.store, self.config = store, config or settings()
        self.provider = provider or provider_from_config(self.config)

    def _log(self, job_id: str, stage: str, result: LLMResult, started: float) -> None:
        input_rate = float(self.config.get("cost_per_million_input_tokens", 0))
        output_rate = float(self.config.get("cost_per_million_output_tokens", 0))
        self.store.log_usage(job_id, {"stage": stage, "provider": result.provider, "model": result.model,
            "attempts": result.attempts, "elapsed_seconds": round(time.monotonic() - started, 3),
            "input_tokens": result.input_tokens, "output_tokens": result.output_tokens,
            "grounding_available": result.grounding_available,
            "source_count": len(result.sources),
            "estimated_cost": result.input_tokens / 1_000_000 * input_rate + result.output_tokens / 1_000_000 * output_rate})

    def generate(self, job_id: str, stage: str, prompt: str, grounded: bool = False) -> LLMResult:
        retry = self.config.get("retry", {})
        max_attempts = int(retry.get("max_attempts", 3))
        started = time.monotonic()
        last_error: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                if grounded and hasattr(self.provider, "generate_with_grounding"):
                    payload = self.provider.generate_with_grounding(prompt)  # type: ignore[attr-defined]
                    text, input_tokens, output_tokens = payload["text"], payload["input_tokens"], payload["output_tokens"]
                    sources = payload.get("sources", [])
                    grounding_available = bool(payload.get("grounding_available", False))
                    grounding_error = payload.get("grounding_error")
                else:
                    text, input_tokens, output_tokens = self.provider.generate(prompt)
                    sources, grounding_available, grounding_error = [], False, None
                provider_name = self.config.get("provider", "stub") if not isinstance(self.provider, StubProvider) else "stub"
                model = self.config.get("model", "stub") if provider_name != "stub" else "stub"
                result = LLMResult(text, input_tokens, output_tokens, attempt, provider_name, model,
                                   sources, grounding_available, grounding_error)
                self._log(job_id, stage, result, started)
                return result
            except Exception as exc:
                last_error = exc
                if attempt < max_attempts:
                    time.sleep(float(retry.get("backoff_seconds", 0.5)) * attempt)
        raise RuntimeError(f"LLM provider failed after {max_attempts} attempts") from last_error
