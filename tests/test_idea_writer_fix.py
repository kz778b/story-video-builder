"""Offline regression tests for the Writer script hang (no live Gemini calls)."""
import json
import threading
import time
from pathlib import Path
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
    monkeypatch.setattr(idea_flow, "USED_TOPICS_PATH", tmp_path / "used_topics.json")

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


def test_used_topics_are_listed_and_forbid_repeats_in_create_ideas_prompt(tmp_path, monkeypatch):
    bank = tmp_path / "bank"
    transcripts = bank / "transcripts"
    transcripts.mkdir(parents=True)
    index_path = bank / "index.json"
    index_path.write_text(json.dumps({
        "videos": {
            "v1": {"title": "Unused Source", "channel": "Ch", "transcript": "transcripts/v1.txt"},
            "v2": {"title": "Used Source", "channel": "Ch", "transcript": "transcripts/v2.txt"},
        }
    }), encoding="utf-8")
    (transcripts / "v1.txt").write_text("FACT ONE", encoding="utf-8")
    (transcripts / "v2.txt").write_text("FACT TWO", encoding="utf-8")
    used_path = tmp_path / "used_topics.json"
    monkeypatch.setattr(idea_flow, "INDEX_PATH", index_path)
    monkeypatch.setattr(idea_flow, "TRANSCRIPTS_DIR", transcripts)
    monkeypatch.setattr(idea_flow, "USED_TOPICS_PATH", used_path)
    recorded = idea_flow.record_used_topic("old-job", "Old 11pm Topic", ["v2", "v2"])
    assert recorded["source_video_ids"] == ["v2"]
    assert idea_flow.load_used_topics()[0]["title"] == "Old 11pm Topic"

    prompts = []

    class FakeLLM:
        def generate(self, job_id, stage, prompt, **kwargs):
            prompts.append((stage, prompt))
            if stage == "idea-pick":
                return SimpleNamespace(text=json.dumps({"video_ids": ["v1"], "reason": "ok"}))
            return SimpleNamespace(text=json.dumps({"ideas": [{
                "title": "New Title", "outline": "layers", "feeling": "f",
                "mechanism": "m", "changed_view": "c",
            }]}, ensure_ascii=False))

    monkeypatch.setattr(idea_flow, "_llm", lambda: FakeLLM())
    result = idea_flow.create_ideas("", True)
    assert result["ideas"][0]["title"] == "New Title"
    pick_prompt = next(prompt for stage, prompt in prompts if stage == "idea-pick")
    idea_prompt = next(prompt for stage, prompt in prompts if stage == "idea-create")
    for prompt in (pick_prompt, idea_prompt):
        assert "Old 11pm Topic" in prompt
        assert "NEVER generate the same topic or angle" in prompt
        assert "same underlying phenomenon or angle" in prompt
        assert "even if the title is worded differently" in prompt
        assert "Prefer source videos that have not been used before" in prompt
    assert '"video_id": "v1", "title": "Unused Source", "channel": "Ch", "used_before": false' in pick_prompt
    assert '"video_id": "v2", "title": "Used Source", "channel": "Ch", "used_before": true' in pick_prompt
    assert idea_flow.remove_used_topic("old-job") is True
    assert idea_flow.load_used_topics() == []


def test_backfill_used_topics_extracts_phenomenon_keywords_offline(tmp_path, monkeypatch):
    jobs = tmp_path / "jobs"
    for job_id, title, script in (
        ("job-door", "မှတ်ဉာဏ် မေ့တဲ့ အကြောင်းရင်း",
         "Doorway Effect ကို Gabriel Radvansky က စမ်းသပ်ခဲ့တယ်။ Event Boundary ကြောင့် မေ့သွားတာ။"),
        ("job-night", "ညဘက် စိုးရိမ်စိတ်",
         "Hermann Ebbinghaus ရဲ့ စမ်းသပ်ချက်နဲ့ Executive Function ကျဆင်းမှု။"),
    ):
        folder = jobs / job_id
        folder.mkdir(parents=True)
        (folder / "job.json").write_text(json.dumps({
            "id": job_id, "origin": "live",
            "input": {"topic": title, "script": script},
        }, ensure_ascii=False), encoding="utf-8")
    used_path = jobs / "used_topics.json"
    monkeypatch.setattr(idea_flow, "USED_TOPICS_PATH", used_path)
    used_path.write_text(json.dumps({"used_topics": [{
        "job_id": "job-door", "title": "မှတ်ဉာဏ် မေ့တဲ့ အကြောင်းရင်း",
        "source_video_ids": ["v2"], "used_at": "2026-12-24T00:00:00+00:00",
    }]}, ensure_ascii=False), encoding="utf-8")

    entries = idea_flow.backfill_used_topics(jobs)
    by_id = {entry["job_id"]: entry for entry in entries}
    assert set(by_id) == {"job-door", "job-night"}
    door = by_id["job-door"]
    assert "Doorway Effect" in door["angle_keywords"]
    assert "Event Boundary" in door["phenomenon"]
    assert door["source_video_ids"] == ["v2"]
    assert "Hermann Ebbinghaus" in by_id["job-night"]["angle_keywords"]
    saved = json.loads(used_path.read_text(encoding="utf-8"))
    assert len(saved["used_topics"]) == 2


