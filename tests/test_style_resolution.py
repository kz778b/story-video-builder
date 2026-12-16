"""Unified stickman style resolution (presets removed).

Formerly covered the B1 KeyError in preset resolution. Presets no longer
exist: every job resolves to the single canonical stickman style, and any
legacy saved ``flow_style`` preset in job.json (known or unknown) is
ignored rather than crashing or changing the output.
"""
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import main
from app.jobs import JobStore
from app.llm import LLM
from app.main import app
from app.story_bible import (
    CHARACTER_STYLE_TEXT,
    LOCKED_FLOW_HEADER,
    SCENE_STYLE_TEXT,
    STYLE_ID,
    STYLE_REASON_MY,
    approve_visual_bible_for_job,
    build_story_bible_for_job,
)
from app.stages import image_prompts as image_prompts_stage
from test_story_bible import live_payload

SCRIPT = "beat 1. beat 2."
TEXTS = ["beat 1.", "beat 2."]


def _make_job(tmp_path, store, legacy_style_id=None):
    state = store.create({"script": SCRIPT})
    folder = tmp_path / "jobs" / state["id"]
    voice = folder / "voice_job"
    voice.mkdir(parents=True, exist_ok=True)
    (voice / "chunks.json").write_text(json.dumps({
        "job_id": state["id"], "voice": "test",
        "chunks": [{"id": f"s{i:03d}", "sentence_id": f"s{i:03d}", "text": text}
                   for i, text in enumerate(TEXTS, 1)],
    }, ensure_ascii=False), encoding="utf-8")
    (voice / "status.json").write_text(json.dumps({
        "job_id": state["id"], "state": "completed",
        "chunks": [{"id": f"s{i:03d}", "sentence_id": f"s{i:03d}", "text": text,
                    "duration_seconds": 1, "start_seconds": i - 1, "end_seconds": i,
                    "pause_after_seconds": 0}
                   for i, text in enumerate(TEXTS, 1)],
    }, ensure_ascii=False), encoding="utf-8")
    if legacy_style_id is not None:
        # Simulate an old job.json written by the removed preset system.
        saved = store.load(state["id"])
        saved["flow_style"] = {"preset_id": legacy_style_id,
                               "preset_version": "h2-presets-v3", "updated_at": "2026-01-01T00:00:00"}
        store.save(saved)
    return store.load(state["id"]), folder


class _BibleAdapter:
    """Fake live adapter returning a valid bible (legacy id normalized)."""

    def __init__(self, style_id=STYLE_ID):
        self.style_id = style_id
        self.prompts = []

    def generate(self, job_id, stage, prompt, **kwargs):
        self.prompts.append(prompt)
        return SimpleNamespace(text=json.dumps(live_payload(self.style_id), ensure_ascii=False))


