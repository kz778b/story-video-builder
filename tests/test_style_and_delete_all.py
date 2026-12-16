"""Offline tests for the unified stickman style and snapshot delete-all."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import main
from app.flow_prompts import build_flow_prompts_for_job, read_flow_prompts_for_job
from app.jobs import JobStore
from app.main import app
from app.story_bible import (
    CHARACTER_STYLE_TEXT,
    SCENE_STYLE_TEXT,
    STYLE_ID,
    STYLE_VERSION,
    _prompt,
    build_story_bible_for_job,
)
from test_live_flow_web import MODEL, FakeLiveAdapter, install_fake, make_job, story_payload, wait_status

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"


@pytest.fixture
def web(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs")
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "settings", lambda: {
        "stub_mode": True, "provider": "gemini", "model": MODEL, "gemini_api_key": "test-key",
        "timeout_seconds": 30, "retry": {"max_attempts": 1, "backoff_seconds": 0},
        "paths": {"jobs": "jobs"}})
    return store


class StyleAdapter(FakeLiveAdapter):
    def __init__(self, style_id="A2"):
        super().__init__()
        self.style_id = style_id
        self.story_prompts = []

    def generate(self, job_id, stage, prompt, **kwargs):
        if stage == "story_bible":
            self.story_calls += 1
            self.story_prompts.append(prompt)
            payload = story_payload()
            payload["style"]["id"] = self.style_id
            return SimpleNamespace(text=json.dumps(payload, ensure_ascii=False))
        return super().generate(job_id, stage, prompt, **kwargs)


def create_raw_job(store, topic="x"):
    state = store.create({"genres": ["Mystery"], "duration_minutes": 5, "topic": topic, "script": "တစ်ခါတုန်းက »".replace("»", "")})
    return state["id"]


# ---------------------------------------------------------------- style API

def test_put_flow_style_is_tolerant_noop_compat_shim(tmp_path, web, monkeypatch):
    fake = StyleAdapter()
    install_fake(monkeypatch, fake)
    job_id, folder = make_job(tmp_path, web, 20, bible_mode="stub")
    before = json.loads((folder / "job.json").read_text(encoding="utf-8"))
    client = TestClient(app)

    assert client.put("/api/jobs/nope/flow-style", json={"style_id": "A2"}).status_code == 404
    # Any legacy/unknown style value is accepted and ignored (never a 422,
    # never persisted, never generation).
    for legacy in ("XX", "A2", "B1", "stickman", None):
        response = client.put(f"/api/jobs/{job_id}/flow-style", json={"style_id": legacy})
        assert response.status_code == 200
        assert response.json()["style_id"] == STYLE_ID and response.json()["deprecated"] is True
    assert fake.story_calls == 0 and fake.flow_ranges == []
    after = json.loads((folder / "job.json").read_text(encoding="utf-8"))
    assert after == before  # no state written at all

    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["flow_style_id"] == STYLE_ID
    assert "flow_selected_style" not in job and "flow_style_options" not in job


def test_generate_live_needs_no_style_selection(tmp_path, web, monkeypatch):
    fake = StyleAdapter("A2")  # model returns a legacy id: normalized away
    install_fake(monkeypatch, fake)
    job_id, folder = make_job(tmp_path, web, 20, bible_mode="stub")
    client = TestClient(app)
    # No style_id at all: starts immediately with the unified style.
    response = client.post(f"/api/jobs/{job_id}/flow-prompts/generate-live", json={"confirm": True})
    assert response.status_code == 202 and response.json()["style_id"] == STYLE_ID
    job, status = wait_status(client, job_id, {"needs_review"})
    assert fake.story_calls == 1
    assert "MUST use exactly" not in fake.story_prompts[0]
    assert CHARACTER_STYLE_TEXT.split(".")[0] in fake.story_prompts[0]
    assert job["flow_style_id"] == STYLE_ID
    assert job["flow_prompts"].get("style_id") == STYLE_ID
    bible = json.loads((folder / "voice_job" / "story_bible.json").read_text(encoding="utf-8"))
    assert bible["style"]["id"] == STYLE_ID and bible.get("style_version") == STYLE_VERSION
    assert "selected_style" not in bible and "preset_version" not in bible


def test_legacy_style_payload_preserves_existing_outputs(tmp_path, web, monkeypatch):
    fake = FakeLiveAdapter()
    install_fake(monkeypatch, fake)
    job_id, folder = make_job(tmp_path, web, 40, bible_mode="live")
    build_flow_prompts_for_job(folder, config={"stub_mode": True, "model": MODEL})  # stub official
    client = TestClient(app)
    # A legacy style_id in the payload is ignored, never a 422.
    assert client.post(f"/api/jobs/{job_id}/flow-prompts/generate-live",
                       json={"confirm": True, "style_id": "A1"}).status_code == 202
    wait_status(client, job_id, {"needs_review"})
    assert client.put(f"/api/jobs/{job_id}/flow-style", json={"style_id": "A2"}).status_code == 200

    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["flow_prompts"]["draft_ready"] is True and len(job["flow_prompts"]["entries"]) == 20
    assert job["flow_prompts"].get("style_id") == STYLE_ID
    assert "flow_selected_style" not in job and "flow_generated_style" not in job
    preflight = client.get(f"/api/jobs/{job_id}/flow-prompts/live-preflight").json()
    assert preflight["style_id"] == STYLE_ID
    assert "selected_style_id" not in preflight and "generated_style_id" not in preflight
    # The no-op style call changed nothing: live bible stays valid and the
    # second batch remains (batch 1 draft already reviewed).
    assert preflight["h2_needed"] is False and preflight["remaining_batches"] == 1
    assert client.get(f"/api/jobs/{job_id}/flow-prompts.txt").status_code == 200  # stub official preserved


# ---------------------------------------------------------------- H2 / H3

def test_h2_unified_stickman_prompt(tmp_path, web):
    prompt = _prompt("a mystery in a dark cave", ["Mystery"])
    assert f'style.id "{STYLE_ID}"' in prompt
    assert CHARACTER_STYLE_TEXT in prompt and SCENE_STYLE_TEXT in prompt
    assert "MUST use exactly" not in prompt and "monochrome only" not in prompt
    assert "Clean digital storybook illustration" in prompt
    assert "mitten" in prompt.lower()  # locked hands rule in H2 guidance
    assert "Visual Bible" in prompt  # H2 output is the owner-approved Visual Bible
    # Legacy kwargs are tolerated and ignored.
    assert _prompt("a mystery", ["Mystery"], style_preset="A1") == _prompt("a mystery", ["Mystery"])


def test_h2_cache_hit_and_legacy_bible_regenerates(tmp_path, web):
    job_id, folder = make_job(tmp_path, web, 20, bible_mode="stub")
    adapter = StyleAdapter("A2")  # returns legacy id: normalized to stickman
    config = {"stub_mode": False, "model": MODEL}
    first = build_story_bible_for_job(folder, adapter=adapter, config=config, mode="live")
    assert first["style"]["id"] == STYLE_ID and adapter.story_calls == 1
    again = build_story_bible_for_job(folder, adapter=adapter, config=config, mode="live")
    assert again["style"]["id"] == STYLE_ID and adapter.story_calls == 1  # cache hit, no paid call

    # A legacy preset bible on disk is stale under the unified system:
    # it regenerates cleanly (normalized) instead of crashing or being reused.
    job_id2, folder2 = make_job(tmp_path, web, 20, bible_mode="stub")
    (folder2 / "job.json").write_text((folder2 / "job.json").read_text(encoding="utf-8").replace(job_id, job_id2), encoding="utf-8")
    bible_path = folder2 / "voice_job" / "story_bible.json"
    legacy = json.loads(bible_path.read_text(encoding="utf-8"))
    legacy.update({"prompt_version": "h2-story-bible-v2", "preset_version": "h2-presets-v3", "cache_key": "0" * 64})
    legacy["style"] = {**legacy["style"], "id": "A5"}
    bible_path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    adapter_a5 = StyleAdapter("A5")
    regenerated = build_story_bible_for_job(folder2, adapter=adapter_a5, config=config, mode="live")
    assert regenerated["style"]["id"] == STYLE_ID and adapter_a5.story_calls == 1
    assert regenerated.get("style_version") == STYLE_VERSION


def test_h2_normalizes_any_returned_style_id(tmp_path, web):
    job_id, folder = make_job(tmp_path, web, 20, bible_mode="stub")
    adapter = StyleAdapter("A1")  # model returns a legacy preset id
    result = build_story_bible_for_job(folder, adapter=adapter, config={"stub_mode": False, "model": MODEL}, mode="live")
    assert result["style"]["id"] == STYLE_ID  # normalized, never rejected


def test_h3_artifact_style_and_legacy_read(tmp_path, web):
    job_id, folder = make_job(tmp_path, web, 20, bible_mode="stub")
    adapter = StyleAdapter("A2")
    config = {"stub_mode": False, "model": MODEL}
    build_story_bible_for_job(folder, adapter=adapter, config=config, mode="live")
    artifact = build_flow_prompts_for_job(folder, config={"stub_mode": True, "model": MODEL})
    assert artifact["style_id"] == STYLE_ID and artifact["style_version"] == STYLE_VERSION
    view = read_flow_prompts_for_job(folder, config={"stub_mode": True, "model": MODEL})
    assert view["ready"] is True and view["style_id"] == STYLE_ID

    # Legacy preset artifact (old fields/fingerprint): stale, not a crash
    # and never exposed as a fresh result.
    path = folder / "voice_job" / "flow_prompts.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    legacy = {k: v for k, v in data.items() if k not in {"style_id", "style_version"}}
    legacy.update({"style_id": "A2", "style_preset_version": "h2-presets-v3",
                   "prompt_version": "h3-flow-prompts-v5", "cache_key": "0" * 64})
    path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    assert read_flow_prompts_for_job(folder, config={"stub_mode": True, "model": MODEL})["ready"] is False

    # A unified artifact with a wrong fingerprint is likewise stale.
    tampered = {**data, "cache_key": "0" * 64}
    path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    assert read_flow_prompts_for_job(folder, config={"stub_mode": True, "model": MODEL})["ready"] is False


# ---------------------------------------------------------------- delete-all

def test_delete_all_snapshot_confirmation_and_counts(tmp_path, web):
    client = TestClient(app)
    ids = [create_raw_job(web, f"job{i}") for i in range(3)]
    preflight = client.get("/api/jobs/delete-all/preflight")
    assert preflight.status_code == 200
    assert preflight.json()["count"] == 3 and set(preflight.json()["ids"]) == set(ids)

    # Without an explicit confirm (e.g. dialog cancelled) nothing deletes.
    assert client.post("/api/jobs/delete-all", json={"job_ids": ids}).status_code == 422
    assert client.post("/api/jobs/delete-all", json={"job_ids": ids, "confirm": False}).status_code == 422
    assert all((tmp_path / "jobs" / i / "job.json").is_file() for i in ids)

    # A job created after the snapshot is not swept up.
    late_id = create_raw_job(web, "late")
    response = client.post("/api/jobs/delete-all", json={"job_ids": ids, "confirm": True})
    assert response.status_code == 200
    body = response.json()
    assert (body["deleted"], body["pending"], body["failed"], body["requested"]) == (3, 0, 0, 3)
    assert all(not (tmp_path / "jobs" / i).exists() for i in ids)
    assert (tmp_path / "jobs" / late_id / "job.json").is_file()

    # Missing IDs are reported per-job as failed, others still delete.
    response = client.post("/api/jobs/delete-all", json={"job_ids": [late_id, "missing1"], "confirm": True})
    body = response.json()
    assert (body["deleted"], body["pending"], body["failed"]) == (1, 0, 1)
    assert not (tmp_path / "jobs" / late_id).exists()


def test_delete_all_pending_for_active_and_stale_running_deletable(tmp_path, web, monkeypatch):
    client = TestClient(app)
    active_id = create_raw_job(web, "active")
    stale_id = create_raw_job(web, "stale")
    # Stale queued/running status with no active worker must not block deletion.
    state = web.load(stale_id)
    state["status"] = "running"
    web.save(state)
    monkeypatch.setattr(main, "_ACTIVE_JOBS", {active_id})

    response = client.post("/api/jobs/delete-all", json={"job_ids": [active_id, stale_id], "confirm": True})
    body = response.json()
    assert (body["deleted"], body["pending"], body["failed"]) == (1, 1, 0)
    by_id = {item["id"]: item["status"] for item in body["results"]}
    assert by_id == {active_id: "pending", stale_id: "deleted"}
    assert (tmp_path / "jobs" / active_id / ".delete_requested").is_file()
    assert not (tmp_path / "jobs" / stale_id).exists()

    # Retry of only the pending target once the writer is gone.
    monkeypatch.setattr(main, "_ACTIVE_JOBS", set())
    retry = client.post("/api/jobs/delete-all", json={"job_ids": [active_id], "confirm": True}).json()
    assert retry["deleted"] == 1 and not (tmp_path / "jobs" / active_id).exists()


def test_delete_all_never_touches_store_root(tmp_path, web):
    client = TestClient(app)
    response = client.post("/api/jobs/delete-all", json={"job_ids": ["..", ".", "jobs"], "confirm": True})
    body = response.json()
    assert body["deleted"] == 0 and body["failed"] == 3
    assert (tmp_path / "jobs").is_dir()


# ---------------------------------------------------------------- frontend

def test_static_assets_for_style_and_delete_all():
    app_js = (STATIC / "app.js").read_text(encoding="utf-8")
    index_html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert "window.scrollTo" not in app_js  # polling fix must not force scroll
    assert "reconcileNode" in app_js and 'type="button"' in app_js
    # No preset picker/dialog/previews anywhere in the frontend.
    assert "data-form-style" not in app_js and "data-dialog-style" not in app_js
    assert "/static/style-previews/" not in app_js and not (STATIC / "style-previews").exists()
    assert "PRESENTATION_CHOICES" not in app_js and "selected_style_id" not in app_js
    # Delete All: preflight snapshot + one OK/Cancel dialog, no typed phrase
    assert "delete-all/preflight" in app_js and "data-delete-all-ok" in app_js
    assert "data-delete-all-text" not in app_js and "confirm_text" not in app_js
    assert "ခုလုံးကို အပြီးဖျက်မလား?" in app_js and '"Escape"' in app_js
    assert 'id="delete-all-jobs"' in index_html
    # No style picker/dialog on the page or on job cards at all.
    assert 'id="form-style-picker"' not in index_html and 'id="style-dialog"' not in index_html
    assert "renderStyleSummary" not in app_js and "data-change-style" not in app_js
    assert "openStyleDialog" not in app_js and "initStylePickers" not in app_js
    assert ">Delete All</button>" in index_html
    assert 'id="jobs-count"' in index_html
    # Script-only create form: textarea + Create button, no genre/duration/topic inputs
    assert 'id="script"' in index_html
    assert 'id="genre-chips"' not in index_html and 'id="duration"' not in index_html and 'id="topic"' not in index_html
    assert '#job-form button[type="submit"]' in app_js  # Create button
    assert "presentation: choice.presentation" not in app_js and "style_id: choice.id" not in app_js
    assert "duration_minutes" not in app_js and "PRESENTATION_CHOICES" not in app_js
    assert "Original sample" not in app_js and "stickman-video-director" not in app_js
