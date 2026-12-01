from dataclasses import dataclass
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

class Provider(Protocol):
    def generate(self, prompt: str) -> tuple[str, int, int]: ...

class StubProvider:
    def generate(self, prompt: str) -> tuple[str, int, int]:
        return "Stub response; no external model call was made.", 0, 0

class GeminiProvider:
    def __init__(self, model: str, api_key: str, timeout_seconds: float):
        from google import genai
        self.client = genai.Client(api_key=api_key, http_options={"timeout": int(timeout_seconds * 1000)})
        self.model = model

    def generate(self, prompt: str) -> tuple[str, int, int]:
        response = self.client.models.generate_content(model=self.model, contents=prompt)
        usage = getattr(response, "usage_metadata", None)
        return (
            getattr(response, "text", "") or "",
            int(getattr(usage, "prompt_token_count", 0) or 0),
            int(getattr(usage, "candidates_token_count", 0) or 0),
        )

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

    def generate(self, job_id: str, stage: str, prompt: str) -> LLMResult:
        retry = self.config.get("retry", {})
        max_attempts = int(retry.get("max_attempts", 3))
        started = time.monotonic()
        last_error: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                text, input_tokens, output_tokens = self.provider.generate(prompt)
                provider_name = self.config.get("provider", "stub") if not isinstance(self.provider, StubProvider) else "stub"
                model = self.config.get("model", "stub") if provider_name != "stub" else "stub"
                result = LLMResult(text, input_tokens, output_tokens, attempt, provider_name, model)
                input_rate = float(self.config.get("cost_per_million_input_tokens", 0))
                output_rate = float(self.config.get("cost_per_million_output_tokens", 0))
                self.store.log_usage(job_id, {"stage": stage, "provider": result.provider, "model": result.model,
                    "attempts": attempt, "elapsed_seconds": round(time.monotonic() - started, 3),
                    "input_tokens": input_tokens, "output_tokens": output_tokens,
                    "estimated_cost": input_tokens / 1_000_000 * input_rate + output_tokens / 1_000_000 * output_rate})
                return result
            except Exception as exc:
                last_error = exc
                if attempt < max_attempts:
                    time.sleep(float(retry.get("backoff_seconds", 0.5)) * attempt)
        raise RuntimeError(f"LLM provider failed after {max_attempts} attempts") from last_error
