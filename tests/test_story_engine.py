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
    state = store.create({"genres": ["folklore"], "duration_minutes": 1, "topic": "စမ်းသပ်", "script": "တစ်ခါက ရွာလေးတစ်ရွာမှာ ဇာတ်လမ်းတစ်ပုဒ် ရှိခဲ့ပါတယ်။"})
    cfg = {"stub_mode": False, "provider": "gemini", "model": "test", "_job_id": state["id"], "words_per_minute": 145, "seconds_per_image": 6}
    monkeypatch.setattr(story_engine, "JobStore", lambda _=None: store)
    monkeypatch.setattr(story_engine, "LLM", FakeLiveLLM)
    engine = tmp_path / "engine"
    engine.mkdir()
    research_data = {"scouts": [{"source_details": [], "candidates": []}]}
    ideas = story_engine.ideas_stage(engine, cfg, research_data, state["id"], [])
    assert len(ideas) == 5
    script = story_engine.script_stage(engine, cfg, ideas[0], state["id"], 1, [])
    assert "Stub response" not in script.text
    check = story_engine.checks(script.text, cfg, 1, ideas[0])
    counts = story_engine.outputs(engine, script.text, 1, cfg)
    assert isinstance(check, dict) and counts["chunk_count"] > 0


class ResumeLiveLLM(FakeLiveLLM):
    def generate(self, job_id, stage, prompt, **kwargs):
        if stage.startswith("deepen_"):
            text = json.dumps({"facts": [{"id": "F001", "claim": "မှတ်တမ်းတစ်ခု ရှိသည်", "source_id": "S001", "domain": "archive", "snippet": "မှတ်တမ်းတစ်ခု ရှိသည်", "status": "SUPPORTED"}]}, ensure_ascii=False)
        elif stage == "fact_verify":
            text = json.dumps([{"id": "F001", "status": "SUPPORTED"}], ensure_ascii=False)
        elif stage == "script":
            text = json.dumps([
                {"text": "မှတ်တမ်းတစ်ခု ရှိတယ်။", "kind": "FACT", "fact_ids": ["F001"]},
                {"text": "ဒီအကြောင်းကိုတော့ အတည်မပြုနိုင်သေးဘူး။", "kind": "LIMIT", "fact_ids": []},
                {"text": "ဒီမှတ်တမ်းရဲ့ အဖြေကို ဘယ်လိုရှာဖွေသင့်မလဲ။", "kind": "OPEN", "fact_ids": []},
            ], ensure_ascii=False)
        elif stage == "script_judge":
            text = json.dumps([{"index": 0, "status": "SUPPORTED"}, {"index": 1, "status": "SUPPORTED"}, {"index": 2, "status": "SUPPORTED"}], ensure_ascii=False)
        else:
            return super().generate(job_id, stage, prompt, **kwargs)
        self.store.path(job_id)
        self.calls.append(stage)
        return SimpleNamespace(text=text, input_tokens=10, output_tokens=20, thoughts_tokens=0, finish_reason="STOP", provider="gemini", model="test", attempts=1)


