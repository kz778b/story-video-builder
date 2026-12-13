import json
from pathlib import Path

import pytest

from app.flow_prompts import BATCH_SIZE, FLOW_RESPONSE_SCHEMA, build_flow_prompts_for_job, read_flow_prompts_for_job
from app.story_bible import RESPONSE_SCHEMA


def bible():
    return {
        "story_summary": "A visual story.",
        "style": {"id": "A1", "selection_reason_my": "ရှင်းလင်းစွာ မြင်နိုင်ရန် ရွေးထားသည်။", "palette": "black and white", "lighting": "clear light", "background": "sparse backgrounds"},
        "characters": [{"id": "char-001", "appearance_en": "A round-headed explorer.", "script_facts": "An explorer appears.", "design_choices": "A hat stabilizes the silhouette."}],
        "locations": [{"id": "loc-room", "name": "room", "features_en": [], "script_facts": "The story uses a room.", "design_choices": "No extra furnishings were invented."}],
        "scenes": [{"id": "scene-001", "order": 1, "location": "room", "location_id": "loc-room", "character_ids": ["char-001"], "visual_event": "The explorer observes the room."}],
        "props": [],
    }


def make_job(tmp_path: Path, count=21):
    folder = tmp_path / "job-h3"
    voice = folder / "voice_job"
    voice.mkdir(parents=True)
    texts = [f"beat {index}" for index in range(1, count + 1)]
    (folder / "job.json").write_text(json.dumps({"id": folder.name, "input": {"script": " ".join(texts), "genres": ["documentary"]}}, ensure_ascii=False), encoding="utf-8")
    (voice / "beats.json").write_text(json.dumps({"job_id": folder.name, "beats": [{"beat": index, "text": text, "start_seconds": index - 1, "end_seconds": index, "duration_seconds": 1, "sentence_ids": [f"s{index:03d}"]} for index, text in enumerate(texts, 1)]}, ensure_ascii=False), encoding="utf-8")
    (voice / "story_bible.json").write_text(json.dumps(bible(), ensure_ascii=False), encoding="utf-8")
    return folder


class FakeAdapter:
    def __init__(self, fail_on=None):
        self.calls = 0
        self.fail_on = fail_on

    def generate(self, prompt, **kwargs):
        self.calls += 1
        if self.calls == self.fail_on:
            raise RuntimeError("synthetic provider failure")
        marker = prompt.split("BEATS = ", 1)[1]
        rows = json.loads(marker)
        return {"text": json.dumps({"prompts": [{"beat": row["beat"], "scene_id": "scene-001", "shot_type": "character", "visible_character_ids": ["char-001"], "visible_prop_ids": [], "visible_location_feature_ids": [], "prop_state_changes": [], "content": f"Show the scene for beat {row['beat']}"} for row in rows]})}


def test_reader_uses_published_mode_not_global_stub_default(tmp_path):
    folder = make_job(tmp_path, 2)
    adapter = FakeAdapter()
    build_flow_prompts_for_job(folder, adapter=adapter, config={"stub_mode": False, "model": "live-model"})

    live_view = read_flow_prompts_for_job(folder, config={"stub_mode": True, "model": "stub-model"})
    assert live_view["ready"] is True
    assert live_view["mode"] == "live"
    assert live_view["model"] == "live-model"

    build_flow_prompts_for_job(folder, config={"stub_mode": True, "model": "stub-model"})
    stub_view = read_flow_prompts_for_job(folder, config={"stub_mode": False, "model": "live-model"})
    assert stub_view["ready"] is True
    assert stub_view["mode"] == "stub"
    assert stub_view["model"] == "stub-model"


def test_reader_rejects_stale_or_partial_published_output(tmp_path):
    folder = make_job(tmp_path, 2)
    build_flow_prompts_for_job(folder, config={"stub_mode": True, "model": "stub-model"})
    path = folder / "voice_job" / "flow_prompts.json"
    artifact = json.loads(path.read_text(encoding="utf-8"))
    artifact["mode"] = "live"
    path.write_text(json.dumps(artifact, ensure_ascii=False), encoding="utf-8")
    assert read_flow_prompts_for_job(folder, config={"stub_mode": True})["ready"] is False

    artifact["mode"] = "stub"
    artifact["batches"][0]["status"] = "in_progress"
    path.write_text(json.dumps(artifact, ensure_ascii=False), encoding="utf-8")
    partial_view = read_flow_prompts_for_job(folder, config={"stub_mode": True})
    assert partial_view["ready"] is False


