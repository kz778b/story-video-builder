import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.jobs import JobStore
from app.main import app


def test_jobstore_delete_preserves_other_job_and_artifacts(tmp_path: Path):
    store = JobStore(tmp_path)
    first = store.create({"genres": ["Folklore"], "duration_minutes": 1, "topic": "ပထမ", "script": "ဇာတ်လမ်း"})
    second = store.create({"genres": ["Mystery"], "duration_minutes": 1, "topic": "ဒုတိယ", "script": "ဇာတ်လမ်း"})
    (tmp_path / first["id"] / "voice_job").mkdir()
    (tmp_path / first["id"] / "voice_job" / "chunks.json").write_text("{}", encoding="utf-8")
    first_state = json.loads((tmp_path / first["id"] / "job.json").read_text(encoding="utf-8"))
    first_state["status"] = "completed"
    (tmp_path / first["id"] / "job.json").write_text(json.dumps(first_state), encoding="utf-8")
    store.delete(first["id"])
    assert not (tmp_path / first["id"]).exists()
    assert (tmp_path / second["id"] / "job.json").is_file()


def test_jobstore_delete_rejects_missing_unsafe_and_active(tmp_path: Path):
    store = JobStore(tmp_path)
    job = store.create({"genres": ["Folklore"], "duration_minutes": 1, "topic": None, "script": "ဇာတ်လမ်း"})
    with pytest.raises(FileNotFoundError):
        store.delete("missing")
    with pytest.raises(FileNotFoundError):
        store.delete("..")
    state_path = tmp_path / job["id"] / "job.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["status"] = "running"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(RuntimeError, match="ဖျက်၍မရပါ"):
        store.delete(job["id"])
    assert state_path.is_file()


def test_delete_api_handles_waiting_and_missing(tmp_path, monkeypatch):
    from app import main
    monkeypatch.setattr(main, "store", JobStore(tmp_path))
    client = TestClient(app)
    job = main.store.create({"genres": ["Folklore"], "duration_minutes": 1, "topic": "မိုး", "script": "ဇာတ်လမ်း"})
    waiting = json.loads((tmp_path / job["id"] / "job.json").read_text(encoding="utf-8"))
    waiting["status"] = "waiting_for_approval"
    waiting["approval"] = {"stage": "voice", "approved": False}
    (tmp_path / job["id"] / "job.json").write_text(json.dumps(waiting), encoding="utf-8")
    response = client.delete(f"/api/jobs/{job['id']}")
    assert response.status_code == 200
    assert response.json()["deleted"] is True
    assert client.delete(f"/api/jobs/{job['id']}").status_code == 404
    assert client.delete("missing-job").status_code == 404
