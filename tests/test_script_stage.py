import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import main
from app.jobs import JobStore
from app.stages import script


SCRIPT = "တစ်ကြောင်း။\nဒုတိယကြောင်း — မပြောင်းပါနှင့်။  "


def make_job(tmp_path, text=SCRIPT):
    return JobStore(tmp_path).create({
        "genres": ["Folklore", "Adventure"],
        "duration_minutes": 3,
        "topic": "စမ်းသပ်ဇာတ်လမ်း",
        "script": text,
    })


def test_stub_uses_submitted_script_without_llm(tmp_path, monkeypatch):
    job = make_job(tmp_path)
    calls = []

    class NeverLLM:
        def __init__(self, *args, **kwargs):
            calls.append((args, kwargs))

    monkeypatch.setattr(script, "LLM", NeverLLM)
    monkeypatch.setattr(script, "settings", lambda: {"stub_mode": True, "words_per_minute": 145})

    result = script.run(job, {})

    assert result["data"]["narration"] == SCRIPT
    assert result["data"]["source"] == "user_script"
    assert result["data"]["voice_direction"]["status"] == "stub"
    assert calls == []


def test_live_parses_direction_and_clamps_wpm(tmp_path, monkeypatch):
    job = make_job(tmp_path)
    calls = []

    class FakeLLM:
        def __init__(self, *args, **kwargs):
            pass

        def generate(self, *args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(text=json.dumps({
                "overall_mood": "tense",
                "voice_tone": "quiet and urgent",
                "pacing": {"overall": "fast", "words_per_minute": 300, "pause_notes": "Pause before reveals."},
                "emphasis": ["the locked door"],
            }))

    monkeypatch.setattr(script, "LLM", FakeLLM)
    monkeypatch.setattr(script, "settings", lambda: {"stub_mode": False})

    result = script.run(job, {})
    direction = result["data"]["voice_direction"]

    assert result["data"]["narration"] == SCRIPT
    assert direction["status"] == "ok"
    assert direction["overall_mood"] == "tense"
    assert direction["pacing"]["words_per_minute"] == 180
    assert direction["emphasis"] == ["the locked door"]
    assert len(calls) == 1


def test_live_llm_failure_does_not_fail_script_stage(tmp_path, monkeypatch):
    job = make_job(tmp_path)

    class BrokenLLM:
        def __init__(self, *args, **kwargs):
            pass

        def generate(self, *args, **kwargs):
            raise RuntimeError("request failed api_key=AIza123456789012345678901234567890")

    monkeypatch.setattr(script, "LLM", BrokenLLM)
    monkeypatch.setattr(script, "settings", lambda: {"stub_mode": False})

    result = script.run(job, {})
    direction = result["data"]["voice_direction"]

    assert result["status"] == "completed"
    assert result["data"]["narration"] == SCRIPT
    assert direction["status"] == "unavailable"
    assert "api_key" not in direction["error"].lower()
    assert "AIza" not in direction["error"]


def test_invalid_live_json_is_unavailable(tmp_path, monkeypatch):
    job = make_job(tmp_path)

    class InvalidLLM:
        def __init__(self, *args, **kwargs):
            pass

        def generate(self, *args, **kwargs):
            return SimpleNamespace(text="not json")

    monkeypatch.setattr(script, "LLM", InvalidLLM)
    monkeypatch.setattr(script, "settings", lambda: {"stub_mode": False})

    result = script.run(job, {})

    assert result["data"]["narration"] == SCRIPT
    assert result["data"]["voice_direction"]["status"] == "unavailable"
    assert result["data"]["voice_direction"]["error"]


@pytest.mark.parametrize("text", [None, "", "  \n  "])
def test_missing_or_blank_script_raises_clear_error(tmp_path, text):
    job = make_job(tmp_path, text)

    with pytest.raises(ValueError, match="No submitted script found for this job"):
        script.run(job, {})


def test_live_calls_only_voice_direction_once(tmp_path, monkeypatch):
    job = make_job(tmp_path)
    calls = []

    class FakeLLM:
        def __init__(self, *args, **kwargs):
            pass

        def generate(self, *args, **kwargs):
            calls.append(args[1])
            return SimpleNamespace(text='{"overall_mood":"calm","voice_tone":"warm","pacing":{"overall":"medium","words_per_minute":145,"pause_notes":""},"emphasis":[]}')

    monkeypatch.setattr(script, "LLM", FakeLLM)
    monkeypatch.setattr(script, "settings", lambda: {"stub_mode": False})

    script.run(job, {})

    assert calls == ["script_voice_direction"]
    assert not any(name.startswith("script_rewrite") for name in calls)


def editor_client(tmp_path, monkeypatch):
    store = JobStore(tmp_path)
    monkeypatch.setattr(main, "store", store)
    return store, TestClient(main.app)


def test_script_editor_updates_source_of_truth_and_preserves_original(tmp_path, monkeypatch):
    store, client = editor_client(tmp_path, monkeypatch)
    job = make_job(tmp_path, "A")

    response = client.put(f"/api/jobs/{job['id']}/script", json={"text": "B"})
    assert response.status_code == 200
    state = store.load(job["id"])
    assert state["input"]["script"] == "B"
    assert state["input"]["script_original"] == "A"
    assert state["input"]["script_edited_at"]

    result = script.run(state, {})
    assert result["data"]["narration"] == "B"


def test_script_editor_does_not_replace_original_on_second_edit(tmp_path, monkeypatch):
    store, client = editor_client(tmp_path, monkeypatch)
    job = make_job(tmp_path, "A")

    assert client.put(f"/api/jobs/{job['id']}/script", json={"text": "B"}).status_code == 200
    assert client.put(f"/api/jobs/{job['id']}/script", json={"text": "C"}).status_code == 200

    state = store.load(job["id"])
    assert state["input"]["script"] == "C"
    assert state["input"]["script_original"] == "A"


def test_script_editor_rejects_blank_without_changing_source(tmp_path, monkeypatch):
    store, client = editor_client(tmp_path, monkeypatch)
    job = make_job(tmp_path, "A")

    response = client.put(f"/api/jobs/{job['id']}/script", json={"text": "   \n  "})

    assert response.status_code == 422
    assert store.load(job["id"])["input"]["script"] == "A"
