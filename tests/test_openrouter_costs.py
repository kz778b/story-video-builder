import io
import json
from datetime import datetime, timezone

import pytest

from app.costs import CostLedger, calculate_cost
from app.jobs import JobStore
from app.llm import LLM
from app.model_router import OpenRouterClient


class Response:
    status = 200
    def __init__(self, value):
        self.value = value
    def read(self):
        return json.dumps(self.value).encode()
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return None


def test_openrouter_user_not_found_is_plain_error():
    from app.model_router import OpenRouterError, explain_openrouter_error
    assert 'OpenRouter' in explain_openrouter_error('User not found.')
    assert 'User not found' not in explain_openrouter_error('User not found.')



    seen = {}
    def opener(request, timeout):
        seen["body"] = json.loads(request.data)
        return Response({"choices": [{"message": {"content": "မင်္ဂလာပါ"}, "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": 12, "completion_tokens": 7}, "cost": 0.000123})
    result = OpenRouterClient("not-a-real-test-key", opener=opener).generate("prompt", model="openai/gpt-6.1-terra")
    assert result["text"] == "မင်္ဂလာပါ"
    assert result["input_tokens"] == 12 and result["output_tokens"] == 7
    assert result["cost_usd"] == 0.000123
    assert seen["body"]["model"] == "openai/gpt-6.1-terra"


def test_gemini_quota_falls_back_to_openrouter_and_logs_route(tmp_path, monkeypatch):
    class Gemini:
        def generate(self, prompt, **kwargs):
            raise RuntimeError("429 quota exceeded")
    class OpenRouter:
        def __init__(self, config):
            pass
        def generate(self, prompt, **kwargs):
            return {"text": "ok", "input_tokens": 10, "output_tokens": 4, "cost_usd": 0.02, "finish_reason": "stop"}
    monkeypatch.setattr("app.llm.OpenRouterProvider", OpenRouter)
    config = {"stub_mode": False, "provider": "gemini", "model": "gemini-3.8-flash",
              "gemini_api_key": "test", "openrouter_api_key": "test", "retry": {"max_attempts": 1},
              "roles": {"draft": "google/gemini-3.8-flash"}, "cost_usage_path": tmp_path / "costs.jsonl",
              "quota_counter_path": tmp_path / "counts.json", "openrouter": {"prices": {}}}
    store = JobStore(tmp_path / "jobs")
    job_id = store.create({})["id"]
    result = LLM(store, config=config, provider=Gemini()).generate(job_id, "script", "p", job_type="draft")
    assert result.route == "openrouter"
    assert result.fallback_used is True
    records = (tmp_path / "costs.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(records[-1])["route"] == "openrouter"


def test_openrouter_provider_max_price_uses_prompt_and_completion_caps():
    seen = {}

    def opener(request, timeout):
        seen["body"] = json.loads(request.data)
        return Response({"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})

    OpenRouterClient("test-key", opener=opener).generate(
        "prompt", model="deepseek/deepseek-v4.1-flash-1214",
        provider={"order": [], "allow_fallbacks": True, "max_price": {"prompt": 0.04, "completion": 0.55}},
    )
    assert seen["body"]["provider"]["max_price"] == {"prompt": 0.04, "completion": 0.55}


def test_champions_ui_clears_errors_when_new_round_starts():
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app" / "static" / "champions.js").read_text(encoding="utf-8")
    assert "startingRound = true" in source
    assert "if (startingRound || progress.running) messageEl.textContent = '';" in source


def test_missing_openrouter_key_is_plain_burmese_error(tmp_path):
    config = {"stub_mode": False, "provider": "fake", "model": "x", "retry": {"max_attempts": 1},
              "quota_counter_path": tmp_path / "counts.json"}
    class Provider:
        def generate(self, prompt, **kwargs):
            return {"text": "unused"}
    try:
        LLM(JobStore(tmp_path / "jobs"), config=config, provider=Provider()).generate("j", "stage", "p", model="deepseek/deepseek-v4.1-flash-1214")
    except RuntimeError as exc:
        assert "OPENROUTER_API_KEY" in str(exc)
    else:
        raise AssertionError("missing key should fail")

    assert calculate_cost(1000, 500, {"prompt": 0.000001, "completion": 0.000002}) == 0.002
    ledger = CostLedger(tmp_path / "costs.jsonl")
    ledger.append({"timestamp": "2026-12-18T10:00:00+00:00", "role": "draft", "cost_usd": 0.25})
    ledger.append({"timestamp": "2026-12-18T11:00:00+00:00", "role": "critique", "cost_usd": 0.75})
    ledger.append({"timestamp": "2026-12-01T11:00:00+00:00", "role": "draft", "cost_usd": 2.0})
    summary = ledger.summary(datetime(2026, 12, 18, tzinfo=timezone.utc))
    assert summary["today_usd"] == 1.0
    assert summary["month_usd"] == 3.0
    assert summary["by_role_usd"] == {"critique": 0.75, "draft": 2.25}


def test_openrouter_structured_reasoning_request_and_usage_details():
    seen = {}

    def opener(request, timeout):
        seen["body"] = json.loads(request.data)
        return Response({
            "choices": [{"message": {"content": ""}, "finish_reason": "length",
                         "native_finish_reason": "length"}],
            "usage": {"prompt_tokens": 12000, "completion_tokens": 8192, "total_tokens": 20192,
                      "completion_tokens_details": {"reasoning_tokens": 8192}},
            "cost": 0.0,
        })

    result = OpenRouterClient("test-key", opener=opener).generate(
        "prompt", model="deepseek/deepseek-v4.1-flash-1214", max_output_tokens=8192,
        reasoning_effort="low", exclude_reasoning=True,
    )
    assert seen["body"]["max_tokens"] == 8192
    assert seen["body"]["reasoning"] == {"effort": "low", "exclude": True}
    assert result["text"] == ""
    assert result["finish_reason"] == "length"
    assert result["native_finish_reason"] == "length"
    assert result["input_tokens"] == 12000
    assert result["output_tokens"] == 8192
    assert result["reasoning_tokens"] == 8192
    assert result["usage"] == {"prompt_tokens": 12000, "completion_tokens": 8192,
                               "total_tokens": 20192, "reasoning_tokens": 8192}
    assert result["cost_usd"] == 0.0


def test_llm_retries_empty_openrouter_once_and_logs_usage_diagnostics(tmp_path, monkeypatch):
    calls = []

    class EmptyOpenRouter:
        def __init__(self, config):
            pass

        def generate(self, prompt, **kwargs):
            calls.append(kwargs)
            return {"text": "", "input_tokens": 12000, "output_tokens": 8192,
                    "reasoning_tokens": 8192, "finish_reason": "length",
                    "native_finish_reason": "length", "cost_usd": 0.0,
                    "usage": {"prompt_tokens": 12000, "completion_tokens": 8192,
                              "total_tokens": 20192, "reasoning_tokens": 8192}}

    class Gemini:
        def generate(self, prompt, **kwargs):
            raise AssertionError("gemini should not be used for the deepseek role")

    monkeypatch.setattr("app.llm.OpenRouterProvider", EmptyOpenRouter)
    config = {
        "stub_mode": False, "provider": "gemini", "model": "gemini-3.8-flash",
        "gemini_api_key": "test", "openrouter_api_key": "test",
        "retry": {"max_attempts": 1},
        "roles": {"research": "deepseek/deepseek-v4.1-flash-1214",
                  "outline": "deepseek/deepseek-v4.1-flash-1214"},
        "cost_usage_path": tmp_path / "costs.jsonl",
        "quota_counter_path": tmp_path / "counts.json",
        "openrouter": {"prices": {}},
    }
    store = JobStore(tmp_path / "jobs")
    job_id = store.create({})["id"]

    with pytest.raises(RuntimeError) as error:
        LLM(store, config=config, provider=Gemini()).generate(
            job_id, "research_pack", "p", job_type="research", retry_empty=True,
            max_output_tokens=8192, reasoning_effort="low", exclude_reasoning=True,
        )

    assert len(calls) == 2
    assert calls[0]["max_output_tokens"] == 8192
    assert calls[1]["max_output_tokens"] == 16384
    assert calls[0]["reasoning_effort"] == "low"
    assert calls[0]["exclude_reasoning"] is True
    assert calls[1]["reasoning_effort"] == "low"
    assert calls[1]["exclude_reasoning"] is True
    assert "finish_reason=length" in str(error.value)
    assert "reasoning_tokens=8192" in str(error.value)
    diagnostics = getattr(error.value, "diagnostics", {})
    assert diagnostics["finish_reason"] == "length"
    assert diagnostics["native_finish_reason"] == "length"
    assert diagnostics["reasoning_tokens"] == 8192
    assert diagnostics["output_tokens"] == 8192
    assert diagnostics["usage"]["completion_tokens"] == 8192
    assert diagnostics["error_type"] == "EmptyResponse"

    records = [json.loads(line) for line in
               (tmp_path / "costs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(records) == 2
    assert all(record["error_type"] == "EmptyResponse" for record in records)
    assert all(record["finish_reason"] == "length" for record in records)
    assert all(record["reasoning_tokens"] == 8192 for record in records)
    assert all(record["usage"]["reasoning_tokens"] == 8192 for record in records)
    assert all(record["cost_usd"] == 0.0 for record in records)
    assert all(record["role"] == "research" for record in records)


@pytest.mark.parametrize("reported_cost", [0.01, None])
def test_llm_does_not_retry_empty_openrouter_without_explicit_zero_cost(
        tmp_path, monkeypatch, reported_cost):
    calls = []

    class EmptyOpenRouter:
        def __init__(self, config):
            pass

        def generate(self, prompt, **kwargs):
            calls.append(kwargs)
            return {"text": "", "input_tokens": 12000, "output_tokens": 8192,
                    "reasoning_tokens": 8192, "finish_reason": "length",
                    "native_finish_reason": "length", "cost_usd": reported_cost}

    class Gemini:
        def generate(self, prompt, **kwargs):
            raise AssertionError("gemini should not be used for the deepseek role")

    monkeypatch.setattr("app.llm.OpenRouterProvider", EmptyOpenRouter)
    config = {
        "stub_mode": False, "provider": "gemini", "model": "gemini-3.8-flash",
        "gemini_api_key": "test", "openrouter_api_key": "test",
        "retry": {"max_attempts": 1},
        "roles": {"research": "deepseek/deepseek-v4.1-flash-1214",
                  "outline": "deepseek/deepseek-v4.1-flash-1214"},
        "cost_usage_path": tmp_path / "costs.jsonl",
        "quota_counter_path": tmp_path / "counts.json",
        "openrouter": {"prices": {}},
    }
    store = JobStore(tmp_path / "jobs")
    job_id = store.create({})["id"]

    with pytest.raises(RuntimeError) as error:
        LLM(store, config=config, provider=Gemini()).generate(
            job_id, "research_pack", "p", job_type="research", retry_empty=True,
            max_output_tokens=8192, reasoning_effort="low", exclude_reasoning=True,
        )

    assert len(calls) == 1
    assert getattr(error.value, "diagnostics", {})["error_type"] == "EmptyResponse"
    records = [json.loads(line) for line in
               (tmp_path / "costs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(records) == 1
    assert records[0]["error_type"] == "EmptyResponse"
    assert records[0]["reasoning_tokens"] == 8192
