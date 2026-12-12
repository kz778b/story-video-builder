import json
from pathlib import Path

import pytest

from app.flow_prompts import BATCH_SIZE, build_flow_prompts_for_job


def bible():
    return {
        "story_summary": "A visual story.",
        "style": {"id": "A1", "selection_reason_my": "ရှင်းလင်းစွာ မြင်နိုင်ရန် ရွေးထားသည်။", "palette": "black and white", "lighting": "clear light", "background": "sparse backgrounds"},
        "characters": [{"id": "char-001", "appearance_en": "A round-headed explorer.", "script_facts": "An explorer appears.", "design_choices": "A hat stabilizes the silhouette."}],
        "scenes": [{"id": "scene-001", "order": 1, "location": "room", "character_ids": ["char-001"], "visual_event": "The explorer observes the room."}],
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
        return {"text": json.dumps({"prompts": [{"beat": row["beat"], "prompt": f"Prompt for beat {row['beat']}; no text, no letters, no numbers, no watermark"} for row in rows]})}


class RecordingAdapter(FakeAdapter):
    def __init__(self, fail_on=None):
        super().__init__(fail_on=fail_on)
        self.requests = []

    def generate(self, prompt, **kwargs):
        self.requests.append(prompt)
        return super().generate(prompt, **kwargs)


def _rows_from_request(prompt):
    return json.loads(prompt.split("BEATS = ", 1)[1].split("\n", 1)[0])


def test_writer_supplies_standalone_style_and_framing_to_artifact(tmp_path):
    folder = make_job(tmp_path, 2)
    guide = bible()
    guide["characters"][0]["appearance_en"] = "A traveller with a distinctive red scarf and round hat."
    guide["props"] = [{"id": "prop-key", "name": "key", "appearance_en": "A small old brass key.", "script_facts": "The story includes a key.", "design_choices": "The brass shape stays stable."}]
    guide["scenes"] = [
        {"id": "scene-001", "order": 1, "location": "room", "character_ids": ["char-001"], "visual_event": "The traveller studies the key."},
        {"id": "scene-002", "order": 2, "location": "table", "character_ids": [], "visual_event": "The key rests alone on the table."},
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
            return {"text": json.dumps({"prompts": [{"beat": row["beat"], "prompt": "Show the described event."} for row in rows]})}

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
    continuity = json.loads(adapter.requests[1].split("CONTINUITY_LAST_THREE_ACCEPTED = ", 1)[1].split("\nBEATS", 1)[0])
    assert [item["beat"] for item in continuity] == [18, 19, 20]


class RepeatedBoundaryAdapter(RecordingAdapter):
    def generate(self, prompt, **kwargs):
        self.requests.append(prompt)
        self.calls += 1
        rows = _rows_from_request(prompt)
        prompts = []
        for row in rows:
            text = "repeat shot" if (self.calls == 1 and row["beat"] >= 18) or (row["beat"] == 21) else f"unique shot {row['beat']}"
            prompts.append({"beat": row["beat"], "prompt": text})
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
        return {"text": json.dumps({"prompts": [{"beat": row["beat"], "prompt": f"valid shot {row['beat']}"} for row in rows]})}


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
