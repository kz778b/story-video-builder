import hashlib
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import main
from app.flow_prompts import build_flow_prompts_for_job
from app.jobs import JobStore
from app.main import app
from app.story_bible import STYLE_ID, STYLE_VERSION, PROMPT_VERSION, approve_visual_bible_for_job
from test_story_bible import live_payload

MODEL = "test-model"


def story_payload():
    payload = live_payload()
    payload["props"] = [{"id": "record-book", "name": "record book", "appearance_en": "A bound record book.",
                         "script_facts": "The script includes a record book.", "design_choices": "Stable book."}]
    return payload


def bible_cache(script, genres, mode):
    payload = {"script": script, "genres": genres, "model": MODEL, "mode": mode,
               "prompt_version": PROMPT_VERSION, "style_version": STYLE_VERSION, "style_id": STYLE_ID}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


class FakeLiveAdapter:
    """LLM-shaped fake: generate(job_id, stage, prompt, ...) -> result.text."""

    def __init__(self, fail_range=None, entered=None, release=None):
        self.story_calls = 0
        self.flow_ranges = []
        self.configs = []
        self.fail_range = fail_range
        self.entered = entered
        self.release = release

    def generate(self, job_id, stage, prompt, **kwargs):
        if stage == "story_bible":
            self.story_calls += 1
            self.configs.append(kwargs)
            return SimpleNamespace(text=json.dumps(story_payload(), ensure_ascii=False))
        rows = json.loads(prompt.split("BEATS = ", 1)[1])
        numbers = [row["beat"] for row in rows]
        self.flow_ranges.append((min(numbers), max(numbers)))
        if self.entered:
            self.entered.set()
        if self.release:
            self.release.wait(timeout=10)
        if self.fail_range == (min(numbers), max(numbers)):
            raise RuntimeError("ClientError: 429 RESOURCE_EXHAUSTED quota exceeded")
        prompts = [{
            "beat": number, "scene_id": "scene-001", "shot_type": "wide" if number % 2 else "glimpse_pov",
            "visible_character_ids": ["char-001"], "visible_prop_ids": [],
            "visible_location_feature_ids": [], "prop_state_changes": [],
            "content": "The explorer reaches toward the record book on the table."
                       if number == 7 else f"The explorer observes quiet moment {number} in the room.",
        } for number in numbers]
        return SimpleNamespace(text=json.dumps({"prompts": prompts}))


def make_job(tmp_path, store, count=40, bible_mode="live"):
    texts = [f"beat {index}" for index in range(1, count + 1)]
    script = " ".join(texts)
    state = store.create({"genres": ["documentary"], "duration_minutes": 5, "topic": "live-web", "script": script})
    folder = tmp_path / "jobs" / state["id"]
    voice = folder / "voice_job"
    voice.mkdir(parents=True, exist_ok=True)
    (voice / "beats.json").write_text(json.dumps({"job_id": state["id"], "beats": [
        {"beat": i, "text": t, "start_seconds": i - 1, "end_seconds": i, "duration_seconds": 1, "sentence_ids": [f"s{i:03d}"]}
        for i, t in enumerate(texts, 1)]}), encoding="utf-8")
    bible = {**story_payload(), "cache_key": bible_cache(script, ["documentary"], bible_mode),
             "mode": bible_mode, "model": MODEL, "prompt_version": PROMPT_VERSION, "style_version": STYLE_VERSION}
    (voice / "story_bible.json").write_text(json.dumps(bible, ensure_ascii=False), encoding="utf-8")
    approve_visual_bible_for_job(folder)  # owner Visual Bible approval (live gate)
    return state["id"], folder


@pytest.fixture
def live_web(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs")
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "settings", lambda: {
        "stub_mode": True, "provider": "gemini", "model": MODEL, "gemini_api_key": "test-key",
        "timeout_seconds": 30, "retry": {"max_attempts": 1, "backoff_seconds": 0},
        "paths": {"jobs": "jobs"}})
    return store


def install_fake(monkeypatch, fake):
    seen_configs = []
    def factory(folder, config):
        seen_configs.append(dict(config))
        return fake
    monkeypatch.setattr(main, "_make_live_adapter", factory)
    return seen_configs


def wait_status(client, job_id, states, timeout=10):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        last = job.get("flow_live_status") or {}
        if last.get("state") in states and not last.get("running"):
            return job, last
        time.sleep(0.02)
    raise AssertionError(f"live flow did not reach {states}: {last}")


