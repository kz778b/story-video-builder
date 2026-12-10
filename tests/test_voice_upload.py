import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.jobs import JobStore
from app.main import app

client = TestClient(app)


def make_job(tmp_path: Path, monkeypatch):
    local = JobStore(tmp_path)
    state = local.create({"genres": ["Folklore"], "duration_minutes": 3, "topic": None, "script": "စာကြောင်း တစ်။"})
    monkeypatch.setattr("app.main.store", local)
    return local, state["id"]


def worker_status(job_id: str) -> dict:
    return {
        "job_id": job_id,
        "state": "completed",
        "setup_seconds": 0.0,
        "generation_seconds": 1.25,
        "updated_at": "2026-12-10T00:00:00+00:00",
        "chunks": [
            {
                "id": "s001",
                "sentence_id": "s001",
                "text": "စာကြောင်း တစ်။",
                "duration_seconds": 1.5,
                "seed": 42,
                "take": 1,
                "file": "audio/s001_take01.mp3",
                "state": "completed",
                "start_seconds": 0.0,
                "pause_after_seconds": 0.0,
                "end_seconds": 1.5,
            }
        ],
        "error": None,
    }


def upload(job_id: str, audio: bytes = b"ID3fakeaudio", status=None, audio_name: str = "narration.mp3"):
    payload = worker_status(job_id) if status is None else status
    return client.post(
        f"/api/jobs/{job_id}/voice/upload",
        files={
            "narration": (audio_name, audio, "audio/mpeg"),
            "status": ("status.json", json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json"),
        },
    )


def test_valid_upload_saves_both_files_and_reports_ready(tmp_path, monkeypatch):
    _, job_id = make_job(tmp_path, monkeypatch)

    response = upload(job_id)

    assert response.status_code == 200, response.text
    body = response.json()
    voice_dir = tmp_path / job_id / "voice_job"
    assert (voice_dir / "narration.mp3").read_bytes() == b"ID3fakeaudio"
    saved_status = json.loads((voice_dir / "status.json").read_text(encoding="utf-8"))
    assert saved_status["chunks"][0]["sentence_id"] == "s001"
    assert saved_status["chunks"][0]["duration_seconds"] == 1.5
    assert body["narration_exists"] is True
    assert body["voice_status_exists"] is True
    assert body["voice_result_ready"] is True


def test_upload_overwrites_previous_files(tmp_path, monkeypatch):
    _, job_id = make_job(tmp_path, monkeypatch)
    assert upload(job_id, audio=b"first-audio").status_code == 200

    second_status = worker_status(job_id)
    second_status["chunks"][0]["duration_seconds"] = 2.0
    second_status["chunks"][0]["end_seconds"] = 2.0
    response = upload(job_id, audio=b"second-audio", status=second_status)

    assert response.status_code == 200
    voice_dir = tmp_path / job_id / "voice_job"
    assert (voice_dir / "narration.mp3").read_bytes() == b"second-audio"
    saved = json.loads((voice_dir / "status.json").read_text(encoding="utf-8"))
    assert saved["chunks"][0]["duration_seconds"] == 2.0


def test_upload_missing_job_returns_404(tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.store", JobStore(tmp_path))
    response = upload("doesnotexist")
    assert response.status_code == 404
    assert "Job" in response.json()["detail"]


def test_upload_rejects_empty_narration(tmp_path, monkeypatch):
    _, job_id = make_job(tmp_path, monkeypatch)
    response = upload(job_id, audio=b"")
    assert response.status_code == 422
    assert "narration.mp3" in response.json()["detail"]
    assert not (tmp_path / job_id / "voice_job" / "narration.mp3").exists()


def test_upload_rejects_non_mp3_narration(tmp_path, monkeypatch):
    _, job_id = make_job(tmp_path, monkeypatch)
    response = upload(job_id, audio_name="narration.wav")
    assert response.status_code == 422
    assert ".mp3" in response.json()["detail"]
    assert not (tmp_path / job_id / "voice_job" / "narration.mp3").exists()


def test_upload_rejects_oversized_narration_without_writing(tmp_path, monkeypatch):
    _, job_id = make_job(tmp_path, monkeypatch)
    monkeypatch.setattr("app.main.MAX_NARRATION_BYTES", 10)

    response = upload(job_id, audio=b"x" * 11)

    assert response.status_code == 422
    assert "ကြီးနေပါသည်" in response.json()["detail"]
    assert not (tmp_path / job_id / "voice_job" / "narration.mp3").exists()
    assert not (tmp_path / job_id / "voice_job" / "status.json").exists()


def test_upload_rejects_malformed_status_json(tmp_path, monkeypatch):
    _, job_id = make_job(tmp_path, monkeypatch)

    response = client.post(
        f"/api/jobs/{job_id}/voice/upload",
        files={
            "narration": ("narration.mp3", b"ID3audio", "audio/mpeg"),
            "status": ("status.json", b"{not valid json", "application/json"),
        },
    )

    assert response.status_code == 422
    assert "JSON" in response.json()["detail"]


def test_upload_rejects_status_without_chunks(tmp_path, monkeypatch):
    _, job_id = make_job(tmp_path, monkeypatch)

    response = upload(job_id, status={"job_id": job_id, "state": "completed", "chunks": []})

    assert response.status_code == 422
    assert "chunks" in response.json()["detail"]


def test_upload_rejects_chunk_missing_worker_timing_fields(tmp_path, monkeypatch):
    _, job_id = make_job(tmp_path, monkeypatch)
    status = worker_status(job_id)
    del status["chunks"][0]["end_seconds"]

    response = upload(job_id, status=status)

    assert response.status_code == 422
    assert "end_seconds" in response.json()["detail"]


def test_upload_rejects_status_top_level_not_object(tmp_path, monkeypatch):
    _, job_id = make_job(tmp_path, monkeypatch)
    response = upload(job_id, status=[{"sentence_id": "s001"}])
    assert response.status_code == 422
    assert "object" in response.json()["detail"]


def test_upload_rejects_path_traversal(tmp_path, monkeypatch):
    _, job_id = make_job(tmp_path, monkeypatch)
    monkeypatch.setattr("app.main.store", JobStore(tmp_path))
    for attempt in (f"..%2F{job_id}", f"%2E%2E%2F{job_id}", ".."):
        response = upload(attempt)
        assert response.status_code == 404
        assert "\"job_id\"" not in response.text


def test_voice_result_ready_requires_both_files(tmp_path, monkeypatch):
    _, job_id = make_job(tmp_path, monkeypatch)
    voice_dir = tmp_path / job_id / "voice_job"
    voice_dir.mkdir(parents=True)

    initial = client.get(f"/api/jobs/{job_id}").json()
    assert initial["narration_exists"] is False
    assert initial["voice_status_exists"] is False
    assert initial["voice_result_ready"] is False

    (voice_dir / "narration.mp3").write_bytes(b"ID3audio")
    only_audio = client.get(f"/api/jobs/{job_id}").json()
    assert only_audio["narration_exists"] is True
    assert only_audio["voice_status_exists"] is False
    assert only_audio["voice_result_ready"] is False

    (voice_dir / "status.json").write_text(json.dumps(worker_status(job_id), ensure_ascii=False), encoding="utf-8")
    both = client.get(f"/api/jobs/{job_id}").json()
    assert both["voice_result_ready"] is True

    listed = client.get("/api/jobs").json()[0]
    assert listed["narration_exists"] is True
    assert listed["voice_status_exists"] is True
    assert listed["voice_result_ready"] is True


def test_narration_playback_endpoint_serves_audio(tmp_path, monkeypatch):
    _, job_id = make_job(tmp_path, monkeypatch)
    assert upload(job_id, audio=b"ID3playable").status_code == 200

    response = client.get(f"/api/jobs/{job_id}/voice/narration")

    assert response.status_code == 200
    assert response.content == b"ID3playable"
    assert response.headers["content-type"].startswith("audio/mpeg")


def test_narration_playback_returns_404_when_absent(tmp_path, monkeypatch):
    _, job_id = make_job(tmp_path, monkeypatch)
    response = client.get(f"/api/jobs/{job_id}/voice/narration")
    assert response.status_code == 404


def test_ui_shows_voice_upload_and_blocks_continue_until_ready():
    source = (Path(__file__).parents[1] / "app" / "static" / "app.js").read_text(encoding="utf-8")

    assert "Colab အသံဖိုင် ပြန်တင်ရန်" in source
    assert "data-voice-audio" in source
    assert "data-voice-status" in source
    assert "data-voice-upload" in source
    assert "/voice/upload" in source
    assert "const label = stage === \"voice\" ? \"Continue\" : \"Approve\"" in source
    assert 'job.voice_result_ready !== true ? " disabled" : ""' in source
    assert "အသံဖိုင်နှင့် timing data တင်ပြီးပါပြီ။ နားထောင်ပြီး အဆင်ပြေမှ Continue နှိပ်ပါ။" in source
    assert "Download chunks.json" in source

    handler = source[source.index("if (button.dataset.voiceUpload !== undefined)") : source.index("const action = button.dataset.approve")]
    assert "/approve" not in handler
    assert "await refresh()" in handler