class RecordingAdapter(FakeAdapter):
    def __init__(self, fail_on=None):
        super().__init__(fail_on=fail_on)
        self.requests = []

    def generate(self, prompt, **kwargs):
        self.requests.append(prompt)
        return super().generate(prompt, **kwargs)


def _rows_from_request(prompt):
    return json.loads(prompt.split("BEATS = ", 1)[1].split("\n", 1)[0])


def test_gemini_sdk_prepares_h2_and_h3_schemas_without_transport():
    pytest.importorskip("google.genai")
    from google.genai import types
    from google.genai import _transformers

    for schema in (RESPONSE_SCHEMA, FLOW_RESPONSE_SCHEMA):
        config = types.GenerateContentConfig(
            responseMimeType="application/json",
            responseSchema=schema,
            maxOutputTokens=8000,
            thinkingConfig=types.ThinkingConfig(thinkingBudget=0),
        )
        converted = _transformers.t_schema(None, config.response_schema)
        assert converted is not None


def test_request_exposes_scene_location_feature_ids_and_fake_can_copy_them(tmp_path):
    folder = make_job(tmp_path, 2)
    guide = bible()
    guide["locations"] = [
        {"id": "loc-a", "name": "first place", "features_en": ["A clock."], "script_facts": "First place.", "design_choices": "Clock."},
        {"id": "loc-b", "name": "second place", "features_en": ["A locker."], "script_facts": "Second place.", "design_choices": "Locker."},
    ]
    guide["scenes"] = [
        {"id": "scene-001", "order": 1, "location": "first place", "location_id": "loc-a", "character_ids": ["char-001"], "visual_event": "The explorer arrives at the first place."},
        {"id": "scene-002", "order": 2, "location": "second place", "location_id": "loc-b", "character_ids": ["char-001"], "visual_event": "The explorer arrives at the second place."},
    ]
    (folder / "voice_job" / "story_bible.json").write_text(json.dumps(guide, ensure_ascii=False), encoding="utf-8")
    requests = []

    class RequestCopyAdapter:
        calls = 0

        def generate(self, prompt, **kwargs):
            self.calls += 1
            requests.append(prompt)
            context = json.loads(prompt.split("VISUAL_GUIDE = ", 1)[1].split("\nCONTINUITY_LAST_THREE_ACCEPTED", 1)[0])
            scenes = {scene["id"]: scene for scene in context["scenes"]}
            assert scenes["scene-001"]["allowed_location_feature_ids"] == ["scene-001:0"]
            assert scenes["scene-002"]["allowed_location_feature_ids"] == ["scene-002:0"]
            return {"text": json.dumps({"prompts": [{"beat": row["beat"], "scene_id": "scene-001", "shot_type": "character", "visible_character_ids": ["char-001"], "visible_prop_ids": [], "visible_location_feature_ids": ["scene-001:0"], "prop_state_changes": [], "content": "The explorer arrives."} for row in json.loads(prompt.split("BEATS = ", 1)[1])]})}

    adapter = RequestCopyAdapter()
    result = build_flow_prompts_for_job(folder, adapter=adapter, config={"stub_mode": False, "flow_validation_retries": 0})
    assert adapter.calls == 1
    assert len(requests) == 1
    assert result["completed_batches"] == 1


def test_zero_validation_retries_make_one_call_and_preserve_existing_output(tmp_path):
    folder = make_job(tmp_path, 1)
    path = folder / "voice_job" / "flow_prompts.json"
    original = b'{"sentinel":"keep"}'
    path.write_bytes(original)

    class InvalidAdapter:
        calls = 0

        def generate(self, prompt, **kwargs):
            self.calls += 1
            return {"text": '{"prompts": [{"beat": 999}]}' }

    adapter = InvalidAdapter()
    with pytest.raises(ValueError, match="beat IDs"):
        build_flow_prompts_for_job(folder, adapter=adapter, config={"stub_mode": False, "flow_validation_retries": 0})
    assert adapter.calls == 1
    assert path.read_bytes() == original