def test_main_resume_pick_runs_live_pipeline_and_writes_raw_replies(tmp_path, monkeypatch, capsys):
    store = story_engine.JobStore(tmp_path / "jobs")
    monkeypatch.setattr(story_engine, "ROOT", tmp_path)
    monkeypatch.setattr(story_engine, "JobStore", lambda _=None: store)
    monkeypatch.setattr(story_engine, "load_config", lambda: {"stub_mode": False, "provider": "gemini", "model": "test", "words_per_minute": 1, "seconds_per_image": 6, "deepening_searches": 1})
    monkeypatch.setattr(story_engine, "research_stage", lambda *args: {"scouts": [{"source_details": [{"url": "https://example.test/a", "domain": "example.test"}], "candidates": []}]})
    llm = ResumeLiveLLM(store, {"stub_mode": False})
    monkeypatch.setattr(story_engine, "LLM", lambda *args, **kwargs: llm)
    monkeypatch.setattr(story_engine, "_style_issues", lambda *args: [])
    checked_minutes = []
    monkeypatch.setattr(story_engine, "checks", lambda *args: (checked_minutes.append(args[2]) or {"pass": True, "stats_pass": True, "estimated_duration_minutes": 5, "latin_count": 0}))
    monkeypatch.setattr(story_engine.sys, "argv", ["story_engine.py", "--genres", "folklore,mystery", "--minutes", "5", "--no-style"])
    assert story_engine.main() == 0
    job_id = next((tmp_path / "out").iterdir()).name
    monkeypatch.setattr(story_engine.sys, "argv", ["story_engine.py", "--genres", "folklore,mystery", "--minutes", "5", "--resume", f"out/{job_id}", "--pick", "1", "--no-style", "--force"])
    assert story_engine.main() == 0
    engine = tmp_path / "out" / job_id / "engine"
    assert (tmp_path / "out" / job_id / "engine_report.md").read_text(encoding="utf-8").startswith("# Engine Report")
    assert (engine / "script.txt").exists() and (engine / "voice_job").exists()
    assert all((engine / name).exists() for name in ("script_raw.txt", "verifier_raw.txt", "judge_raw.txt"))
    assert 0.25 in checked_minutes
    assert "TARGET LOWERED TO 0.2 MINUTES" in capsys.readouterr().out


def test_live_malformed_json_retries_once_and_fails_in_burmese(tmp_path: Path):
    store = story_engine.JobStore(tmp_path / "jobs")
    state = store.create({"genres": ["folklore"], "duration_minutes": 1, "topic": "စမ်းသပ်", "script": "တစ်ခါက ရွာလေးတစ်ရွာမှာ ဇာတ်လမ်းတစ်ပုဒ် ရှိခဲ့ပါတယ်။"})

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


def test_prompt_fills_all_placeholders_and_includes_full_reference(tmp_path, monkeypatch):
    monkeypatch.setattr(story_engine, "ROOT", tmp_path)
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "writer.md").write_text("{{reference_scripts}} {{facts}} {{style_notes}} {{previous_draft}} {{user_note}} {{target_minutes}}", encoding="utf-8")
    result = story_engine.load_prompt("writer.md", {"reference_scripts": "အပြည့်အစုံ", "facts": "အချက်", "style_notes": "စတိုင်", "previous_draft": "ဟောင်း", "user_note": "မှတ်ချက်", "target_minutes": 3})
    assert "အပြည့်အစုံ" in result and "{{" not in result


def test_marker_stripping_and_writer_unused_facts():
    clean = story_engine.strip_fact_markers("အချက် [F001]၊ နောက်တစ်ချက်၊[F002]။")
    assert "[F" not in clean and "၊။" not in clean and "၊၊။" not in clean
    script, bullets, unused, missing = story_engine._parse_writer_reply("BULLETS:\n- လေသံ\nSCRIPT:\nအကြောင်းအရာ [F001]။\nUNUSED:\n- F002")
    assert script.startswith("အကြောင်းအရာ") and "လေသံ" in bullets and "F002" in unused and not missing


def test_writer_heading_parser_reports_missing_heading():
    script, bullets, unused, missing = story_engine._parse_writer_reply("SCRIPT:\nဇာတ်လမ်း")
    assert script == "ဇာတ်လမ်း" and bullets == "" and unused == "" and missing == ["BULLETS", "UNUSED"]


def test_warnings_use_stripped_narration(tmp_path, monkeypatch):
    monkeypatch.setattr(story_engine, "ROOT", tmp_path)
    (tmp_path / "style" / "samples").mkdir(parents=True)
    (tmp_path / "style" / "samples" / "best_a.txt").write_text("မတူညီသော ရည်ညွှန်းစာ", encoding="utf-8")
    warnings = story_engine.script_warnings("အချက် [F001]။ အချက်။", {"facts": [{"id": "F001"}]})
    assert any(item["type"] == "duplicate_sentence" for item in warnings)
    assert not any("[F001]" in item.get("text", "") for item in warnings)
