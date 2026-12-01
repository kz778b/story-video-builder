from pathlib import Path

from app.jobs import JobStore
from app.llm import LLM, LLMResult, StubProvider
from app.stages import research


def test_stub_research_returns_eight_offline_scouts(tmp_path: Path):
    store = JobStore(tmp_path)
    state = store.create({"genres": ["folklore", "local beliefs"], "duration_minutes": 5, "topic": "မိုးရေ"})
    result = research.run(state, {})
    scouts = result["data"]["scouts"]
    assert result["stub"] is True
    assert len(scouts) == 8
    assert all(scout["source_urls"] == [] for scout in scouts)
    assert all(scout["label"] == "uncertain" for scout in scouts)


def test_grounded_llm_records_grounding_and_sources(tmp_path: Path):
    store = JobStore(tmp_path)
    state = store.create({"genres": ["folklore"], "duration_minutes": 1, "topic": None})

    class FakeGroundedProvider:
        def generate_with_grounding(self, prompt: str):
            return {"text": "grounded", "input_tokens": 4, "output_tokens": 6,
                    "sources": [{"title": "Example", "url": "https://example.test/source"}],
                    "grounding_available": True, "grounding_error": None}

    result = LLM(store, {"stub_mode": False, "provider": "gemini", "model": "gemini-3.8-flash"}, FakeGroundedProvider()).generate(
        state["id"], "research_scout_1", "ရှာဖွေပါ", grounded=True
    )
    assert result.grounding_available is True
    assert result.sources[0]["url"] == "https://example.test/source"
    assert '"grounding_available": true' in (tmp_path / state["id"] / "llm_usage.jsonl").read_text(encoding="utf-8")
