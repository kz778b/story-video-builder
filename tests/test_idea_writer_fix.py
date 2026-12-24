"""Offline regression tests for the Writer script hang (no live Gemini calls)."""
import json
import threading
import time
from types import SimpleNamespace

import pytest

from app import idea_flow
from app.jobs import JobStore
from app.llm import GeminiProvider, LLM
from app.voice_examples import BOOKISH_BAN_LIST, VOICE_EXAMPLES
from app.voice_rules import VOICE_RULES


def _config(tmp_path):
    return {
        "stub_mode": False,
        "provider": "gemini",
        "model": "gemini-3.8-flash",
        "gemini_api_key": "test",
        "retry": {"max_attempts": 3, "backoff_seconds": 0},
        "models": {"bulk": "gemini-3.5-flash-lite", "quality": "gemini-3.8-flash"},
        "cost_usage_path": tmp_path / "costs.jsonl",
        "quota_counter_path": tmp_path / "counts.json",
        "openrouter": {"prices": {}},
        "script_thinking_budget": 512,
    }


def test_write_script_passes_single_attempt_budget_thinking_and_no_fallback(tmp_path, monkeypatch):
    bank = tmp_path / "bank"
    transcripts = bank / "transcripts"
    transcripts.mkdir(parents=True)
    index_path = bank / "index.json"
    index_path.write_text(json.dumps({
        "videos": {"v1": {"title": "Source", "transcript": "transcripts/v1.txt"}}
    }), encoding="utf-8")
    (transcripts / "v1.txt").write_text("Concrete source facts for the script.", encoding="utf-8")
    monkeypatch.setattr(idea_flow, "INDEX_PATH", index_path)
    monkeypatch.setattr(idea_flow, "TRANSCRIPTS_DIR", transcripts)

    captured = {}

    class FakeLLM:
        def generate(self, *args, **kwargs):
            captured.update({"args": args, "kwargs": kwargs})
            return SimpleNamespace(text=" Burmese script " * 300)

    monkeypatch.setattr(idea_flow, "_llm", lambda: FakeLLM())
    result = idea_flow.write_script({
        "title": "Test", "outline": "Outline", "sources": [{"video_id": "v1"}],
    })
    assert result["char_count"] > 2000
    kwargs = captured["kwargs"]
    assert captured["args"][:2] == ("idea-flow", "idea-script")
    assert kwargs["max_output_tokens"] == 24000
    assert kwargs["timeout_seconds"] == 300
    assert kwargs["thinking_budget"] == 512
    assert kwargs["max_attempts"] == 1
    assert kwargs["allow_fallback"] is False
    prompt = captured["args"][2]
    assert VOICE_RULES in prompt
    for example in VOICE_EXAMPLES:
        assert example["text"] in prompt
    for word, replacement in BOOKISH_BAN_LIST:
        assert word in prompt and replacement in prompt
    assert "BANNED" in prompt
    assert "do NOT pad or expand" in prompt
    assert "imitate the speaking voice" in prompt
    assert "never copy their topics" in prompt
    assert "4-5 layers in exact order" in prompt
    assert "exactly one" in prompt and "genuine surprise" in prompt
    assert "source fact named for that layer" in prompt
    assert "Do not skip, merge, reorder, or repeat layers" in prompt


