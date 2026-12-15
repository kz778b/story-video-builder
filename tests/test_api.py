from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)

def test_health():
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"

def test_create_job_and_get_status():
    response = client.post("/api/jobs", json={"presentation": "history", "genres": ["Folklore", "Adventure"], "duration_minutes": 4, "topic": "မင်္ဂလာပါ", "script": "တစ်ခါက ရွာလေးတစ်ရွာမှာ ဇာတ်လမ်းတစ်ပုဒ် ရှိခဲ့ပါတယ်။"})
    assert response.status_code == 202
    job = response.json()
    script = client.get(f"/api/jobs/{job['id']}/script")
    assert script.status_code == 200
    assert set(script.json()) == {"text", "path", "exists"}
    assert job["progress"] == {"current": 0, "total": 3, "message": "Queued"}
    import time
    for _ in range(100):
        job = client.get(f"/api/jobs/{job['id']}").json()
        if job["status"] not in {"queued", "running"}:
            break
        time.sleep(0.02)
    assert job["status"] == "waiting_for_approval"
    assert job["approval"]["stage"] == "voice"
    detail = client.get(f"/api/jobs/{job['id']}")
    assert detail.status_code == 200
    assert detail.json()["input"]["topic"] == "မင်္ဂလာပါ"

def test_invalid_job():
    response = client.post("/api/jobs", json={"genres": [], "duration_minutes": 0, "script": "တစ်ခါက ရွာလေးတစ်ရွာမှာ ဇာတ်လမ်းတစ်ပုဒ် ရှိခဲ့ပါတယ်။"})
    assert response.status_code == 422
