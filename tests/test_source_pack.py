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
