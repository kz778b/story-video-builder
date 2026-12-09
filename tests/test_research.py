from pathlib import Path

from app.jobs import JobStore
from app.llm import LLM
from app.stages import research


def test_stub_research_returns_eight_offline_scouts(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(research, "settings", lambda: {"stub_mode": True, "max_scouts": 8})
    store = JobStore(tmp_path)
    state = store.create({"genres": ["folklore", "local beliefs"], "duration_minutes": 5, "topic": "မိုးရေ", "script": "တစ်ခါက ရွာလေးတစ်ရွာမှာ ဇာတ်လမ်းတစ်ပုဒ် ရှိခဲ့ပါတယ်။"})
    result = research.run(state, {})
    scouts = result["data"]["scouts"]
    assert result["stub"] is True
    assert len(scouts) == 8
    assert all(len(scout["candidates"]) == 3 for scout in scouts)
    assert all(scout["source_urls"] == [] for scout in scouts)
    assert all(scout["grounding_used"] is False for scout in scouts)
    assert all(scout["unverified"] is True for scout in scouts)


def test_vertex_redirect_is_resolved_and_domains_are_kept():
    source = research._normalize_sources([{
        "title": "Archive record",
        "url": "https://vertexaisearch.cloud.google.com/grounding-api-redirect?url=https%3A%2F%2Fexample.edu%2Frecord",
    }])
    assert source[0]["url"] == "https://example.edu/record"
    assert source[0]["domain"] == "example.edu"
    assert source[0]["quality"] == "preferred"


def test_real_research_retries_without_sources_and_marks_unverified(tmp_path: Path, monkeypatch):
    store = JobStore(tmp_path)
    state = store.create({"genres": ["folklore"], "duration_minutes": 5, "topic": "ဒေသခံယုံကြည်မှု", "script": "တစ်ခါက ရွာလေးတစ်ရွာမှာ ဇာတ်လမ်းတစ်ပုဒ် ရှိခဲ့ပါတယ်။"})
    config = {"stub_mode": False, "provider": "gemini", "model": "gemini-3.8-flash",
              "max_scouts": 1, "research": {"concurrency": 1}, "retry": {"max_attempts": 1}}
    monkeypatch.setattr(research, "settings", lambda: config)
    monkeypatch.setattr(research, "JobStore", lambda: store)

    class FakeResult:
        def __init__(self, sources):
            self.text = '{"candidates":[{"title":"ရှားပါးဖြစ်ရပ်","burmese_summary":"အကျဉ်းချုပ်","key_facts":[{"claim":"၁၉၂၀ ခုနှစ်တွင် ဖြစ်သည်","evidence_status":"supported"}],"concrete_specifics":{"place":"မော်လမြိုင်","period":"၁၉၂၀","objects":["မှတ်တမ်း"],"people_roles":["သက်သေ"]},"unexplained_or_contradictory":"မရှင်းလင်းသေး","documented_vs_legend":"မှတ်တမ်းနှင့် ဒဏ္ဍာရီ ခွဲခြားရန်လို","open_questions":["ဘာကြောင့်လဲ"],"narrative_hook":"မေးခွန်းထုတ်စရာ"}]}'
            self.sources = sources
            self.grounding_available = bool(sources)
            self.grounding_error = None

    class FakeLLM:
        calls = []
        def __init__(self, store, config):
            pass
        def generate(self, job_id, stage, prompt, grounded=False, **kwargs):
            self.calls.append(prompt)
            if len(self.calls) == 1:
                return FakeResult([])
            if len(self.calls) == 2:
                return FakeResult([{"title": "Archive", "url": "https://museum.org/item"}])
            class Converted:
                text = '{"candidates":[{"title":"ရှားပါးဖြစ်ရပ်","burmese_summary":"အကျဉ်းချုပ်","key_facts":[{"claim":"၁၉၂၀ ခုနှစ်တွင် ဖြစ်သည်","evidence_status":"supported"}],"label":"documented_fact"}]}'
            return Converted()

    monkeypatch.setattr(research, "LLM", FakeLLM)
    result = research.run(state, {})
    scout = result["data"]["scouts"][0]
    assert len(FakeLLM.calls) == 3
    assert scout["grounding_used"] is True
    assert scout["source_count"] == 1
    assert scout["source_details"][0]["domain"] == "museum.org"
    assert scout["candidates"][0]["key_facts"][0]["evidence_status"] == "supported"


def test_memory_only_claims_are_flagged(tmp_path: Path):
    store = JobStore(tmp_path)
    state = store.create({"genres": ["folklore"], "duration_minutes": 1, "topic": None, "script": "တစ်ခါက ရွာလေးတစ်ရွာမှာ ဇာတ်လမ်းတစ်ပုဒ် ရှိခဲ့ပါတယ်။"})
    result = research._parse_response(
        '{"candidates":[{"title":"စမ်းသပ်","key_facts":[{"claim":"မှတ်ဉာဏ်မှသာ","evidence_status":"memory_only"}],"label":"documented_fact"}]}',
        "folklore and local beliefs", [], False, 0, True,
    )
    candidate = result["candidates"][0]
    assert candidate["label"] == "uncertain"
    assert candidate["key_facts"][0]["verification_note"] == "verify before use"
