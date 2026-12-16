from pathlib import Path

from app.idea_engine import IdeaEngine, IdeaStore, ScriptWriter


def cfg():
    return {"stub_mode": True, "provider": "stub", "model": "stub"}


def make_idea(tmp_path: Path):
    store = IdeaStore(tmp_path / "ideas")
    batch = IdeaEngine(store, cfg()).generate(count=1)
    idea_id = batch["ideas"][0]["id"]
    store.choose(idea_id)
    return store, idea_id


def test_stub_script_needs_no_source_pack_and_persists(tmp_path):
    store, idea_id = make_idea(tmp_path)
    result = ScriptWriter(store, cfg()).generate(idea_id, "short")
    current = result["versions"][-1]
    assert current["text"]
    assert "ခင်ဗျား" in current["text"]
    assert current["route"] == "stub"
    assert current["char_count"] == len(current["text"])


def test_edits_and_restore_keep_versions(tmp_path):
    store, idea_id = make_idea(tmp_path)
    writer = ScriptWriter(store, cfg())
    first = writer.generate(idea_id)
    first_id = first["current_version_id"]
    edited = writer.save_edit(idea_id, "ခင်ဗျားက ဒီမြင်ကွင်းကို မမေ့နိုင်ဘူး။")
    assert len(edited["versions"]) == 2
    restored = writer.restore(idea_id, first_id)
    assert restored["current_version_id"] == first_id
    assert writer.current(idea_id)["current"]["text"] == first["versions"][0]["text"]


def test_quality_route_uses_at_most_two_calls(tmp_path):
    store, idea_id = make_idea(tmp_path)
    class Provider:
        def __init__(self): self.calls = []
        def generate(self, prompt, **kwargs):
            self.calls.append(kwargs)
            return {"text": "ခင်ဗျားက လက်ဖက်ရည်ဆိုင်မှာ ထိုင်နေတယ်။ ဒါပေမဲ့ မေးခွန်းတစ်ခု ရှိတယ်။", "finish_reason": "STOP", "sources": [], "grounding_used": False}
        def generate_vision(self, *args, **kwargs): raise AssertionError
    provider = Provider()
    config = {"stub_mode": False, "provider": "fake", "model": "legacy", "models": {"bulk": "bulk", "quality": "quality"}, "retry": {"max_attempts": 1}, "quota_counter_path": tmp_path / "counts.json"}
    result = ScriptWriter(store, config, provider).generate(idea_id)
    assert len(provider.calls) == 1
    assert provider.calls[0]["model"] == "quality"
    assert provider.calls[0]["grounded"] is False
    assert result["versions"][-1]["route"] == "quality"


def test_existing_saved_script_api_has_current_text_and_counts(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import app.main as main

    store, idea_id = make_idea(tmp_path)
    ScriptWriter(store, cfg()).generate(idea_id, "short")
    monkeypatch.setattr(main, "idea_store", store)
    monkeypatch.setattr(main, "settings", cfg)
    response = TestClient(main.app).get(f"/api/ideas/{idea_id}/script")
    assert response.status_code == 200
    payload = response.json()
    assert payload["current"]["text"]
    assert payload["current"]["char_count"] == len(payload["current"]["text"])
    assert payload["current"]["sentence_count"] > 0
    assert payload["versions"]
