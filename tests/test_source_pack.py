import json
from pathlib import Path

from app.idea_engine import IdeaEngine, IdeaStore, OpenSourceFetcher, SourcePackEngine, SourcePackStore


def cfg():
    return {"stub_mode": True, "provider": "stub", "model": "stub"}


def make_idea(tmp_path: Path):
    ideas = IdeaStore(tmp_path / "ideas")
    batch = IdeaEngine(ideas, cfg()).generate(count=1)
    return ideas, batch["ideas"][0]["id"]


def test_stub_source_pack_is_persisted_and_structured(tmp_path):
    ideas, idea_id = make_idea(tmp_path)
    packs = SourcePackStore(tmp_path / "ideas")
    pack = SourcePackEngine(ideas, packs, cfg()).build(idea_id)
    assert len(pack["ingredients"]) == 2
    assert all(set(("text_my", "kind", "source_title", "source_url", "selected")) <= set(item) for item in pack["ingredients"])
    assert pack["metadata"]["sources_contributed"] == ["semantic_scholar", "wikipedia"]
    assert packs.get(idea_id)["idea_id"] == idea_id


def test_selection_survives_rebuild(tmp_path):
    ideas, idea_id = make_idea(tmp_path)
    packs = SourcePackStore(tmp_path / "ideas")
    engine = SourcePackEngine(ideas, packs, cfg())
    first = engine.build(idea_id)
    selected_text = first["ingredients"][0]["text_my"]
    engine.select(idea_id, selected_texts=[selected_text])
    rebuilt = engine.build(idea_id)
    assert rebuilt["selection_preserved"] is True
    assert rebuilt["ingredients"][0]["selected"] is True


def test_fetchers_parse_fake_semantic_scholar_json(tmp_path):
    class Response:
        status = 200
        headers = {"Content-Type": "application/json"}
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, limit): return json.dumps({"data": [{"title": "A paper", "abstract": "A concrete abstract", "year": 2024, "venue": "Test", "openAccessPdf": {"url": "https://example.org/a.pdf"}}]}).encode()
    fetcher = OpenSourceFetcher(SourcePackStore(tmp_path / "ideas"), opener=lambda request, timeout: Response())
    rows = fetcher.semantic_scholar("fear habit")
    assert rows[0]["title"] == "A paper"
    assert rows[0]["url"].endswith("a.pdf")


def test_fetcher_failure_is_soft(tmp_path):
    def down(request, timeout):
        raise OSError("offline")
    fetcher = OpenSourceFetcher(SourcePackStore(tmp_path / "ideas"), opener=down)
    assert fetcher.gather(["one query"]) == []
    assert "semantic_scholar" in fetcher.errors


def test_live_source_pack_structured_calls_are_not_grounded(tmp_path):
    ideas, idea_id = make_idea(tmp_path)
    class Provider:
        def __init__(self): self.calls = []
        def generate(self, prompt, **kwargs):
            self.calls.append(kwargs)
            if "queries" in prompt:
                return {"text": json.dumps({"queries": ["fear habit psychology", "famous fear experiment", "decision making statistics"]}), "finish_reason": "STOP", "sources": [], "grounding_used": False}
            rows = [{"text_my": "တိကျသော လူ့အတွေ့အကြုံတစ်ခု။", "kind": "human_scene", "source_title": "A source", "source_url": "https://example.org"}]
            return {"text": json.dumps({"ingredients": rows}, ensure_ascii=False), "finish_reason": "STOP", "sources": [], "grounding_used": False}
        def generate_vision(self, *args, **kwargs): raise AssertionError
    class Fetcher:
        contributed = {"wikipedia"}
        errors = {}
        def gather(self, queries): return [{"source": "wikipedia", "title": "A source", "abstract": "A note", "url": "https://example.org"}]
    provider = Provider()
    config = {"stub_mode": False, "provider": "fake", "model": "legacy", "models": {"bulk": "bulk", "quality": "quality"}, "retry": {"max_attempts": 1}, "quota_counter_path": tmp_path / "counts.json"}
    pack = SourcePackEngine(ideas, SourcePackStore(tmp_path / "ideas"), config, provider=provider, fetcher=Fetcher()).build(idea_id)
    assert len(provider.calls) == 2
    assert all(call["grounded"] is False for call in provider.calls)
    assert pack["ingredients"][0]["text_my"]


def test_live_pack_uses_model_only_when_sources_are_empty(tmp_path):
    ideas, idea_id = make_idea(tmp_path)
    class Provider:
        def __init__(self): self.calls = []
        def generate(self, prompt, **kwargs):
            self.calls.append((prompt, kwargs))
            if "queries" in prompt:
                return {"text": json.dumps({"queries": ["one", "two", "three"]}), "finish_reason": "STOP", "sources": [], "grounding_used": False}
            rows = [{"text_my": "ရွေးချယ်ထားသော အကြံမှ ဖန်တီးထားသည့် လူ့မြင်ကွင်း။", "kind": "human_scene", "source_title": "Chosen idea", "source_url": "idea-only"}]
            return {"text": json.dumps({"ingredients": rows}, ensure_ascii=False), "finish_reason": "STOP", "sources": [], "grounding_used": False}
        def generate_vision(self, *args, **kwargs): raise AssertionError
    class EmptyFetcher:
        contributed = set()
        errors = {"semantic_scholar": "HTTP 429 Too Many Requests"}
        status = {"semantic_scholar": {"status": "rate_limited", "rows": 0}}
        def gather(self, queries): return []
    provider = Provider()
    config = {"stub_mode": False, "provider": "fake", "model": "legacy", "models": {"bulk": "bulk", "quality": "quality"}, "retry": {"max_attempts": 1}, "quota_counter_path": tmp_path / "counts.json"}
    pack = SourcePackEngine(ideas, SourcePackStore(tmp_path / "ideas"), config, provider=provider, fetcher=EmptyFetcher()).build(idea_id)
    assert pack["metadata"]["model_only"] is True
    assert pack["metadata"]["sources_contributed"] == []
    assert pack["ingredients"][0]["source_url"] == "idea-only"
    assert "All sources were unavailable" in provider.calls[1][0]