def test_writer_supplies_standalone_style_and_framing_to_artifact(tmp_path):
    folder = make_job(tmp_path, 2)
    guide = bible()
    guide["characters"][0]["appearance_en"] = "A traveller with a distinctive red scarf and round hat."
    guide["props"] = [{"id": "prop-key", "name": "key", "appearance_en": "A small old brass key.", "script_facts": "The story includes a key.", "design_choices": "The brass shape stays stable."}]
    guide["scenes"] = [
        {"id": "scene-001", "order": 1, "location": "room", "location_id": "loc-room", "character_ids": ["char-001"], "visual_event": "The traveller studies the key."},
        {"id": "scene-002", "order": 2, "location": "table", "location_id": "loc-room", "character_ids": [], "visual_event": "The key rests alone on the table."},
    ]
    (folder / "job.json").write_text(json.dumps({"id": folder.name, "input": {"script": "beat 1 beat 2", "genres": ["mystery"]}}, ensure_ascii=False), encoding="utf-8")
    beats = json.loads((folder / "voice_job" / "beats.json").read_text(encoding="utf-8"))
    beats["beats"][0]["text"] = "The traveller studies the key."
    beats["beats"][1]["text"] = "The key rests alone on the table."
    (folder / "job.json").write_text(json.dumps({"id": folder.name, "input": {"script": "The traveller studies the key. The key rests alone on the table.", "genres": ["mystery"]}}, ensure_ascii=False), encoding="utf-8")
    (folder / "voice_job" / "beats.json").write_text(json.dumps(beats, ensure_ascii=False), encoding="utf-8")
    (folder / "voice_job" / "story_bible.json").write_text(json.dumps(guide, ensure_ascii=False), encoding="utf-8")

    class MinimalAdapter:
        def generate(self, prompt, **kwargs):
            rows = _rows_from_request(prompt)
            decisions = []
            for row in rows:
                if row["beat"] == 2:
                    decisions.append({"beat": 2, "shot_type": "object", "visible_character_ids": [], "visible_prop_ids": ["prop-key"], "prop_state_changes": [], "content": "The important object rests alone on the table."})
                else:
                    decisions.append({"beat": row["beat"], "shot_type": "character", "visible_character_ids": ["char-001"], "visible_prop_ids": [], "prop_state_changes": [], "content": "The traveller studies the room."})
            return {"text": json.dumps({"prompts": [dict({"beat": row["beat"], "scene_id": f"scene-{row['beat']:03d}", "visible_location_feature_ids": []}, **decision) for row, decision in zip(rows, decisions)]})}

    build_flow_prompts_for_job(folder, adapter=MinimalAdapter(), config={"stub_mode": False})
    saved = json.loads((folder / "voice_job" / "flow_prompts.json").read_text(encoding="utf-8"))
    prompts = [item["prompt"] for item in saved["batches"][0]["prompts"]]
    assert "16:9 landscape" in prompts[0]
    assert "Simple black-and-white stick figures" in prompts[0]
    assert "distinctive scarf" in prompts[0]
    assert "red scarf" not in prompts[0]
    assert "16:9 landscape" in prompts[1]
    assert "Object-only shot" in prompts[1]
    assert "red scarf" not in prompts[1]
    assert "hands" in prompts[1]


def test_second_batch_receives_exactly_last_three_accepted_beats(tmp_path):
    folder = make_job(tmp_path, 21)
    adapter = RecordingAdapter()
    build_flow_prompts_for_job(folder, adapter=adapter, config={"stub_mode": False})

    assert len(adapter.requests) == 2
    continuity = json.loads(adapter.requests[1].split("CONTINUITY_LAST_THREE_ACCEPTED = ", 1)[1].split("\nACCEPTED_PROP_STATE", 1)[0])
    assert [item["beat"] for item in continuity] == [18, 19, 20]


class RepeatedBoundaryAdapter(RecordingAdapter):
    def generate(self, prompt, **kwargs):
        self.requests.append(prompt)
        self.calls += 1
        rows = _rows_from_request(prompt)
        prompts = []
        for row in rows:
            text = "repeat shot" if (self.calls == 1 and row["beat"] >= 18) or (row["beat"] == 21) else f"unique shot {row['beat']}"
            prompts.append({"beat": row["beat"], "scene_id": "scene-001", "shot_type": "character", "visible_character_ids": ["char-001"], "visible_prop_ids": [], "visible_location_feature_ids": [], "prop_state_changes": [], "content": text})
        return {"text": json.dumps({"prompts": prompts})}