def test_create_ideas_prompt_requires_layers_with_surprise_and_source_fact(tmp_path, monkeypatch):
    bank = tmp_path / "bank"
    transcripts = bank / "transcripts"
    transcripts.mkdir(parents=True)
    index_path = bank / "index.json"
    index_path.write_text(json.dumps({
        "videos": {
            "v1": {"title": "Source One", "channel": "Ch", "transcript": "transcripts/v1.txt"},
            "v2": {"title": "Source Two", "channel": "Ch", "transcript": "transcripts/v2.txt"},
            "v3": {"title": "Source Three", "channel": "Ch", "transcript": "transcripts/v3.txt"},
        }
    }), encoding="utf-8")
    (transcripts / "v1.txt").write_text("FACT ONE " * 100, encoding="utf-8")
    (transcripts / "v2.txt").write_text("FACT TWO " * 100, encoding="utf-8")
    (transcripts / "v3.txt").write_text("FACT THREE " * 100, encoding="utf-8")
    monkeypatch.setattr(idea_flow, "INDEX_PATH", index_path)
    monkeypatch.setattr(idea_flow, "TRANSCRIPTS_DIR", transcripts)

    prompts = []

    class FakeLLM:
        def generate(self, job_id, stage, prompt, **kwargs):
            prompts.append((stage, prompt, kwargs))
            if stage == "idea-pick":
                return SimpleNamespace(text=json.dumps({"video_ids": ["v1", "v2", "v3"], "reason": "ok"}))
            return SimpleNamespace(text=json.dumps({
                "ideas": [{"title": "Idea", "outline": "4 layers", "feeling": "f",
                           "mechanism": "m", "changed_view": "c"}],
                "sources_used": [],
            }, ensure_ascii=False))

    monkeypatch.setattr(idea_flow, "_llm", lambda: FakeLLM())
    result = idea_flow.create_ideas("", True)
    assert result["ideas"][0]["title"] == "Idea"
    assert len(result["sources_used"]) == 2
    assert [item["video_id"] for item in result["sources_used"]] == ["v1", "v2"]
    pick_prompt = next(prompt for stage, prompt, _ in prompts if stage == "idea-pick")
    assert "Pick the 2 best transcripts" in pick_prompt
    idea_prompt = next(prompt for stage, prompt, _ in prompts if stage == "idea-create")
    assert "FACT ONE" in idea_prompt and "FACT TWO" in idea_prompt
    assert "FACT THREE" not in idea_prompt
    assert "4-5 layers in order" in idea_prompt
    assert "exactly ONE genuine surprise" in idea_prompt
    assert "which source fact" in idea_prompt
    assert "သုံးတဲ့ source fact:" in idea_prompt
    assert "Do not add filler layers or repeat the same surprise" in idea_prompt


def test_transcript_cap_raised_to_30000_and_write_script_uses_only_two_sources(tmp_path, monkeypatch):
    bank = tmp_path / "bank"
    transcripts = bank / "transcripts"
    transcripts.mkdir(parents=True)
    index_path = bank / "index.json"
    index_path.write_text(json.dumps({
        "videos": {
            "v1": {"title": "One", "transcript": "transcripts/v1.txt"},
            "v2": {"title": "Two", "transcript": "transcripts/v2.txt"},
            "v3": {"title": "Three", "transcript": "transcripts/v3.txt"},
        }
    }), encoding="utf-8")
    (transcripts / "v1.txt").write_text("A" * 35000, encoding="utf-8")
    (transcripts / "v2.txt").write_text("B" * 100, encoding="utf-8")
    (transcripts / "v3.txt").write_text("C" * 100, encoding="utf-8")
    monkeypatch.setattr(idea_flow, "INDEX_PATH", index_path)
    monkeypatch.setattr(idea_flow, "TRANSCRIPTS_DIR", transcripts)
    assert len(idea_flow._transcript_text({"transcript": "transcripts/v1.txt"})) == 30000

    captured = {}

    class FakeLLM:
        def generate(self, *args, **kwargs):
            captured["prompt"] = args[2]
            return SimpleNamespace(text=" Burmese script " * 300)

    monkeypatch.setattr(idea_flow, "_llm", lambda: FakeLLM())
    idea_flow.write_script({
        "title": "Test", "outline": "Outline",
        "sources": [{"video_id": "v1"}, {"video_id": "v2"}, {"video_id": "v3"}],
    })
    assert "=== SOURCE 1: One ===" in captured["prompt"]
    assert "=== SOURCE 2: Two ===" in captured["prompt"]
    assert "=== SOURCE 3: Three ===" not in captured["prompt"]
    assert "A" * 30000 in captured["prompt"]


