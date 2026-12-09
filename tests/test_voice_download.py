import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.jobs import JobStore
from app.main import app

client = TestClient(app)


def make_job_with_chunks(tmp_path: Path, monkeypatch):
    local = JobStore(tmp_path)
    state = local.create({"genres": ["Folklore"], "duration_minutes": 3, "topic": None, "script": "စာကြောင်း တစ်။"})
    payload = {"job_id": state["id"], "voice": "shoon", "chunks": [{"id": "s001", "sentence_id": "s001", "text": "စာကြောင်း တစ်။"}]}
    voice_dir = tmp_path / state["id"] / "voice_job"
    voice_dir.mkdir(parents=True)
    content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    path = voice_dir / "chunks.json"
    path.write_text(content, encoding="utf-8", newline="\n")
    monkeypatch.setattr("app.main.store", local)
    return state["id"], path


def test_download_returns_exact_chunks_json(tmp_path, monkeypatch):
    job_id, path = make_job_with_chunks(tmp_path, monkeypatch)

    response = client.get(f"/api/jobs/{job_id}/voice/chunks/download")

    assert response.status_code == 200
    assert response.content == path.read_bytes()
    assert response.headers["content-disposition"] == f'attachment; filename="chunks-{job_id}.json"'


def test_download_missing_job_returns_404(tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.store", JobStore(tmp_path))
    response = client.get("/api/jobs/doesnotexist/voice/chunks/download")
    assert response.status_code == 404


def test_download_missing_chunks_returns_404(tmp_path, monkeypatch):
    local = JobStore(tmp_path)
    state = local.create({"genres": ["Folklore"], "duration_minutes": 3, "topic": None, "script": "စာကြောင်း တစ်။"})
    monkeypatch.setattr("app.main.store", local)
    response = client.get(f"/api/jobs/{state['id']}/voice/chunks/download")
    assert response.status_code == 404


def test_download_rejects_path_traversal(tmp_path, monkeypatch):
    job_id, _ = make_job_with_chunks(tmp_path, monkeypatch)
    monkeypatch.setattr("app.main.store", JobStore(tmp_path))
    for attempt in (f"..%2F{job_id}", f"%2E%2E%2F{job_id}", ".."):
        response = client.get(f"/api/jobs/{attempt}/voice/chunks/download")
        assert response.status_code == 404
        assert "\"job_id\"" not in response.text


def test_list_jobs_reports_chunks_availability(tmp_path, monkeypatch):
    job_id, _ = make_job_with_chunks(tmp_path, monkeypatch)
    jobs = client.get("/api/jobs").json()
    assert jobs[0]["voice_chunks_exists"] is True
    assert jobs[0]["id"] == job_id
