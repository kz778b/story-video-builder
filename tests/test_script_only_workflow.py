"""Script-only creation, H2 auto-genre, real duration labels, unified style."""
import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.jobs import JobStore
from app.main import _voice_fields, app
from app.media import mp3_duration_seconds
from app.story_bible import (
    CHARACTER_STYLE_TEXT,
    SCENE_STYLE_TEXT,
    STYLE_ID,
    _prompt,
    build_story_bible_for_job,
)

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"
MYSTERY_SCRIPT = ("One night in a dark village a secret ghost appeared near the river. "
                  "Nobody knew the mystery behind the old house, and a hidden murder frightened everyone.")

client = TestClient(app)


def _wait_for_gate(job_id: str) -> dict:
    for _ in range(100):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] not in {"queued", "running"}:
            return job
        time.sleep(0.02)
    return job


def test_script_only_create_reaches_voice_gate_preserving_script():
    # Legacy presentation/style fields are accepted and ignored (no 422).
    response = client.post("/api/jobs", json={"script": MYSTERY_SCRIPT, "presentation": "history", "style_id": "A5"})
    assert response.status_code == 202
    job = response.json()
    assert "flow_style" not in job and "presentation" not in job["input"] and "style_id" not in job["input"]
    assert job["input"]["script"] == MYSTERY_SCRIPT
    assert job["input"]["genres"] == []
    assert job["input"]["duration_minutes"] is None
    assert job["input"].get("topic") is None
    job = _wait_for_gate(job["id"])
    assert job["status"] == "waiting_for_approval"
    assert job["approval"]["stage"] == "voice"
    # No fake duration before any upload.
    assert job["duration_source"] is None
    assert job["duration_seconds"] is None
    assert "မသိရသေးပါ" in job["duration_label_my"]
    chunks = client.get(f"/api/jobs/{job['id']}/voice/chunks/download")
    assert chunks.status_code == 200


def test_legacy_caller_with_genres_duration_topic_still_works():
    response = client.post("/api/jobs", json={
        "presentation": "theory",
        "genres": ["Folklore"], "duration_minutes": 3, "topic": "ခေါင်းစဉ်",
        "script": MYSTERY_SCRIPT})
    assert response.status_code == 202
    job = _wait_for_gate(response.json()["id"])
    assert job["input"]["genres"] == ["Folklore"]
    assert job["input"]["duration_minutes"] == 3
    assert job["input"]["topic"] == "ခေါင်းစဉ်"


def test_h2_auto_genre_stub_and_prompt(tmp_path):
    store = JobStore(tmp_path)
    auto = store.create({"script": MYSTERY_SCRIPT, "genres": [], "duration_minutes": None, "topic": None})
    bible = build_story_bible_for_job(tmp_path / auto["id"], config={"stub_mode": True, "model": "stub"})
    assert bible["genre_mode"] == "auto"
    assert any("Mystery" in label for label in bible["inferred_genres"])
    assert bible["style"]["id"] == STYLE_ID  # the one unified style
    assert "dim" in bible["style"]["lighting"].lower()  # mood from inferred tone

    prompt = _prompt(MYSTERY_SCRIPT, [])
    assert "Infer the genre and tone" in prompt and "inferred_genres" in prompt
    user_prompt = _prompt(MYSTERY_SCRIPT, ["Mystery"])
    assert 'Genres: ["Mystery"]' in user_prompt

    manual = store.create({"script": MYSTERY_SCRIPT, "genres": ["Mystery"], "duration_minutes": 5, "topic": None})
    manual_bible = build_story_bible_for_job(tmp_path / manual["id"], config={"stub_mode": True, "model": "stub"})
    assert manual_bible["genre_mode"] == "user"
    assert "inferred_genres" not in manual_bible
    assert manual_bible["cache_key"] != bible["cache_key"]


def test_unified_stickman_texts():
    # Locked storybook texts: large-head stickman characters inside a richly
    # detailed world; the no-character scene text excludes figures.
    assert "very large white round" in CHARACTER_STYLE_TEXT
    assert "era-accurate costumes" in CHARACTER_STYLE_TEXT
    assert "richly detailed" in SCENE_STYLE_TEXT
    for word in ("stickman", "stick figure", "person", "people", "human"):
        assert word not in SCENE_STYLE_TEXT.lower()
    assert SCENE_STYLE_TEXT.rstrip(" .").endswith("no characters")
    assert json.dumps({"id": STYLE_ID}) == '{"id": "stickman"}'
    from app.story_bible import LOCKED_FLOW_HEADER
    assert LOCKED_FLOW_HEADER.startswith("Clean digital storybook illustration")
    assert LOCKED_FLOW_HEADER.endswith("Scene: ")