def test_live_start_continue_and_reopen_through_endpoints(tmp_path, live_web, monkeypatch):
    fake = FakeLiveAdapter()
    configs = install_fake(monkeypatch, fake)
    job_id, folder = make_job(tmp_path, live_web, 40, bible_mode="live")
    build_flow_prompts_for_job(folder, config={"stub_mode": True, "model": MODEL})  # old stub official
    client = TestClient(app)

    before = client.get(f"/api/jobs/{job_id}").json()
    assert before["flow_prompts"]["mode"] == "stub" and before["flow_prompts_ready"] is True
    assert before["flow_live_action"] == {
        "visible": True, "label_my": "Gemini နဲ့ Prompt အစစ်ထုတ်ရန်", "running": False,
        "remaining_batches": 2, "total_batches": 2, "available_beats": 0,
        "total_beats": 40, "h2_needed": False, "model": MODEL,
        "visual_bible_status": "approved", "visual_bible_approved": True,
            "style_id": STYLE_ID}

    preflight = client.get(f"/api/jobs/{job_id}/flow-prompts/live-preflight").json()
    assert preflight == {"model": MODEL, "beats_available": True, "total_beats": 40, "total_batches": 2,
                         "available_beats": 0, "reviewed_batches": [], "remaining_batches": 2,
                         "h2_needed": False, "h2_live_valid": True, "official_ready": True,
                         "official_mode": "stub", "draft_ready": False, "error": None,
                         "style_id": STYLE_ID, "style_version": STYLE_VERSION,
                         "visual_bible_status": "approved", "visual_bible_approved": True,
                         "visual_bible_needed": False,
                         "running": False, "can_start": True}
    assert client.post(f"/api/jobs/{job_id}/flow-prompts/generate-live", json={}).status_code == 422
    assert fake.flow_ranges == [] and fake.story_calls == 0

    assert client.post(f"/api/jobs/{job_id}/flow-prompts/generate-live", json={"confirm": True, "style_id": "A1"}).status_code == 202
    job, status = wait_status(client, job_id, {"needs_review"})
    assert status["state"] == "needs_review"
    assert fake.flow_ranges == [(1, 20)] and fake.story_calls == 0
    assert configs and configs[0]["stub_mode"] is False and configs[0]["flow_validation_retries"] == 0 and configs[0]["model"] == MODEL

    view = job["flow_prompts"]
    assert view["draft_ready"] is True and view["source"] == "review_draft" and view["mode"] == "live"
    assert len(view["entries"]) == 20
    flagged = [e for e in view["entries"] if e["status"] == "needs_review"]
    assert len(flagged) == 1 and flagged[0]["beat"] == 7 and "record book" in flagged[0]["prompt"] and "unselected prop" in flagged[0]["reason"]
    assert view["entries"][0]["text"] == "beat 1" and view["entries"][0]["prompt"].startswith("Clean digital storybook illustration")
    assert job["flow_live_action"]["label_my"] == "ကျန်တဲ့ Prompt များ ဆက်ထုတ်ရန်"
    assert job["flow_live_action"]["remaining_batches"] == 1

    calls_before_reads = (list(fake.flow_ranges), fake.story_calls)
    draft_download = client.get(f"/api/jobs/{job_id}/flow-prompts-review-draft.txt")
    assert draft_download.status_code == 200
    assert "LIVE REVIEW DRAFT" in draft_download.text and "7. Beat 7 — NEEDS REVIEW" in draft_download.text
    official_download = client.get(f"/api/jobs/{job_id}/flow-prompts.txt")
    assert official_download.status_code == 200 and "Offline sample" in official_download.text
    client.get("/api/jobs")
    client.get(f"/api/jobs/{job_id}/flow-prompts/live-preflight")
    assert (fake.flow_ranges, fake.story_calls) == calls_before_reads

    assert client.post(f"/api/jobs/{job_id}/flow-prompts/generate-live", json={"confirm": True, "style_id": "A1"}).status_code == 202
    job, status = wait_status(client, job_id, {"draft_complete"})
    assert fake.flow_ranges == [(1, 20), (21, 40)] and fake.story_calls == 0
    assert len(job["flow_prompts"]["entries"]) == 40
    assert [e for e in job["flow_prompts"]["entries"] if e["status"] == "needs_review"][0]["beat"] == 7
    assert job["flow_live_action"]["visible"] is False

    assert client.post(f"/api/jobs/{job_id}/flow-prompts/generate-live", json={"confirm": True, "style_id": "A1"}).status_code == 202
    wait_status(client, job_id, {"draft_complete"})
    assert fake.flow_ranges == [(1, 20), (21, 40)]


