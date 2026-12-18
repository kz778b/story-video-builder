from pathlib import Path

import pytest

from app.jobs import JobStore
from app.llm import LLM
from app.quota import DailyModelCounter


class RoutingProvider:
    def __init__(self, failures=()):
        self.failures = list(failures)
        self.calls = []

    def generate(self, prompt, **kwargs):
        self.calls.append(kwargs["model"])
        if self.failures:
            failure = self.failures.pop(0)
            if failure:
                raise RuntimeError(failure)
        return {"text": "ok", "finish_reason": "STOP", "sources": [], "grounding_used": False}


def config(tmp_path, models=True):
    value = {"stub_mode": False, "provider": "fake", "model": "legacy-model", "retry": {"max_attempts": 1}, "quota_counter_path": tmp_path / "counts.json"}
    if models:
        value["models"] = {"bulk": "bulk-model", "quality": "quality-model", "prompts": "prompt-model"}
    return value


def test_absent_routing_config_keeps_single_model(tmp_path):
    provider = RoutingProvider()
    result = LLM(JobStore(tmp_path), config=config(tmp_path, models=False), provider=provider).generate("job", "stage", "prompt")
    assert result.model == "legacy-model"
    assert provider.calls == ["legacy-model"]


def test_quota_falls_back_once_and_records_metadata(tmp_path):
    provider = RoutingProvider(["HTTP 429 quota exceeded", None])
    result = LLM(JobStore(tmp_path), config=config(tmp_path), provider=provider).generate("job", "stage", "prompt", job_type="bulk")
    assert provider.calls == ["bulk-model", "quality-model"]
    assert result.model == "quality-model"
    assert result.requested_model == "bulk-model"
    assert result.fallback_used is True


def test_model_not_found_falls_back_once(tmp_path):
    provider = RoutingProvider(["404 NOT_FOUND: model retired", None])
    result = LLM(JobStore(tmp_path), config=config(tmp_path), provider=provider).generate("job", "stage", "prompt", job_type="bulk")
    assert provider.calls == ["bulk-model", "quality-model"]
    assert result.model == "quality-model"
    assert result.fallback_used is True


def test_invalid_argument_is_not_retried(tmp_path):
    provider = RoutingProvider(["400 INVALID_ARGUMENT: grounding cannot use structured output"])
    with pytest.raises(RuntimeError):
        LLM(JobStore(tmp_path), config={**config(tmp_path), "retry": {"max_attempts": 3}}, provider=provider).generate("job", "stage", "prompt", job_type="bulk")
    assert provider.calls == ["bulk-model"]


def test_non_quota_error_does_not_switch_models(tmp_path):
    provider = RoutingProvider(["invalid request", "invalid request", "invalid request"])
    with pytest.raises(RuntimeError):
        LLM(JobStore(tmp_path), config=config(tmp_path), provider=provider).generate("job", "stage", "prompt", job_type="bulk")
    assert provider.calls == ["bulk-model"]


def test_daily_counter_is_shared_across_instances(tmp_path: Path):
    path = tmp_path / 'counts.json'
    first = DailyModelCounter(path)
    second = DailyModelCounter(path)
    assert first.increment('model') == {'model': 1}
    assert second.increment('model') == {'model': 2}



    current = ["2026-12-16"]
    counter = DailyModelCounter(tmp_path / "counts.json", today=lambda: current[0])
    assert counter.increment("bulk-model") == {"bulk-model": 1}
    assert counter.increment("quality-model") == {"bulk-model": 1, "quality-model": 1}
    current[0] = "2026-12-17"
    assert counter.increment("bulk-model") == {"bulk-model": 1}
    assert counter.snapshot() == {"date": "2026-12-17", "models": {"bulk-model": 1}, "estimate": True}