def _h3_folder(tmp_path: Path, genres):
    folder = tmp_path / "job-h3-auto"
    voice = folder / "voice_job"
    voice.mkdir(parents=True)
    bible = {
        "story_summary": "A visual story.",
        "style": {"id": "A1", "selection_reason_my": "ရှင်းလင်းစွာ မြင်နိုင်ရန် ရွေးထားသည်။", "palette": "black and white", "lighting": "clear light", "background": "sparse backgrounds"},
        "characters": [{"id": "char-001", "appearance_en": "A round-headed explorer in a green jacket.", "script_facts": "An explorer appears.", "design_choices": "A hat stabilizes the silhouette."}],
        "locations": [{"id": "loc-room", "name": "room", "features_en": [], "script_facts": "The story uses a room.", "design_choices": "No extra furnishings were invented."}],
        "scenes": [{"id": "scene-001", "order": 1, "location": "room", "location_id": "loc-room", "character_ids": ["char-001"], "visual_event": "The explorer observes the room."}],
        "props": [],
    }
    (folder / "job.json").write_text(json.dumps(
        {"id": folder.name, "input": {"script": "beat 1. beat 2.", "genres": genres}}, ensure_ascii=False), encoding="utf-8")
    beats = [{"beat": i, "text": f"beat {i}.", "start_seconds": i - 1, "end_seconds": i,
              "duration_seconds": 1, "sentence_ids": [f"s{i:03d}"]} for i in (1, 2)]
    (voice / "beats.json").write_text(json.dumps({"job_id": folder.name, "beats": beats}), encoding="utf-8")
    (voice / "story_bible.json").write_text(json.dumps(bible, ensure_ascii=False), encoding="utf-8")
    return folder


def test_h3_input_accepts_script_only_job(tmp_path):
    from app.flow_prompts import _input
    folder = _h3_folder(tmp_path, [])
    _, genres, _, _, _ = _input(folder)
    assert genres == []


def _synthetic_mp3(path: Path, frames: int = 100) -> float:
    # MPEG1 Layer III, 128 kbps, 44100 Hz, no padding: 417-byte frames.
    header = bytes([0xFF, 0xFB, 0x90, 0x00])
    frame = header + b"\x00" * (417 - 4)
    path.write_bytes(frame * frames)
    return frames * 1152 / 44100


def test_mp3_duration_measured_and_timing_fallback(tmp_path):
    voice = tmp_path / "job-x" / "voice_job"
    voice.mkdir(parents=True)
    expected = _synthetic_mp3(voice / "narration.mp3")
    measured = mp3_duration_seconds(voice / "narration.mp3")
    assert measured is not None and abs(measured - expected) < 0.01

    fields = _voice_fields(tmp_path / "job-x")
    assert fields["duration_source"] == "mp3"
    assert fields["duration_seconds"] == measured
    assert fields["duration_label_my"].startswith("MP3 duration")

    # Timing-only folder: labelled timing duration, never claimed as measured.
    timing_voice = tmp_path / "job-y" / "voice_job"
    timing_voice.mkdir(parents=True)
    (timing_voice / "status.json").write_text(json.dumps({"chunks": [
        {"sentence_id": "s001", "start_seconds": 0.0, "end_seconds": 2.5, "duration_seconds": 2.5, "pause_after_seconds": 0},
        {"sentence_id": "s002", "start_seconds": 2.5, "end_seconds": 7.25, "duration_seconds": 4.75, "pause_after_seconds": 0},
    ]}), encoding="utf-8")
    timing_fields = _voice_fields(tmp_path / "job-y")
    assert timing_fields["duration_source"] == "timing"
    assert timing_fields["duration_seconds"] == 7.25
    assert timing_fields["duration_label_my"].startswith("Timing duration")
    assert not timing_fields["duration_label_my"].startswith("MP3")


