from pathlib import Path
from app.jobs import JobStore

def test_job_artifacts_are_utf8(tmp_path: Path):
    store = JobStore(tmp_path)
    state = store.create({"genres": ["Folklore"], "duration_minutes": 3, "topic": "မိုးရေ", "script": "တစ်ခါက ရွာလေးတစ်ရွာမှာ ဇာတ်လမ်းတစ်ပုဒ် ရှိခဲ့ပါတယ်။"})
    assert store.load(state["id"])["input"]["topic"] == "မိုးရေ"
    result = {"stage": "research", "summary": "မြန်မာစာ", "data": {"text": "မင်္ဂလာပါ"}}
    store.save_stage(state, "research", result)
    assert "မင်္ဂလာပါ" in (tmp_path / state["id"] / "research.md").read_text(encoding="utf-8")