@pytest.mark.parametrize("failure", ["429 quota exceeded", "request timed out"])
def test_writer_single_attempt_never_retries_or_uses_fallback_and_logs_cost(tmp_path, failure):
    calls = []

    class FakeProvider:
        def generate(self, prompt, **kwargs):
            calls.append(kwargs)
            raise RuntimeError(failure)

    store = JobStore(tmp_path / "jobs")
    config = _config(tmp_path)
    with pytest.raises(RuntimeError) as error:
        LLM(store, config=config, provider=FakeProvider()).generate(
            "idea-flow", "idea-script", "prompt",
            max_output_tokens=24000, timeout_seconds=300, thinking_budget=512,
            max_attempts=1, allow_fallback=False,
        )
    assert len(calls) == 1
    assert calls[0]["model"] == "gemini-3.8-flash"
    assert calls[0]["max_output_tokens"] == 24000
    assert calls[0]["timeout_seconds"] == 300
    assert calls[0]["thinking_budget"] == 512
    if "timed out" in failure:
        assert "timeout" in str(error.value) and "VPN" in str(error.value)
    else:
        assert "quota" in str(error.value) and "Gemini" in str(error.value)
    records = [json.loads(line) for line in
               (tmp_path / "costs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(records) == 1
    assert records[0]["stage"] == "idea-script"
    assert records[0]["attempts"] == 1
    assert records[0]["requested_model"] == "gemini-3.8-flash"


def test_gemini_provider_hard_deadline_returns_timeout_even_if_sdk_blocks(monkeypatch):
    import google.genai

    release = threading.Event()

    class SlowClient:
        def __init__(self, **kwargs):
            self.models = self

        def generate_content(self, **kwargs):
            release.wait(timeout=2)
            raise RuntimeError("late response")

        def close(self):
            pass

    monkeypatch.setattr(google.genai, "Client", SlowClient)
    provider = GeminiProvider("gemini-3.8-flash", "test-key", 240)
    started = time.monotonic()
    with pytest.raises(TimeoutError) as error:
        provider.generate("prompt", timeout_seconds=0.05)
    elapsed = time.monotonic() - started
    release.set()
    assert elapsed < 0.5
    assert "wall-clock deadline" in str(error.value)


def test_thinking_budget_and_output_budget_reach_gemini_config(monkeypatch):
    import google.genai

    captured = {}

    class Response:
        text = "ok"
        usage_metadata = None
        candidates = []
        prompt_feedback = None

    class FakeClient:
        def __init__(self, **kwargs):
            self.models = self

        def generate_content(self, **kwargs):
            captured.update(kwargs)
            return Response()

        def close(self):
            pass

    monkeypatch.setattr(google.genai, "Client", FakeClient)
    provider = GeminiProvider("gemini-3.8-flash", "test-key", 240)
    provider.generate("prompt", thinking_budget=512, max_output_tokens=24000, timeout_seconds=1)
    config = captured["config"]
    assert config.thinking_config.thinking_budget == 512
    assert config.max_output_tokens == 24000


def test_writer_max_tokens_does_not_retry_or_double_budget(tmp_path):
    calls = []

    class MaxTokensProvider:
        def generate(self, prompt, **kwargs):
            calls.append(kwargs)
            return {"text": "partial", "finish_reason": "MAX_TOKENS",
                    "input_tokens": 100, "output_tokens": 24000, "cost_usd": 0.0}

    store = JobStore(tmp_path / "jobs")
    config = _config(tmp_path)
    with pytest.raises(RuntimeError) as error:
        LLM(store, config=config, provider=MaxTokensProvider()).generate(
            "idea-flow", "idea-script", "prompt",
            max_output_tokens=24000, timeout_seconds=300, max_attempts=1,
            allow_fallback=False,
        )
    assert len(calls) == 1
    assert calls[0]["max_output_tokens"] == 24000
    assert "MAX_TOKENS" in str(error.value)
    records = [json.loads(line) for line in
               (tmp_path / "costs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(records) == 1
    assert records[0]["stage"] == "idea-script"
    assert records[0]["finish_reason"] == "MAX_TOKENS"