def test_writer_success_records_used_topic_and_deleting_job_frees_it(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main as app_main

    store = JobStore(tmp_path / "jobs")
    used_path = tmp_path / "jobs" / "used_topics.json"
    monkeypatch.setattr(app_main, "store", store)
    monkeypatch.setattr(idea_flow, "USED_TOPICS_PATH", used_path)
    monkeypatch.setattr(app_main, "write_script", lambda idea: {
        "script": " Burmese script " * 200,
        "char_count": 3000,
        "title": idea["title"],
    })
    client = TestClient(app_main.app)
    response = client.post("/api/idea/write-script", json={"idea": {
        "title": "Used Topic Title",
        "sources": [{"video_id": "v1"}, {"video_id": "v2"}],
    }})
    assert response.status_code == 200
    job_id = response.json()["job_id"]
    entries = idea_flow.load_used_topics()
    assert len(entries) == 1
    assert entries[0]["job_id"] == job_id
    assert entries[0]["title"] == "Used Topic Title"
    assert entries[0]["source_video_ids"] == ["v1", "v2"]

    deleted = client.delete(f"/api/jobs/{job_id}")
    assert deleted.status_code == 200
    assert idea_flow.load_used_topics() == []


def test_transcript_cap_raised_to_30000_and_write_script_uses_all_selected_sources(tmp_path, monkeypatch):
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
    assert "=== SOURCE 3: Three ===" in captured["prompt"]
    assert "A" * 30000 in captured["prompt"]


def test_create_ideas_with_ticked_ids_skips_pick_and_uses_exact_three_sources(tmp_path, monkeypatch):
    bank = tmp_path / "bank"
    transcripts = bank / "transcripts"
    transcripts.mkdir(parents=True)
    index_path = bank / "index.json"
    videos = {}
    for vid in ("v1", "v2", "v3", "v4"):
        videos[vid] = {"title": f"Title {vid}", "channel": "Ch", "transcript": f"transcripts/{vid}.txt"}
        (transcripts / f"{vid}.txt").write_text(f"FACT {vid}", encoding="utf-8")
    index_path.write_text(json.dumps({"videos": videos}), encoding="utf-8")
    used_path = tmp_path / "used_topics.json"
    monkeypatch.setattr(idea_flow, "INDEX_PATH", index_path)
    monkeypatch.setattr(idea_flow, "TRANSCRIPTS_DIR", transcripts)
    monkeypatch.setattr(idea_flow, "USED_TOPICS_PATH", used_path)

    calls = []

    class FakeLLM:
        def generate(self, job_id, stage, prompt, **kwargs):
            calls.append((stage, prompt))
            return SimpleNamespace(text=json.dumps({"ideas": [
                {"title": "First", "outline": "layers1", "feeling": "f", "mechanism": "m", "changed_view": "c"},
                {"title": "Second", "outline": "layers2", "feeling": "f", "mechanism": "m", "changed_view": "c"},
            ]}, ensure_ascii=False))

    monkeypatch.setattr(idea_flow, "_llm", lambda: FakeLLM())
    result = idea_flow.create_ideas("", False, video_ids=["v3", "v1", "v2"])
    assert [stage for stage, _ in calls] == ["idea-create"]
    prompt = calls[0][1]
    assert "=== SOURCE 1: Title v3" in prompt
    assert "=== SOURCE 2: Title v1" in prompt
    assert "=== SOURCE 3: Title v2" in prompt
    assert "Title v4" not in prompt
    assert "exactly ONE idea" in prompt
    assert "ONLY these transcripts" in prompt
    assert "every layer must cite which ticked source" in prompt
    assert "FACT v3" in prompt and "FACT v1" in prompt and "FACT v2" in prompt
    assert len(result["ideas"]) == 1
    assert result["ideas"][0]["title"] == "First"
    assert [ref["video_id"] for ref in result["sources_used"]] == ["v3", "v1", "v2"]
    assert [ref["video_id"] for ref in result["ideas"][0]["sources"]] == ["v3", "v1", "v2"]


def test_create_ideas_auto_ignores_ticks_and_keeps_two_source_pick(tmp_path, monkeypatch):
    bank = tmp_path / "bank"
    transcripts = bank / "transcripts"
    transcripts.mkdir(parents=True)
    index_path = bank / "index.json"
    videos = {}
    for vid in ("v1", "v2", "v3"):
        videos[vid] = {"title": f"Title {vid}", "channel": "Ch", "transcript": f"transcripts/{vid}.txt"}
        (transcripts / f"{vid}.txt").write_text(f"FACT {vid}", encoding="utf-8")
    index_path.write_text(json.dumps({"videos": videos}), encoding="utf-8")
    monkeypatch.setattr(idea_flow, "INDEX_PATH", index_path)
    monkeypatch.setattr(idea_flow, "TRANSCRIPTS_DIR", transcripts)
    monkeypatch.setattr(idea_flow, "USED_TOPICS_PATH", tmp_path / "used_topics.json")
    calls = []

    class FakeLLM:
        def generate(self, job_id, stage, prompt, **kwargs):
            calls.append(stage)
            if stage == "idea-pick":
                return SimpleNamespace(text=json.dumps({"video_ids": ["v1", "v2", "v3"]}))
            return SimpleNamespace(text=json.dumps({"ideas": [{
                "title": "Idea", "outline": "layers", "feeling": "f", "mechanism": "m", "changed_view": "c",
            }]}, ensure_ascii=False))

    monkeypatch.setattr(idea_flow, "_llm", lambda: FakeLLM())
    result = idea_flow.create_ideas("", True, video_ids=[])
    assert calls == ["idea-pick", "idea-create"]
    assert [ref["video_id"] for ref in result["sources_used"]] == ["v1", "v2"]


def test_create_ideas_ticked_missing_transcript_raises_without_llm_call(tmp_path, monkeypatch):
    bank = tmp_path / "bank"
    transcripts = bank / "transcripts"
    transcripts.mkdir(parents=True)
    index_path = bank / "index.json"
    index_path.write_text(json.dumps({"videos": {
        "v1": {"title": "One", "transcript": "transcripts/v1.txt"},
        "v2": {"title": "Two", "transcript": "transcripts/missing.txt"},
    }}), encoding="utf-8")
    (transcripts / "v1.txt").write_text("FACT ONE", encoding="utf-8")
    monkeypatch.setattr(idea_flow, "INDEX_PATH", index_path)
    monkeypatch.setattr(idea_flow, "TRANSCRIPTS_DIR", transcripts)
    monkeypatch.setattr(idea_flow, "USED_TOPICS_PATH", tmp_path / "used_topics.json")
    calls = []

    class FakeLLM:
        def generate(self, *args, **kwargs):
            calls.append(args)
            raise AssertionError("must not call Gemini")

    monkeypatch.setattr(idea_flow, "_llm", lambda: FakeLLM())
    try:
        idea_flow.create_ideas("", False, video_ids=["v1", "v2"])
    except idea_flow.IdeaFlowError as exc:
        assert "transcript" in str(exc) and "v2" in str(exc)
    else:
        raise AssertionError("expected missing transcript error")
    assert calls == []


def test_idea_create_endpoint_passes_explicit_ticked_video_ids(monkeypatch):
    from fastapi.testclient import TestClient
    from app import main as app_main
    seen = {}

    def fake_create(mood, auto, video_ids=None):
        seen.update({"mood": mood, "auto": auto, "video_ids": video_ids})
        return {"ideas": [], "sources_used": []}

    monkeypatch.setattr(app_main, "create_ideas", fake_create)
    client = TestClient(app_main.app)
    response = client.post("/api/idea/create", json={"mood": "", "auto": False, "video_ids": ["v3", "v1", "v2"]})
    assert response.status_code == 200
    assert seen["video_ids"] == ["v3", "v1", "v2"]
    html = (Path(__file__).resolve().parents[1] / "app" / "static" / "app.html").read_text(encoding="utf-8")
    assert "cb.value=r.id" in html
    assert "video_ids:ticked" in html
    assert "const ticked=auto?[]:" in html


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
