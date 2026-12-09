from app.jobs import JobStore
from app.llm import LLM, StubProvider

def test_stub_llm_is_offline_and_logs_usage(tmp_path):
    store = JobStore(tmp_path)
    state = store.create({"genres": ["History"], "duration_minutes": 2, "topic": None, "script": "တစ်ခါက ရွာလေးတစ်ရွာမှာ ဇာတ်လမ်းတစ်ပုဒ် ရှိခဲ့ပါတယ်။"})
    llm = LLM(store, {"stub_mode": True, "provider": "gemini", "model": "gemini-2.5-flash"}, StubProvider())
    result = llm.generate(state["id"], "research", "မေးခွန်း")
    assert result.provider == "stub"
    log = (tmp_path / state["id"] / "llm_usage.jsonl").read_text(encoding="utf-8")
    assert "gemini" not in log.lower()
    assert "api_key" not in log.lower()