def test_fourth_identical_shot_is_rejected_across_batch_boundary(tmp_path):
    folder = make_job(tmp_path, 21)
    adapter = RepeatedBoundaryAdapter()
    with pytest.raises(ValueError, match="four consecutive identical shots"):
        build_flow_prompts_for_job(folder, adapter=adapter, config={"stub_mode": False})
    assert adapter.calls == 3
    saved = json.loads((folder / "voice_job" / "flow_prompts.json").read_text(encoding="utf-8"))
    assert saved["completed_batches"] == 1


class RetryAdapter(RecordingAdapter):
    def __init__(self, invalid_calls):
        super().__init__()
        self.invalid_calls = set(invalid_calls)

    def generate(self, prompt, **kwargs):
        self.requests.append(prompt)
        self.calls += 1
        rows = _rows_from_request(prompt)
        if self.calls in self.invalid_calls:
            return {"text": '{"prompts": [{"beat": 999, "prompt": "invalid"}]}' }
        return {"text": json.dumps({"prompts": [{"beat": row["beat"], "scene_id": "scene-001", "shot_type": "character", "visible_character_ids": ["char-001"], "visible_prop_ids": [], "visible_location_feature_ids": [], "prop_state_changes": [], "content": f"valid shot {row['beat']}"} for row in rows]})}


def test_invalid_second_batch_retries_once_only(tmp_path):
    folder = make_job(tmp_path, 21)
    adapter = RetryAdapter({2})
    result = build_flow_prompts_for_job(folder, adapter=adapter, config={"stub_mode": False})
    assert adapter.calls == 3
    assert result["completed_batches"] == 2
    assert "Validation feedback" in adapter.requests[2]


def test_exhausted_retry_then_resume_does_not_regenerate_batch_one(tmp_path):
    folder = make_job(tmp_path, 21)
    config = {"stub_mode": False}
    exhausted = RetryAdapter({2, 3})
    with pytest.raises(ValueError, match="beat IDs"):
        build_flow_prompts_for_job(folder, adapter=exhausted, config=config)
    assert exhausted.calls == 3
    partial = json.loads((folder / "voice_job" / "flow_prompts.json").read_text(encoding="utf-8"))
    assert partial["completed_batches"] == 1

    resumed = RetryAdapter(set())
    result = build_flow_prompts_for_job(folder, adapter=resumed, config=config)
    assert resumed.calls == 1
    assert result["completed_batches"] == 2




