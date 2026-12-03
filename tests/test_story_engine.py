import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import story_engine


class FakeLiveLLM:
    def __init__(self, store, config):
        self.config = config
        self.store = store
        self.calls = []

    def generate(self, job_id, stage, prompt, **kwargs):
        self.store.path(job_id)
        self.calls.append(stage)
        if stage == "ideas" or stage in {"ideas_1", "ideas_2", "ideas_3"}:
            ideas = [{
                "title": f"ဖြစ်ရပ် {i}",
                "hook": ["မေးခွန်း", "မှတ်တမ်း", "အဖြေ"],
                "concrete_specifics": {"place": "မော်လမြိုင်", "period": "၁၉၂၀", "objects": ["မှတ်တမ်း"], "people_roles": ["သက်သေ"]},
                "unexplained_or_contradictory": "မရှင်းလင်းသေး",
                "label": "folklore", "source_ids": [], "risk_note": "စစ်ဆေးရန်",
            } for i in range(30)]
            text = json.dumps({"ideas": ideas}, ensure_ascii=False)
        elif stage == "ideas_critic":
            text = json.dumps({"scores": [{"index": i, "depth": 8, "strangeness": 7, "believability": 8, "freshness": 7, "total": 30} for i in range(30)]})
        elif stage == "script":
            text = "မော်လမြိုင်မှာ မှတ်တမ်းတစ်စောင် ပေါ်လာခဲ့ပါတယ်။ အဲဒီစာရွက်က မရှင်းလင်းသေးတဲ့ အဖြေတစ်ခုကို ချန်ထားခဲ့ပါတယ်။"
        else:
            text = "{}"
        return SimpleNamespace(text=text, input_tokens=10, output_tokens=20, thoughts_tokens=0, provider="gemini", model="test", attempts=1)


def test_live_engine_stages_do_not_use_demo_text(tmp_path: Path, monkeypatch):
    store = story_engine.JobStore(tmp_path / "jobs")
    state = store.create({"genres": ["folklore"], "duration_minutes": 1, "topic": "စမ်းသပ်"})
    cfg = {"stub_mode": False, "provider": "gemini", "model": "test", "_job_id": state["id"], "words_per_minute": 145, "seconds_per_image": 6}
    monkeypatch.setattr(story_engine, "JobStore", lambda _=None: store)
    monkeypatch.setattr(story_engine, "LLM", FakeLiveLLM)
    engine = tmp_path / "engine"
    engine.mkdir()
    research_data = {"scouts": [{"source_details": [], "candidates": []}]}
    ideas = story_engine.ideas_stage(engine, cfg, research_data, state["id"], [])
    assert len(ideas) == 5
    script = story_engine.script_stage(engine, cfg, ideas[0], state["id"], 1, [])
    assert "Stub response" not in script
    check = story_engine.checks(script, cfg, 1, ideas[0])
    counts = story_engine.outputs(engine, script, 1, cfg)
    assert isinstance(check, dict) and counts["chunk_count"] > 0


def test_live_malformed_json_retries_once_and_fails_in_burmese(tmp_path: Path):
    store = story_engine.JobStore(tmp_path / "jobs")
    state = store.create({"genres": ["folklore"], "duration_minutes": 1, "topic": "စမ်းသပ်"})

    class Malformed(FakeLiveLLM):
        def generate(self, job_id, stage, prompt, **kwargs):
            result = super().generate(job_id, stage, prompt, **kwargs)
            if stage == "ideas" or stage in {"ideas_1", "ideas_2", "ideas_3"}:
                result.text = "{not json"
            return result

    llm = Malformed(store, {"stub_mode": False, "provider": "gemini", "model": "test"})
    with pytest.raises(RuntimeError, match="JSON မမှန်ကန်"):
        story_engine.json_llm_call(llm, state["id"], "ideas", "return json", [])
    assert llm.calls == ["ideas", "ideas"]


@pytest.mark.parametrize("payload", [
    [{"name": "bare", "details": {"place": "နေရာ"}}],
    {"items": [{"title": "items", "specifics": {"place": "နေရာ"}}]},
    {"stories": [{"title": "stories", "concrete_specifics": {"place": "နေရာ"}}]},
    {"results": [{"title": "results", "details": {"place": "နေရာ"}}]},
])
def test_ideas_accepts_wrappers_and_field_aliases(payload):
    items = story_engine._idea_list(payload)
    assert len(items) == 1
    normalized = story_engine._normalize_idea(items[0])
    assert normalized["title"]
    assert story_engine.concrete(normalized)


def test_blacklist_is_relaxed_to_keep_five():
    items = [{"title": f"item-{i}", "concrete_specifics": {"place": "နေရာ"}} for i in range(2)]
    items += [{"title": f"elevator-{i}", "concrete_specifics": {"place": "နေရာ"}} for i in range(28)]
    clean, diagnostics = story_engine._idea_diagnostics(items, {})
    assert len(clean) == 2
    assert diagnostics["rejected_by_rule"]["cliche_blacklist"] == 28
