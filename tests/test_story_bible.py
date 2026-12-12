import json
from pathlib import Path

import pytest

from app.story_bible import STYLE_PRESETS, build_story_bible_for_job


def make_job(tmp_path: Path, script: str = "A quiet object waits in a room.", genres=None) -> Path:
    folder = tmp_path / "job-h2"
    folder.mkdir()
    (folder / "job.json").write_text(json.dumps({
        "id": folder.name,
        "input": {"script": script, "genres": genres or ["documentary"]},
    }, ensure_ascii=False), encoding="utf-8")
    return folder


def live_payload(style="A1"):
    return {
        "story_summary": "A quiet visual story about a room and an object.",
        "style": {
            "id": style,
            "selection_reason_my": "ရှင်းလင်းစွာ မြင်နိုင်ရန် ရိုးရှင်းသော စတိုင်ကို ရွေးထားသည်။",
            "palette": "black, white, and muted blue",
            "lighting": "soft readable light",
            "background": "sparse room background",
        },
        "characters": [{
            "id": "char-001", "appearance_en": "A small explorer with a round hat.",
            "script_facts": "The script names an explorer.", "design_choices": "The hat keeps the silhouette stable.",
        }],
        "scenes": [{
            "id": "scene-001", "order": 1, "location": "quiet room",
            "character_ids": ["char-001"], "visual_event": "The explorer notices the room.",
        }, {
            "id": "scene-002", "order": 2, "location": "same room",
            "character_ids": [], "visual_event": "The important object rests alone on a table.",
        }],
        "props": [{
            "id": "prop-001", "name": "important object", "appearance_en": "A small blue object.",
            "script_facts": "The script includes an important object.", "design_choices": "Blue keeps it recognizable.",
        }],
    }


class FakeAdapter:
    def __init__(self, response=None, error=None):
        self.response = response or live_payload()
        self.error = error
        self.calls = 0

    def generate(self, prompt, **kwargs):
        self.calls += 1
        if self.error:
            raise self.error
        return {"text": json.dumps(self.response, ensure_ascii=False)}


def test_live_generation_calls_once_and_supports_object_only_scene(tmp_path):
    folder = make_job(tmp_path)
    adapter = FakeAdapter()

    result = build_story_bible_for_job(folder, adapter=adapter, config={"stub_mode": False, "model": "fake-model"})

    assert adapter.calls == 1
    assert result["style"]["id"] in STYLE_PRESETS
    assert result["scenes"][1]["character_ids"] == []
    assert (folder / "voice_job" / "story_bible.json").is_file()


def test_stub_mode_makes_zero_calls(tmp_path):
    folder = make_job(tmp_path, genres=["comedy"])
    adapter = FakeAdapter()

    result = build_story_bible_for_job(folder, adapter=adapter, config={"stub_mode": True, "model": "fake"})

    assert adapter.calls == 0
    assert result["mode"] == "stub"
    assert result["style"]["id"] == "A7"


def test_cache_hit_and_invalidation_for_script_and_genres(tmp_path):
    folder = make_job(tmp_path)
    adapter = FakeAdapter()
    config = {"stub_mode": False, "model": "fake-model"}

    first = build_story_bible_for_job(folder, adapter=adapter, config=config)
    second = build_story_bible_for_job(folder, adapter=adapter, config=config)
    assert adapter.calls == 1
    assert second["cache_key"] == first["cache_key"]

    job_path = folder / "job.json"
    job = json.loads(job_path.read_text(encoding="utf-8"))
    job["input"]["script"] += " A new event follows."
    job_path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    build_story_bible_for_job(folder, adapter=adapter, config=config)
    assert adapter.calls == 2

    job["input"]["genres"] = ["history"]
    job_path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    build_story_bible_for_job(folder, adapter=adapter, config=config)
    assert adapter.calls == 3


def test_blank_script_is_rejected(tmp_path):
    folder = make_job(tmp_path, script="   ")
    with pytest.raises(ValueError, match="script must not be blank"):
        build_story_bible_for_job(folder, config={"stub_mode": True})


def test_invalid_style_ids_and_references_are_rejected(tmp_path):
    folder = make_job(tmp_path)
    invalid_style = live_payload(style="NOPE")
    with pytest.raises(ValueError, match="style.id"):
        build_story_bible_for_job(folder, adapter=FakeAdapter(invalid_style), config={"stub_mode": False})

    invalid_reference = live_payload()
    invalid_reference["scenes"][0]["character_ids"] = ["char-missing"]
    with pytest.raises(ValueError, match="unknown character"):
        build_story_bible_for_job(folder, adapter=FakeAdapter(invalid_reference), config={"stub_mode": False})


def test_duplicate_ids_are_rejected(tmp_path):
    folder = make_job(tmp_path)
    invalid = live_payload()
    invalid["scenes"][1]["id"] = invalid["scenes"][0]["id"]
    with pytest.raises(ValueError, match="duplicate scene id"):
        build_story_bible_for_job(folder, adapter=FakeAdapter(invalid), config={"stub_mode": False})


def test_failure_preserves_existing_valid_bible(tmp_path):
    folder = make_job(tmp_path)
    config = {"stub_mode": False, "model": "fake-model"}
    good = build_story_bible_for_job(folder, adapter=FakeAdapter(), config=config)
    path = folder / "voice_job" / "story_bible.json"
    before = path.read_text(encoding="utf-8")

    job_path = folder / "job.json"
    job = json.loads(job_path.read_text(encoding="utf-8"))
    job["input"]["script"] += " changed"
    job_path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(RuntimeError, match="provider unavailable"):
        build_story_bible_for_job(folder, adapter=FakeAdapter(error=RuntimeError("provider unavailable")), config=config)

    assert path.read_text(encoding="utf-8") == before
    assert json.loads(path.read_text(encoding="utf-8"))["cache_key"] == good["cache_key"]