def test_h2_needed_generates_live_bible_before_h3(tmp_path, live_web, monkeypatch):
    fake = FakeLiveAdapter()
    install_fake(monkeypatch, fake)
    job_id, folder = make_job(tmp_path, live_web, 20, bible_mode="stub")
    client = TestClient(app)
    preflight = client.get(f"/api/jobs/{job_id}/flow-prompts/live-preflight").json()
    assert preflight["h2_needed"] is True and preflight["remaining_batches"] == 1
    assert client.post(f"/api/jobs/{job_id}/flow-prompts/generate-live", json={"confirm": True, "style_id": "A1"}).status_code == 202
    job, _ = wait_status(client, job_id, {"needs_review"})
    assert fake.story_calls == 1 and fake.flow_ranges == [(1, 20)]
    bible = json.loads((folder / "voice_job/story_bible.json").read_text(encoding="utf-8"))
    assert bible["mode"] == "live" and bible["model"] == MODEL
    assert len(job["flow_prompts"]["entries"]) == 20


def test_duplicate_start_blocked_and_delete_waits_for_worker(tmp_path, live_web, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    fake = FakeLiveAdapter(entered=entered, release=release)
    install_fake(monkeypatch, fake)
    job_id, folder = make_job(tmp_path, live_web, 20, bible_mode="live")
    client = TestClient(app)
    try:
        assert client.post(f"/api/jobs/{job_id}/flow-prompts/generate-live", json={"confirm": True, "style_id": "A1"}).status_code == 202
        assert entered.wait(timeout=5)
        assert client.get("/api/jobs").status_code == 200  # reads not blocked
        assert client.post(f"/api/jobs/{job_id}/flow-prompts/generate-live", json={"confirm": True, "style_id": "A1"}).status_code == 409
        deleted = client.delete(f"/api/jobs/{job_id}")
        assert deleted.json()["pending"] is True and folder.is_dir()
    finally:
        release.set()
    deadline = time.time() + 10
    while time.time() < deadline and folder.is_dir():
        time.sleep(0.02)
    assert not folder.is_dir()
    assert client.get(f"/api/jobs/{job_id}").status_code == 404
    assert fake.flow_ranges == [(1, 20)]


def test_quota_failure_preserves_visible_progress(tmp_path, live_web, monkeypatch):
    fake = FakeLiveAdapter(fail_range=(21, 40))
    install_fake(monkeypatch, fake)
    job_id, _folder = make_job(tmp_path, live_web, 40, bible_mode="live")
    client = TestClient(app)
    client.post(f"/api/jobs/{job_id}/flow-prompts/generate-live", json={"confirm": True, "style_id": "A1"})
    wait_status(client, job_id, {"needs_review"})
    client.post(f"/api/jobs/{job_id}/flow-prompts/generate-live", json={"confirm": True, "style_id": "A1"})
    job, status = wait_status(client, job_id, {"error"})
    assert "quota" in status["message_my"]
    assert fake.flow_ranges == [(1, 20), (21, 40)]
    assert len(job["flow_prompts"]["entries"]) == 20


def test_wrong_job_draft_is_not_shown(tmp_path, live_web, monkeypatch):
    fake = FakeLiveAdapter()
    install_fake(monkeypatch, fake)
    job_id, folder = make_job(tmp_path, live_web, 20, bible_mode="live")
    client = TestClient(app)
    client.post(f"/api/jobs/{job_id}/flow-prompts/generate-live", json={"confirm": True, "style_id": "A1"})
    wait_status(client, job_id, {"needs_review"})
    other_id, other_folder = make_job(tmp_path, live_web, 20, bible_mode="live")
    # other job gets a copy of the first job's draft artifacts (job fingerprint differs)
    import shutil
    shutil.copytree(folder / "voice_job/h3_review", other_folder / "voice_job/h3_review")
    other = client.get(f"/api/jobs/{other_id}").json()
    assert not other["flow_prompts"].get("draft_ready")
    assert not other["flow_prompts"].get("entries")
    assert other["flow_live_action"]["label_my"] == "Gemini နဲ့ Prompt အစစ်ထုတ်ရန်"