@pytest.fixture
def web_store(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs")
    monkeypatch.setattr(main, "store", store)
    return store


def _stub_settings(monkeypatch):
    monkeypatch.setattr(image_prompts_stage, "settings", lambda: {
        "stub_mode": True, "model": "stub", "retry": {"max_attempts": 1, "backoff_seconds": 0}})


@pytest.mark.parametrize("legacy_style_id", [None, "B1", "A5", "A2"])
def test_same_image_prompts_entry_path_resolves_unified_style(tmp_path, monkeypatch, web_store, legacy_style_id):
    """The exact stage entry now resolves every job (legacy saved preset
    included) through H2 stub, H3 stub composer and the webpage payload
    to the one unified stickman style."""
    _stub_settings(monkeypatch)
    job, folder = _make_job(tmp_path, web_store, legacy_style_id)

    result = image_prompts_stage.run({**job, "_job_folder": str(folder)}, {})
    assert result["status"] == "completed"

    bible = json.loads((folder / "voice_job" / "story_bible.json").read_text(encoding="utf-8"))
    assert bible["style"]["id"] == STYLE_ID
    assert bible["style"]["selection_reason_my"] == STYLE_REASON_MY

    artifact = json.loads((folder / "voice_job" / "flow_prompts.json").read_text(encoding="utf-8"))
    prompt = artifact["batches"][0]["prompts"][0]["prompt"]
    # Stub H3 alternates environment/metaphor; every prompt starts with the
    # exact locked header regardless of shot type.
    assert prompt.startswith(LOCKED_FLOW_HEADER)
    assert artifact["style_id"] == STYLE_ID

    detail = TestClient(app).get(f"/api/jobs/{job['id']}").json()
    assert detail["flow_style_id"] == STYLE_ID
    assert "flow_selected_style" not in detail and "flow_style_options" not in detail
    assert "flow_generated_style" not in detail


@pytest.mark.parametrize("legacy_style_id", ["B1", "A5", "A2"])
def test_live_h2_path_normalizes_legacy_style(tmp_path, legacy_style_id):
    store = JobStore(tmp_path / "jobs")
    job, folder = _make_job(tmp_path, store, legacy_style_id)
    adapter = _BibleAdapter(legacy_style_id)  # model returns a legacy id

    bible = build_story_bible_for_job(folder, adapter=adapter, config={"model": "test-model"}, mode="live")
    assert bible["style"]["id"] == STYLE_ID
    assert bible["style"]["selection_reason_my"] == STYLE_REASON_MY
    # H2 request carried the canonical unified wording, no preset demand.
    assert CHARACTER_STYLE_TEXT.split(":")[0] in adapter.prompts[0]
    assert "MUST use exactly" not in adapter.prompts[0]


def test_unknown_legacy_saved_style_is_ignored_not_crash(tmp_path, monkeypatch, web_store):
    _stub_settings(monkeypatch)
    job, folder = _make_job(tmp_path, web_store, "ZZ")
    result = image_prompts_stage.run({**job, "_job_folder": str(folder)}, {})
    assert result["status"] == "completed"
    bible = json.loads((folder / "voice_job" / "story_bible.json").read_text(encoding="utf-8"))
    assert bible["style"]["id"] == STYLE_ID


class _LiveFakeAdapter:
    """Fake live adapter: H2 bible + H3 character-shot batch decisions."""

    def __init__(self, style_id=STYLE_ID):
        self.style_id = style_id
        self.stages = []

    def generate(self, job_id=None, stage=None, prompt="", **kwargs):
        self.stages.append(stage)
        if stage == "story_bible":
            return SimpleNamespace(text=json.dumps(live_payload(self.style_id), ensure_ascii=False))
        rows = json.loads(prompt.split("BEATS = ", 1)[1])
        prompts = [{"beat": row["beat"], "scene_id": "scene-001", "shot_type": "character",
                    "visible_character_ids": ["char-001"], "visible_prop_ids": [],
                    "visible_location_feature_ids": [], "prop_state_changes": [],
                    "content": f"The explorer observes moment {row['beat']} in the room."}
                   for row in rows]
        return SimpleNamespace(text=json.dumps({"prompts": prompts}))


@pytest.mark.parametrize("legacy_style_id", ["B1", "A5"])
def test_stage_entry_creates_adapter_for_implicit_live_mode(tmp_path, monkeypatch, web_store, legacy_style_id):
    """mode=None + stub_mode=False: the stage creates the configured
    adapter once and passes it to both H2 and H3."""
    fake = _LiveFakeAdapter(legacy_style_id)
    made = []
    monkeypatch.setattr(image_prompts_stage, "LLM",
                        lambda store, config=None: made.append(store) or fake)
    monkeypatch.setattr(image_prompts_stage, "settings", lambda: {
        "stub_mode": False, "model": "test-model", "provider": "gemini",
        "gemini_api_key": "test-key", "retry": {"max_attempts": 1, "backoff_seconds": 0}})
    job, folder = _make_job(tmp_path, web_store, legacy_style_id)
    # Owner flow: propose (build) + approve the Visual Bible before live H3.
    build_story_bible_for_job(folder, adapter=fake, config={"model": "test-model"}, mode="live")
    approve_visual_bible_for_job(folder)

    result = image_prompts_stage.run({**job, "_job_folder": str(folder)}, {})
    assert result["status"] == "completed" and result["data"]["mode"] == "live"
    assert len(made) == 1
    assert "story_bible" in fake.stages
    artifact = json.loads((folder / "voice_job" / "flow_prompts.json").read_text(encoding="utf-8"))
    assert artifact["style_id"] == STYLE_ID
    assert artifact["batches"][0]["prompts"][0]["prompt"].startswith(LOCKED_FLOW_HEADER)


@pytest.mark.parametrize("legacy_style_id", ["B1", "A5"])
def test_stage_entry_uses_injected_adapter_without_creating_one(tmp_path, monkeypatch, web_store, legacy_style_id):
    fake = _LiveFakeAdapter(legacy_style_id)
    monkeypatch.setattr(image_prompts_stage, "LLM",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not create LLM")))
    monkeypatch.setattr(image_prompts_stage, "settings", lambda: {
        "stub_mode": False, "model": "test-model", "retry": {"max_attempts": 1, "backoff_seconds": 0}})
    job, folder = _make_job(tmp_path, web_store, legacy_style_id)
    build_story_bible_for_job(folder, adapter=fake, config={"model": "test-model"}, mode="live")
    approve_visual_bible_for_job(folder)

    result = image_prompts_stage.run(
        {**job, "_job_folder": str(folder), "image_prompts_adapter": fake}, {})
    assert result["status"] == "completed" and result["data"]["mode"] == "live"
    assert "story_bible" in fake.stages


class _AlwaysDownProvider:
    def generate(self, prompt, **kwargs):
        raise RuntimeError("connection unreachable")


def test_provider_unreachable_surfaces_attempts_message_without_corruption(tmp_path, web_store):
    job, folder = _make_job(tmp_path, web_store, "B1")
    bible_path = folder / "voice_job" / "story_bible.json"
    bible_path.write_text('{"sentinel": true}\n', encoding="utf-8")

    llm = LLM(web_store, config={"provider": "gemini", "model": "test-model",
                                 "retry": {"max_attempts": 3, "backoff_seconds": 0}},
              provider=_AlwaysDownProvider())
    with pytest.raises(RuntimeError, match="failed after 3 attempts"):
        build_story_bible_for_job(folder, adapter=llm, config={"model": "test-model"}, mode="live")
    assert bible_path.read_text(encoding="utf-8") == '{"sentinel": true}\n'
