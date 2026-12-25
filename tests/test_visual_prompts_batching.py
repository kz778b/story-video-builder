"""Offline tests for batched Visual prompt generation (no Gemini calls)."""
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import visual_prompts


def _setup_folder(tmp_path):
    folder = tmp_path / "job-visual"
    voice = folder / "voice_job"
    voice.mkdir(parents=True)
    chunks = {"chunks": [{"id": f"s{i:03d}", "text": f"chunk {i}"} for i in range(1, 61)]}
    status = {"state": "completed", "seconds": 240.0,
              "chunks": [{"id": f"s{i:03d}", "seconds": 4.0} for i in range(1, 61)]}
    (voice / "chunks.json").write_text(json.dumps(chunks, ensure_ascii=False), encoding="utf-8")
    (voice / "status.json").write_text(json.dumps(status, ensure_ascii=False), encoding="utf-8")
    return folder


def _fake_beats(_chunks, _status):
    return {"beats": [{"beat": i, "text": f"beat text {i}", "start_seconds": (i - 1) * 4,
                       "end_seconds": i * 4} for i in range(1, 61)]}


def _fake_timing(_folder, items):
    return items, {"source": "nara", "warning": None, "duration_seconds": 240.0,
                   "matched_ratio": 0.95, "elapsed_seconds": 1.0}


def _install(monkeypatch):
    monkeypatch.setattr("app.beats.build_beats", _fake_beats)
    monkeypatch.setattr("app.nara_timing.correct_beat_items", _fake_timing)
    monkeypatch.setattr(visual_prompts, "BATCH", 25)


def test_visual_prompts_are_batched_and_keep_style_and_serial_format(tmp_path, monkeypatch):
    folder = _setup_folder(tmp_path)
    _install(monkeypatch)
    calls = []

    class FakeLLM:
        def __init__(self, *args, **kwargs):
            pass

        def generate(self, job_id, stage, prompt, **kwargs):
            ids = re.findall(r"^(b\d{3}):", prompt, re.M)
            calls.append({"job_id": job_id, "stage": stage, "prompt": prompt, "ids": ids, "kwargs": kwargs})
            return SimpleNamespace(text=json.dumps({
                "prompts": [{"id": chunk_id, "prompt": f"Scene prompt for {chunk_id}"} for chunk_id in ids]
            }))

    monkeypatch.setattr("app.llm.LLM", FakeLLM)
    items = visual_prompts.generate_visual_prompts(folder)

    assert len(items) == 60
    assert [item["serial"] for item in items] == list(range(1, 61))
    assert items[0]["prompt"] == "Scene prompt for b001"
    assert items[-1]["prompt"] == "Scene prompt for b060"
    assert len(calls) == 3
    assert [len(call["ids"]) for call in calls] == [25, 25, 10]
    assert calls[0]["ids"][0] == "b001" and calls[0]["ids"][-1] == "b025"
    assert calls[1]["ids"][0] == "b026" and calls[2]["ids"][-1] == "b060"
    assert calls[0]["job_id"] == folder.name
    assert calls[0]["kwargs"]["max_output_tokens"] == visual_prompts.MAX_OUTPUT_TOKENS
    for call in calls:
        assert "EVERY prompt MUST explicitly name each character's clothing" in call["prompt"]
        assert "Cute stick figure characters with round white heads" in call["prompt"]
        assert "Reply with JSON only" in call["prompt"]
    assert "Scene prompt for b025" in calls[1]["prompt"]
    assert "beat text 25" in calls[1]["prompt"]
    assert "Scene prompt for b050" in calls[2]["prompt"]
    saved = json.loads((folder / "visual_prompts.json").read_text(encoding="utf-8"))
    assert len(saved) == 60
    assert all(item["timing_source"] == "nara" for item in saved)
    partial = json.loads((folder / "visual_prompts_partial.json").read_text(encoding="utf-8"))
    assert len(partial) == 60


def test_visual_prompts_resume_skips_finished_batches(tmp_path, monkeypatch):
    folder = _setup_folder(tmp_path)
    _install(monkeypatch)
    partial = {f"b{i:03d}": f"Finished prompt {i}" for i in range(1, 26)}
    (folder / "visual_prompts_partial.json").write_text(
        json.dumps(partial, ensure_ascii=False), encoding="utf-8")
    calls = []

    class FakeLLM:
        def __init__(self, *args, **kwargs):
            pass

        def generate(self, job_id, stage, prompt, **kwargs):
            ids = re.findall(r"^(b\d{3}):", prompt, re.M)
            calls.append({"ids": ids, "prompt": prompt})
            return SimpleNamespace(text=json.dumps({
                "prompts": [{"id": chunk_id, "prompt": f"New prompt for {chunk_id}"} for chunk_id in ids]
            }))

    monkeypatch.setattr("app.llm.LLM", FakeLLM)
    items = visual_prompts.generate_visual_prompts(folder)
    assert len(calls) == 2
    assert calls[0]["ids"][0] == "b026"
    assert calls[0]["ids"][-1] == "b050"
    assert calls[1]["ids"][0] == "b051"
    assert "Finished prompt 25" in calls[0]["prompt"]
    assert len(items) == 60
    assert items[24]["prompt"] == "Finished prompt 25"
    assert items[25]["prompt"] == "New prompt for b026"


def test_visual_prompts_missing_id_saves_partial_and_raises(tmp_path, monkeypatch):
    folder = _setup_folder(tmp_path)
    _install(monkeypatch)

    class PartialLLM:
        def __init__(self, *args, **kwargs):
            pass

        def generate(self, job_id, stage, prompt, **kwargs):
            ids = re.findall(r"^(b\d{3}):", prompt, re.M)
            return SimpleNamespace(text=json.dumps({
                "prompts": [{"id": chunk_id, "prompt": f"Prompt {chunk_id}"} for chunk_id in ids[:-1]]
            }))

    monkeypatch.setattr("app.llm.LLM", PartialLLM)
    with pytest.raises(RuntimeError, match="မရလိုက်ဘူး"):
        visual_prompts.generate_visual_prompts(folder)
    partial = json.loads((folder / "visual_prompts_partial.json").read_text(encoding="utf-8"))
    assert len(partial) == 24
    assert "b025" not in partial