def test_script_only_form_without_style_picker_or_previews():
    index_html = (STATIC / "index.html").read_text(encoding="utf-8")
    app_js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert 'id="genre-chips"' not in index_html
    assert 'id="duration"' not in index_html
    assert 'id="topic"' not in index_html
    assert 'id="script"' in index_html and "Create job" in index_html
    assert "duration_minutes" not in app_js and "genre-chip" not in app_js
    assert "presentation: choice.presentation" not in app_js and "style_id: choice.id" not in app_js
    assert "PRESENTATION_CHOICES" not in app_js
    assert 'id="form-style-picker"' not in index_html and 'id="style-dialog"' not in index_html
    assert "/static/style-previews/" not in app_js and "stickman-video-director" not in app_js
    assert not (STATIC / "style-previews").exists()


def test_create_ignores_legacy_style_fields_and_needs_none():
    from app.main import store as main_store
    # No style/presentation is required any more; legacy values (including
    # contradictory pairs) are simply ignored, never a 422, never stored.
    a = client.post("/api/jobs", json={"script": MYSTERY_SCRIPT})
    b = client.post("/api/jobs", json={"script": MYSTERY_SCRIPT + " အခြားဇာတ်လမ်း။", "presentation": "history", "style_id": "A5"})
    c = client.post("/api/jobs", json={"script": MYSTERY_SCRIPT, "presentation": "theory", "style_id": "A5"})
    assert a.status_code == 202 and b.status_code == 202 and c.status_code == 202
    for created in (a.json(), b.json(), c.json()):
        assert "flow_style" not in created
        assert "style_id" not in created["input"] and "presentation" not in created["input"]
        detail = client.get(f"/api/jobs/{created['id']}").json()
        assert detail["flow_style_id"] == STYLE_ID
        assert "flow_selected_style" not in detail and "flow_style_options" not in detail
        # Creation alone generated nothing.
        assert not (main_store.path(created["id"]) / "voice_job" / "flow_prompts.json").exists()

    # The compat PUT is a no-op: 200, nothing persisted, nothing generated.
    changed = client.put(f"/api/jobs/{a.json()['id']}/flow-style", json={"style_id": "A5"})
    assert changed.status_code == 200 and changed.json()["deprecated"] is True
    assert not (main_store.path(a.json()["id"]) / "voice_job" / "flow_prompts.json").exists()


def test_create_with_any_legacy_style_value_is_accepted_and_ignored():
    for value in ("Z9", "a2", "stickman", "A1", "A2", "B9", "B1", "A5"):
        response = client.post("/api/jobs", json={"script": MYSTERY_SCRIPT, "style_id": value})
        assert response.status_code == 202, value
        assert "flow_style" not in response.json()
    for presentation in ("theory", "history", "comedy"):
        response = client.post("/api/jobs", json={"script": MYSTERY_SCRIPT, "presentation": presentation})
        assert response.status_code == 202, presentation


def test_unified_treatment_reaches_h2_and_h3_prompt():
    from app.flow_prompts import _batch_prompt, _style_header
    from app.story_bible import _style_guidance

    guidance = _style_guidance()
    assert f'style.id "{STYLE_ID}"' in guidance
    assert CHARACTER_STYLE_TEXT in guidance and SCENE_STYLE_TEXT in guidance
    assert "MUST use exactly" not in guidance
    assert "Do not invent mechanisms, evidence, conclusions or story events" in guidance

    bible = {"style": {"id": "A7", "palette": "muted sage and ivory", "lighting": "dim vintage light",
                        "background": "richly drawn vintage street"}}
    from app.story_bible import LOCKED_FLOW_HEADER
    assert _style_header(bible, has_character=True) == LOCKED_FLOW_HEADER
    assert _style_header(bible, has_character=False) == LOCKED_FLOW_HEADER
    prompt = _prompt(MYSTERY_SCRIPT, [])
    assert "MUST use exactly" not in prompt and CHARACTER_STYLE_TEXT in prompt
    batch = _batch_prompt([], {"characters": [], "props": [], "locations": [], "scenes": [],
                               "style": {"id": "B1", "palette": "p", "lighting": "l", "background": "b"}}, [])
    assert "Content direction:" in batch and "do not invent" in batch
    assert '"id": "stickman"' in batch  # legacy bible style normalized in context
