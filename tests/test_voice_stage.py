import json
from pathlib import Path

from app.jobs import JobStore
from app.stages import voice


SCRIPT = "ပထမစာကြောင်း ဖြစ်သည်။ ဒုတိယစာကြောင်း ဖြစ်သည်။ နောက်ဆုံးစာကြောင်း ဖြစ်သည်။"


def make_job(tmp_path: Path):
    store = JobStore(tmp_path)
    job = store.create({"script": SCRIPT, "voice": "shoon"})
    return store, job


def test_stub_writes_chunks_with_required_fields(tmp_path, monkeypatch):
    store, job = make_job(tmp_path)
    monkeypatch.setattr(voice, "settings", lambda: {"stub_mode": True})
    monkeypatch.setattr(voice, "JobStore", lambda: store)

    result = voice.run(job, {})
    payload = json.loads((tmp_path / job["id"] / "voice_job" / "chunks.json").read_text(encoding="utf-8"))
    assert result["data"]["direction_status"] == "stub"
    assert len(payload["chunks"]) == len(voice.split_script(SCRIPT))
    assert all({"id", "sentence_id", "text", "pause_after_ms", "emotion", "control", "speed"} <= item.keys() for item in payload["chunks"])
    assert payload["chunks"][-1]["pause_after_ms"] == 0


def test_live_direction_is_validated_and_clamped(tmp_path, monkeypatch):
    store, job = make_job(tmp_path)
    monkeypatch.setattr(voice, "settings", lambda: {"stub_mode": False})
    monkeypatch.setattr(voice, "JobStore", lambda: store)

    class FakeResult:
        text = json.dumps([
            {"id": "s001", "emotion": "angry", "control": "warm", "pause_after_ms": 9999, "speed": 1.5},
        ])

    class FakeLLM:
        def __init__(self, *args, **kwargs): pass
        def generate(self, *args, **kwargs): return FakeResult()

    monkeypatch.setattr(voice, "LLM", FakeLLM)
    result = voice.run(job, {})
    chunks = json.loads((tmp_path / job["id"] / "voice_job" / "chunks.json").read_text(encoding="utf-8"))["chunks"]
    assert result["data"]["direction_status"] == "ok"
    assert chunks[0]["speed"] == 1.1
    assert chunks[0]["emotion"] == "neutral"
    assert chunks[0]["pause_after_ms"] == 1200
    assert chunks[-1]["pause_after_ms"] == 0


def test_live_llm_failure_falls_back_to_defaults(tmp_path, monkeypatch):
    store, job = make_job(tmp_path)
    monkeypatch.setattr(voice, "settings", lambda: {"stub_mode": False})
    monkeypatch.setattr(voice, "JobStore", lambda: store)

    class BrokenLLM:
        def __init__(self, *args, **kwargs): pass
        def generate(self, *args, **kwargs): raise RuntimeError("provider failed api_key=secret")

    monkeypatch.setattr(voice, "LLM", BrokenLLM)
    result = voice.run(job, {})
    assert result["data"]["direction_status"] == "unavailable"
    assert json.loads((tmp_path / job["id"] / "voice_job" / "chunks.json").read_text(encoding="utf-8"))["chunks"][-1]["pause_after_ms"] == 0


def test_live_invalid_json_falls_back_to_defaults(tmp_path, monkeypatch):
    store, job = make_job(tmp_path)
    monkeypatch.setattr(voice, "settings", lambda: {"stub_mode": False})
    monkeypatch.setattr(voice, "JobStore", lambda: store)

    class InvalidLLM:
        def __init__(self, *args, **kwargs): pass
        def generate(self, *args, **kwargs): return type("Result", (), {"text": "not json"})()

    monkeypatch.setattr(voice, "LLM", InvalidLLM)
    assert voice.run(job, {})["data"]["direction_status"] == "unavailable"


def test_multiple_sentences_split_into_chunks():
    assert len(voice.split_script(SCRIPT)) == 3


def test_final_pause_is_zero_in_live_mode(tmp_path, monkeypatch):
    store, job = make_job(tmp_path)
    monkeypatch.setattr(voice, "settings", lambda: {"stub_mode": False})
    monkeypatch.setattr(voice, "JobStore", lambda: store)

    class Result:
        text = json.dumps([{"id": "s003", "pause_after_ms": 1200}])

    class FakeLLM:
        def __init__(self, *args, **kwargs): pass
        def generate(self, *args, **kwargs): return Result()

    monkeypatch.setattr(voice, "LLM", FakeLLM)
    voice.run(job, {})
    chunks = json.loads((tmp_path / job["id"] / "voice_job" / "chunks.json").read_text(encoding="utf-8"))["chunks"]
    assert chunks[-1]["pause_after_ms"] == 0