def _four_beat_fixture(tmp_path):
    folder = make_job(tmp_path, 4)
    texts = [
        "The traveller arrives at the old house.",
        "The traveller hesitates at the closed door.",
        "The traveller pushes the door with both hands.",
        "The old key lies on the ground beside the door.",
    ]
    (folder / "job.json").write_text(json.dumps({"id": folder.name, "input": {"script": " ".join(texts), "genres": ["mystery"]}}), encoding="utf-8")
    beats = json.loads((folder / "voice_job" / "beats.json").read_text(encoding="utf-8"))
    for item, text in zip(beats["beats"], texts):
        item["text"] = text
    (folder / "voice_job" / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    guide = bible()
    guide["characters"][0]["id"] = "traveller"
    guide["characters"][0]["appearance_en"] = "A traveller with a distinctive scarf and round hat."
    guide["props"] = [{"id": "key", "name": "old key", "appearance_en": "A small old brass key.", "script_facts": "The story includes a key.", "design_choices": "The brass shape stays consistent."}]
    guide["locations"] = [{"id": "loc-house", "name": "old house", "features_en": ["A red door."], "script_facts": "The story names the old house.", "design_choices": "The red door is the visual anchor."}]
    guide["scenes"] = [{"id": f"scene-{index:03d}", "order": index, "location": "old house", "location_id": "loc-house", "character_ids": ["traveller"] if index < 4 else [], "visual_event": text} for index, text in enumerate(texts, 1)]
    (folder / "voice_job" / "story_bible.json").write_text(json.dumps(guide, ensure_ascii=False), encoding="utf-8")
    return folder, texts


class VisibilityAdapter:
    def __init__(self, decisions):
        self.decisions = decisions
        self.calls = 0

    def generate(self, prompt, **kwargs):
        self.calls += 1
        rows = _rows_from_request(prompt)
        return {"text": json.dumps({"prompts": [dict({"beat": row["beat"], "scene_id": f"scene-{row['beat']:03d}", "visible_location_feature_ids": []}, **decision) for row, decision in zip(rows, [self.decisions[row["beat"]] for row in rows])]})}


def test_final_artifact_uses_only_per_beat_visibility_decisions(tmp_path):
    folder, _ = _four_beat_fixture(tmp_path)
    adapter = VisibilityAdapter({
        1: {"shot_type": "character", "visible_character_ids": ["traveller"], "visible_prop_ids": [], "prop_state_changes": [], "content": "The traveller arrives at the old house."},
        2: {"shot_type": "character", "visible_character_ids": ["traveller"], "visible_prop_ids": [], "prop_state_changes": [], "content": "The traveller hesitates at the closed door."},
        3: {"shot_type": "character", "visible_character_ids": ["traveller"], "visible_prop_ids": [], "prop_state_changes": [], "content": "The traveller pushes the closed door with both hands."},
        4: {"shot_type": "object", "visible_character_ids": [], "visible_prop_ids": ["key"], "prop_state_changes": [], "content": "The old key lies on the ground beside the door."},
    })
    result = build_flow_prompts_for_job(folder, adapter=adapter, config={"stub_mode": False})
    prompts = [item["prompt"] for item in result["batches"][0]["prompts"]]

    assert "key" not in prompts[0].lower() and "key" not in prompts[1].lower() and "key" not in prompts[2].lower()
    assert "exclude the traveller" not in " ".join(prompts[:3]).lower()
    assert "hesitates" in prompts[1]
    assert "both hands" in prompts[2]
    assert "old key" in prompts[3]
    assert "Visible stick figure character details" not in prompts[3]
    assert "Nobody visible" in prompts[3]


def test_empty_environment_shot_has_no_implicit_entities(tmp_path):
    folder, _ = _four_beat_fixture(tmp_path)
    adapter = VisibilityAdapter({
        1: {"shot_type": "environment", "visible_character_ids": [], "visible_prop_ids": [], "prop_state_changes": [], "content": "The empty hallway is silent."},
        2: {"shot_type": "environment", "visible_character_ids": [], "visible_prop_ids": [], "prop_state_changes": [], "content": "The empty hallway remains still."},
        3: {"shot_type": "environment", "visible_character_ids": [], "visible_prop_ids": [], "prop_state_changes": [], "content": "The closed doorway fills the frame."},
        4: {"shot_type": "environment", "visible_character_ids": [], "visible_prop_ids": [], "prop_state_changes": [], "content": "The bare ground lies beside the door."},
    })
    result = build_flow_prompts_for_job(folder, adapter=adapter, config={"stub_mode": False})
    assert all("old key" not in item["prompt"].lower() for item in result["batches"][0]["prompts"])
    assert all("Environment-only shot" in item["prompt"] for item in result["batches"][0]["prompts"])


def test_contradictory_object_visibility_retries_and_never_completes(tmp_path):
    folder, _ = _four_beat_fixture(tmp_path)
    contradictory = {index: {"shot_type": "object", "visible_character_ids": ["traveller"], "visible_prop_ids": ["key"], "prop_state_changes": [], "content": "The key is shown."} for index in range(1, 5)}
    adapter = VisibilityAdapter(contradictory)
    with pytest.raises(ValueError, match="object shot has conflicting visibility"):
        build_flow_prompts_for_job(folder, adapter=adapter, config={"stub_mode": False})
    assert adapter.calls == 2
    saved = json.loads((folder / "voice_job" / "flow_prompts.json").read_text(encoding="utf-8"))
    assert saved["completed_batches"] == 0




def test_location_features_survive_closeup_return_and_batch_boundary(tmp_path):
    folder = make_job(tmp_path, 21)
    guide = bible()
    guide["locations"] = [
        {"id": "loc-station-a", "name": "station", "features_en": ["A blue clock above the ticket window."], "script_facts": "The first station has a clock.", "design_choices": "The blue clock is a stable visual anchor."},
        {"id": "loc-station-b", "name": "station", "features_en": ["A row of luggage lockers."], "script_facts": "The second station is distinct.", "design_choices": "The lockers distinguish this place."},
    ]
    guide["scenes"] = [
        {"id": "scene-001", "order": 1, "location": "station", "location_id": "loc-station-a", "character_ids": ["char-001"], "visual_event": "The guard enters the first station."},
        *[{"id": f"scene-{index:03d}", "order": index, "location": "station", "location_id": "loc-station-b", "character_ids": [], "visual_event": f"Intervening event {index}."} for index in range(2, 21)],
        {"id": "scene-021", "order": 21, "location": "station", "location_id": "loc-station-a", "character_ids": ["char-001"], "visual_event": "The guard returns to the first station."},
    ]
    (folder / "voice_job" / "story_bible.json").write_text(json.dumps(guide, ensure_ascii=False), encoding="utf-8")

    class LocationAdapter(RecordingAdapter):
        def generate(self, prompt, **kwargs):
            self.requests.append(prompt)
            self.calls += 1
            rows = _rows_from_request(prompt)
            decisions = []
            for row in rows:
                number = row["beat"]
                scene_id = f"scene-{number:03d}"
                if number in {1, 21}:
                    features = [f"{scene_id}:0"]
                    content = "The guard is at the station with the blue clock above the ticket window."
                elif number == 2:
                    features = []
                    content = "A tight close-up of the guard's hands on a ticket."
                else:
                    features = []
                    content = f"Intervening event {number}."
                decisions.append({"beat": number, "scene_id": scene_id, "shot_type": "character", "visible_character_ids": ["char-001"], "visible_prop_ids": [], "visible_location_feature_ids": features, "prop_state_changes": [], "content": content})
            return {"text": json.dumps({"prompts": decisions})}

    adapter = LocationAdapter()
    result = build_flow_prompts_for_job(folder, adapter=adapter, config={"stub_mode": False})
    saved = json.loads((folder / "voice_job" / "flow_prompts.json").read_text(encoding="utf-8"))
    prompts = {item["beat"]: item["prompt"] for batch in saved["batches"] for item in batch["prompts"]}
    assert "A blue clock above the ticket window." in prompts[1]
    assert "A blue clock above the ticket window." not in prompts[2]
    assert "A blue clock above the ticket window." not in prompts[10]
    assert "A blue clock above the ticket window." in prompts[21]
    assert "A row of luggage lockers." not in prompts[1]
    assert len(saved["batches"]) == 2
    assert result["completed_batches"] == 2


def test_location_scene_and_cross_location_feature_selections_are_rejected(tmp_path):
    folder = make_job(tmp_path, 1)
    guide = bible()
    guide["locations"] = [
        {"id": "loc-a", "name": "station", "features_en": ["A clock."], "script_facts": "A station exists.", "design_choices": "The clock anchors it."},
        {"id": "loc-b", "name": "station", "features_en": ["A locker."], "script_facts": "Another station exists.", "design_choices": "The locker distinguishes it."},
    ]
    guide["scenes"] = [{"id": "scene-001", "order": 1, "location": "station", "location_id": "loc-a", "character_ids": ["char-001"], "visual_event": "The guard enters."}]
    (folder / "voice_job" / "story_bible.json").write_text(json.dumps(guide, ensure_ascii=False), encoding="utf-8")

    class BadLocationAdapter:
        def __init__(self, scene_id, feature_id): self.scene_id, self.feature_id, self.calls = scene_id, feature_id, 0
        def generate(self, prompt, **kwargs):
            self.calls += 1
            return {"text": json.dumps({"prompts": [{"beat": 1, "scene_id": self.scene_id, "shot_type": "character", "visible_character_ids": ["char-001"], "visible_prop_ids": [], "visible_location_feature_ids": [self.feature_id], "content": "The guard enters."}]})}

    with pytest.raises(ValueError, match="unknown scene"):
        build_flow_prompts_for_job(folder, adapter=BadLocationAdapter("scene-missing", "scene-missing:0"), config={"stub_mode": False})
    with pytest.raises(ValueError, match="unknown location feature"):
        build_flow_prompts_for_job(folder, adapter=BadLocationAdapter("scene-001", "scene-001:1"), config={"stub_mode": False})
    with pytest.raises(ValueError, match="allowed feature IDs"):
        build_flow_prompts_for_job(folder, adapter=BadLocationAdapter("scene-001", "scene-002:0"), config={"stub_mode": False, "flow_validation_retries": 0})


def test_stub_writes_batches_of_twenty_without_adapter_calls(tmp_path):
    folder = make_job(tmp_path, 21)
    adapter = FakeAdapter()
    result = build_flow_prompts_for_job(folder, adapter=adapter, config={"stub_mode": True})

    assert adapter.calls == 0
    assert result["completed_batches"] == 2
    assert [batch["start_beat"] for batch in result["batches"]] == [1, 21]
    assert len(result["batches"][0]["prompts"]) == BATCH_SIZE
    assert (folder / "voice_job" / "flow_prompts.json").is_file()


def test_live_generation_is_sequential_and_cache_hits(tmp_path):
    folder = make_job(tmp_path, 21)
    adapter = FakeAdapter()
    config = {"stub_mode": False, "model": "fake-model"}

    first = build_flow_prompts_for_job(folder, adapter=adapter, config=config)
    second = build_flow_prompts_for_job(folder, adapter=adapter, config=config)

    assert adapter.calls == 2
    assert second == first
    assert all(item["status"] == "completed" for item in first["batches"])


def test_failed_batch_leaves_completed_batches_and_resumes(tmp_path):
    folder = make_job(tmp_path, 21)
    config = {"stub_mode": False, "model": "fake-model"}
    with pytest.raises(RuntimeError, match="synthetic provider failure"):
        build_flow_prompts_for_job(folder, adapter=FakeAdapter(fail_on=2), config=config)

    partial = json.loads((folder / "voice_job" / "flow_prompts.json").read_text(encoding="utf-8"))
    assert partial["completed_batches"] == 1
    assert len(partial["batches"]) == 1

    adapter = FakeAdapter()
    result = build_flow_prompts_for_job(folder, adapter=adapter, config=config)
    assert adapter.calls == 1
    assert result["completed_batches"] == 2


def test_cache_invalidates_when_script_or_bible_changes(tmp_path):
    folder = make_job(tmp_path, 1)
    adapter = FakeAdapter()
    config = {"stub_mode": False, "model": "fake-model"}
    first = build_flow_prompts_for_job(folder, adapter=adapter, config=config)
    job_path = folder / "job.json"
    job = json.loads(job_path.read_text(encoding="utf-8"))
    job["input"]["script"] += " new"
    job_path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="does not match"):
        build_flow_prompts_for_job(folder, adapter=adapter, config=config)

    job["input"]["script"] = "beat 1"
    job_path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    guide = bible()
    guide["style"]["id"] = "A2"
    (folder / "voice_job" / "story_bible.json").write_text(json.dumps(guide, ensure_ascii=False), encoding="utf-8")
    second = build_flow_prompts_for_job(folder, adapter=adapter, config=config)
    assert second["cache_key"] != first["cache_key"]
    assert adapter.calls == 2


