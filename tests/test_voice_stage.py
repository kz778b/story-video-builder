import json
from pathlib import Path

from app.jobs import JobStore
from app.stages import voice


SCRIPT = "ပထမစာကြောင်း ဖြစ်သည်။ ဒုတိယစာကြောင်း ဖြစ်သည်။ နောက်ဆုံးစာကြောင်း ဖြစ်သည်။"


def make_job(tmp_path: Path):
    store = JobStore(tmp_path)
    job = store.create({"script": SCRIPT, "voice": "shoon"})
    return store, job


def test_writes_simple_chunks_from_input_script(tmp_path, monkeypatch):
    store, job = make_job(tmp_path)
    monkeypatch.setattr(voice, "JobStore", lambda: store)

    result = voice.run(job, {})
    payload = json.loads((tmp_path / job["id"] / "voice_job" / "chunks.json").read_text(encoding="utf-8"))
    assert set(payload) == {"job_id", "voice", "chunks"}
    assert payload["job_id"] == job["id"]
    assert payload["voice"] == "shoon"
    assert [item["text"] for item in payload["chunks"]] == voice.split_script(SCRIPT)
    assert all(set(item) == {"id", "sentence_id", "text"} for item in payload["chunks"])
    assert all(not item["text"].startswith(("calm", "energetic", "dramatic")) for item in payload["chunks"])
    assert result["data"]["chunks_written"] == len(payload["chunks"])
    assert "direction_status" not in result["data"]


def test_voice_stage_makes_no_llm_call(tmp_path, monkeypatch):
    store, job = make_job(tmp_path)
    monkeypatch.setattr(voice, "JobStore", lambda: store)

    class ForbiddenLLM:
        def __init__(self, *args, **kwargs):
            raise AssertionError("voice stage must not create an LLM")

    monkeypatch.setattr(voice, "LLM", ForbiddenLLM, raising=False)
    voice.run(job, {})


def test_multiple_sentences_split_into_chunks():
    assert len(voice.split_script(SCRIPT)) == 3


def test_no_empty_final_chunk():
    assert all(chunk for chunk in voice.split_script(SCRIPT))
