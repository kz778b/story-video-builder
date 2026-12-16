import json
from pathlib import Path

import pytest

from app.story_bible import STYLE_ID, build_story_bible_for_job


def make_job(tmp_path: Path, script: str = "A quiet object waits in a room.", genres=None) -> Path:
    folder = tmp_path / "job-h2"
    folder.mkdir()
    (folder / "job.json").write_text(json.dumps({
        "id": folder.name,
        "input": {"script": script, "genres": genres or ["documentary"]},
    }, ensure_ascii=False), encoding="utf-8")
    return folder


def live_payload(style=STYLE_ID):
    return {
        "story_summary": "A quiet visual story about a room and an object.",
        "locations": [{
            "id": "loc-room", "name": "quiet room", "features_en": ["A plain table by the wall."],
            "script_facts": "The story uses a quiet room.", "design_choices": "The sparse table keeps the setting readable.",
        }],
        "style": {
            "id": style,
            "selection_reason_my": "ရှင်းလင်းစွာ မြင်နိုင်ရန် ရိုးရှင်းသော စတိုင်ကို ရွေးထားသည်။",
            "palette": "black, white, and muted blue",
            "lighting": "soft readable light",
            "background": "sparse room background",
        },
        "characters": [{
            "id": "char-001", "appearance_en": "A small explorer with a round hat and a blue coat.",
            "script_facts": "The script names an explorer.", "design_choices": "The hat keeps the silhouette stable.",
        }],
        "scenes": [{
            "id": "scene-001", "order": 1, "location": "quiet room", "location_id": "loc-room",
            "character_ids": ["char-001"], "visual_event": "The explorer notices the room.",
        }, {
            "id": "scene-002", "order": 2, "location": "same room", "location_id": "loc-room",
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
        self.schemas = []

    def generate(self, prompt, **kwargs):
        self.calls += 1
        self.schemas.append(kwargs.get("response_schema"))
        if self.error:
            raise self.error
        return {"text": json.dumps(self.response, ensure_ascii=False)}


def _assert_arrays_have_item_schemas(schema, path="$:"):
    assert isinstance(schema, dict)
    if schema.get("type") == "array":
        assert isinstance(schema.get("items"), dict), path
        assert schema["items"].get("type") in {"string", "integer", "number", "boolean", "object", "array"}, path
        _assert_arrays_have_item_schemas(schema["items"], path + ".items")
    for key, value in schema.get("properties", {}).items():
        _assert_arrays_have_item_schemas(value, path + "." + key)


def test_outgoing_response_schema_defines_all_array_items(tmp_path):
    folder = make_job(tmp_path)
    adapter = FakeAdapter()

    build_story_bible_for_job(folder, adapter=adapter, config={"stub_mode": False, "model": "fake-model"})

    assert adapter.calls == 1
    assert len(adapter.schemas) == 1
    _assert_arrays_have_item_schemas(adapter.schemas[0])
    assert adapter.schemas[0]["properties"]["characters"]["items"]["properties"]["appearance_en"]["type"] == "string"
    assert adapter.schemas[0]["properties"]["scenes"]["items"]["properties"]["character_ids"]["items"]["type"] == "string"




def test_locations_preserve_return_identity_and_features(tmp_path):
    folder = make_job(tmp_path, script="The watchman enters the archive. The watchman leaves. The watchman returns to the archive.")
    response = live_payload()
    response["locations"] = [{
        "id": "loc-archive", "name": "archive room", "features_en": ["A long index desk.", "Two tall windows."],
        "script_facts": "The story names the archive room.", "design_choices": "The desk and windows make the room recognizable.",
    }]
    response["scenes"] = [
        {"id": "scene-001", "order": 1, "location": "archive room", "location_id": "loc-archive", "character_ids": ["char-001"], "visual_event": "The watchman enters the archive."},
        {"id": "scene-002", "order": 2, "location": "archive room", "location_id": "loc-archive", "character_ids": [], "visual_event": "The watchman leaves the archive."},
        {"id": "scene-003", "order": 3, "location": "archive room", "location_id": "loc-archive", "character_ids": ["char-001"], "visual_event": "The watchman returns to the archive."},
    ]
    result = build_story_bible_for_job(folder, adapter=FakeAdapter(response), config={"stub_mode": False, "model": "fake-model"})
    assert result["locations"][0]["features_en"] == ["A long index desk.", "Two tall windows."]
    assert [scene["location_id"] for scene in result["scenes"]] == ["loc-archive", "loc-archive", "loc-archive"]


def test_same_generic_name_can_have_distinct_location_ids(tmp_path):
    folder = make_job(tmp_path)
    response = live_payload()
    response["locations"] = [
        {"id": "loc-office-a", "name": "office", "features_en": ["North-facing windows."], "script_facts": "The first office is named.", "design_choices": "North windows distinguish it."},
        {"id": "loc-office-b", "name": "office", "features_en": ["A tiled floor."], "script_facts": "The second office is named.", "design_choices": "The tiled floor distinguishes it."},
    ]
    response["scenes"] = [
        {"id": "scene-001", "order": 1, "location": "office", "location_id": "loc-office-a", "character_ids": ["char-001"], "visual_event": "The explorer enters the first office."},
        {"id": "scene-002", "order": 2, "location": "office", "location_id": "loc-office-b", "character_ids": ["char-001"], "visual_event": "The explorer enters the second office."},
    ]
    result = build_story_bible_for_job(folder, adapter=FakeAdapter(response), config={"stub_mode": False, "model": "fake-model"})
    assert [scene["location_id"] for scene in result["scenes"]] == ["loc-office-a", "loc-office-b"]


def test_unknown_and_duplicate_location_references_are_rejected(tmp_path):
    folder = make_job(tmp_path)
    unknown = live_payload()
    unknown["scenes"][0]["location_id"] = "loc-missing"
    with pytest.raises(ValueError, match="unknown location"):
        build_story_bible_for_job(folder, adapter=FakeAdapter(unknown), config={"stub_mode": False})

    duplicate = live_payload()
    duplicate["locations"].append(dict(duplicate["locations"][0]))
    with pytest.raises(ValueError, match="duplicate location id"):
        build_story_bible_for_job(folder, adapter=FakeAdapter(duplicate), config={"stub_mode": False})


def test_location_schema_version_invalidates_existing_cache(tmp_path):
    folder = make_job(tmp_path)
    adapter = FakeAdapter()
    first = build_story_bible_for_job(folder, adapter=adapter, config={"stub_mode": False, "model": "fake-model"})
    assert first["prompt_version"] == "h2-story-bible-v4"
    saved = json.loads((folder / "voice_job" / "story_bible.json").read_text(encoding="utf-8"))
    saved["prompt_version"] = "h2-story-bible-v1"
    (folder / "voice_job" / "story_bible.json").write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    build_story_bible_for_job(folder, adapter=adapter, config={"stub_mode": False, "model": "fake-model"})
    assert adapter.calls == 2


def test_live_generation_calls_once_and_supports_object_only_scene(tmp_path):
    folder = make_job(tmp_path)
    adapter = FakeAdapter()

    result = build_story_bible_for_job(folder, adapter=adapter, config={"stub_mode": False, "model": "fake-model"})

    assert adapter.calls == 1
    assert result["style"]["id"] == STYLE_ID
    assert result["scenes"][1]["character_ids"] == []
    assert (folder / "voice_job" / "story_bible.json").is_file()


def test_stub_mode_makes_zero_calls(tmp_path):
    folder = make_job(tmp_path, genres=["comedy"])
    adapter = FakeAdapter()

    result = build_story_bible_for_job(folder, adapter=adapter, config={"stub_mode": True, "model": "fake"})

    assert adapter.calls == 0
    assert result["mode"] == "stub"
    assert result["style"]["id"] == STYLE_ID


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


def test_legacy_style_id_is_normalized_and_references_are_rejected(tmp_path):
    folder = make_job(tmp_path)
    # A legacy/unknown string style id is normalized to the unified style,
    # never fatal; palette wording from the LLM is preserved.
    legacy = live_payload(style="A2")
    result = build_story_bible_for_job(folder, adapter=FakeAdapter(legacy), config={"stub_mode": False, "model": "fake-model"})
    assert result["style"]["id"] == STYLE_ID
    assert result["style"]["palette"] == "black, white, and muted blue"
    # A non-string style id is still invalid.
    (tmp_path / "second").mkdir()
    folder2 = make_job(tmp_path / "second")
    with pytest.raises(ValueError, match="must be a string"):
        build_story_bible_for_job(folder2, adapter=FakeAdapter(live_payload(style=123)), config={"stub_mode": False})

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