def test_missing_or_wrong_job_artifacts_are_rejected(tmp_path):
    folder = make_job(tmp_path, 1)
    beats_path = folder / "voice_job" / "beats.json"
    beats = json.loads(beats_path.read_text(encoding="utf-8"))
    beats["job_id"] = "different-job"
    beats_path.write_text(json.dumps(beats), encoding="utf-8")
    with pytest.raises(ValueError, match="different job"):
        build_flow_prompts_for_job(folder, config={"stub_mode": True})

    beats["job_id"] = folder.name
    beats["beats"][0]["text"] = "wrong story"
    beats_path.write_text(json.dumps(beats), encoding="utf-8")
    with pytest.raises(ValueError, match="does not match"):
        build_flow_prompts_for_job(folder, config={"stub_mode": True})


def test_invalid_provider_batch_is_rejected_without_marking_complete(tmp_path):
    folder = make_job(tmp_path, 1)
    class BadAdapter:
        def generate(self, prompt, **kwargs):
            return {"text": '{"prompts": [{"beat": 99, "prompt": "wrong"}]}' }

    with pytest.raises(ValueError, match="beat IDs"):
        build_flow_prompts_for_job(folder, adapter=BadAdapter(), config={"stub_mode": False})
    saved = json.loads((folder / "voice_job" / "flow_prompts.json").read_text(encoding="utf-8"))
    assert saved["completed_batches"] == 0
