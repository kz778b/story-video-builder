import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.idea_engine import IDEA_PROMPT, IdeaEngine, IdeaStore
from app.main import app


def offline_config():
    return {"stub_mode": True, "provider": "stub", "model": "stub"}


def test_stub_generates_and_persists_unicode_batch(tmp_path: Path):
    store = IdeaStore(tmp_path / "ideas")
    batch = IdeaEngine(store, offline_config()).generate("အိပ်မက်", 10)
    assert len(batch["ideas"]) == 10
    assert all(all(isinstance(idea[field], str) and idea[field] for field in ("title_my", "hook_my", "angle_my", "why_it_works_my", "setting_my")) for idea in batch["ideas"])
    assert list((tmp_path / "ideas").glob("*.json"))
    assert "မြန်မာ" in (tmp_path / "ideas" / f"{batch['id']}.json").read_text(encoding="utf-8")


def test_choice_survives_new_store_instance(tmp_path: Path):
    folder = tmp_path / "ideas"
    first = IdeaStore(folder)
    batch = IdeaEngine(first, offline_config()).generate(count=2)
    chosen_id = batch["ideas"][1]["id"]
    first.choose(chosen_id)
    second = IdeaStore(folder)
    loaded = second.get_batch(batch["id"])
    assert loaded["chosen_idea_id"] == chosen_id
    assert [idea["chosen"] for idea in loaded["ideas"]] == [False, True]


def test_prompt_encodes_owner_rules():
    lowered = IDEA_PROMPT.lower()
    for phrase in ("human", "feelings", "behaviour", "international", "localize", "myanmar", "question-form", "no topic avoidance", "fact-checking"):
        assert phrase in lowered


class FakeProvider:
    def __init__(self):
        self.calls = []

    def generate(self, prompt, **kwargs):
        self.calls.append(kwargs)
        ideas = [{field: f"{field} {index}" for field in ("title_my", "hook_my", "angle_my", "why_it_works_my", "setting_my")} for index in range(2)]
        return {"text": json.dumps({"ideas": ideas}, ensure_ascii=False), "sources": [], "grounding_used": False, "finish_reason": "STOP"}

    def generate_vision(self, prompt, images, **kwargs):
        raise AssertionError("vision is not used")


def test_live_grounding_falls_back_to_plain_generation(tmp_path: Path):
    provider = FakeProvider()
    config = {"stub_mode": False, "provider": "fake", "model": "fake", "models": {"bulk": "bulk-test", "quality": "quality-test"}, "retry": {"max_attempts": 1}}
    batch = IdeaEngine(IdeaStore(tmp_path), config, provider=provider).generate(count=2)
    assert len(provider.calls) == 2
    assert provider.calls[0]["model"] == "bulk-test"
    assert provider.calls[1]["model"] == "quality-test"
    assert provider.calls[0]["grounded"] is True
    assert provider.calls[1]["grounded"] is False
    assert batch["metadata"]["grounding_fallback"] is True
    assert batch["metadata"]["grounding_used"] is False


def test_ideas_api_and_page_are_isolated(tmp_path: Path, monkeypatch):
    import app.main as main
    monkeypatch.setattr(main, "idea_store", IdeaStore(tmp_path / "ideas"))
    monkeypatch.setattr(main, "settings", offline_config)
    client = TestClient(app)
    assert client.get("/ideas").status_code == 200
    response = client.post("/api/ideas", json={"hint": "မိုး", "count": 2})
    assert response.status_code == 201
    batch = response.json()
    assert len(batch["ideas"]) == 2
    assert client.get("/api/ideas").json()["batches"][0]["id"] == batch["id"]
    chosen = client.post(f"/api/ideas/{batch['ideas'][0]['id']}/choose")
    assert chosen.status_code == 200
    assert client.get("/api/ideas").json()["batches"][0]["chosen_idea_id"] == batch["ideas"][0]["id"]


def test_ideas_api_rejects_bad_count(tmp_path: Path, monkeypatch):
    import app.main as main
    monkeypatch.setattr(main, "idea_store", IdeaStore(tmp_path / "ideas"))
    monkeypatch.setattr(main, "settings", offline_config)
    assert TestClient(app).post("/api/ideas", json={"count": 31}).status_code == 422
