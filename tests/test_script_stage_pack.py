import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.idea_engine.script_writer import SCRIPT_PROMPT
from app.jobs import JobStore
from app.research_pack import ResearchPackStore
from app.script_stage import (
    BAND_MAX,
    BAND_MIN,
    CRITIQUE_MAX_OUTPUT_TOKENS,
    MISSING_RESEARCH_MY,
    SCRIPT_MAX_OUTPUT_TOKENS,
    STRUCTURED_REASONING_MAX_TOKENS,
    TARGET_CHARS,
    ScriptStageError,
    ScriptStageService,
    check_length_band,
    length_band_warning,
    parse_critique,
)

CARD = {
    "candidate_id": "b1-c1",
    "bucket": 1,
    "title_my": "နှလုံးခုန်နှေးသော ဖျံများ",
    "hook_my": "ရေအောက်မှာ နှလုံးခုန်နှေးသွားတဲ့ ဖျံတွေအကြောင်း။",
    "assumed_answer": "ဖျံတွေ ရေအောက်မှာ အသက်မရှူနိုင်လို့ နှလုံးခုန်နှေးတာ။",
    "mechanism": "diving reflex က နှလုံးခုန်နှုန်းကို လျှော့ချတယ်။",
    "layers": ["အလွှာ ၁", "အလွှာ ၂", "အလွှာ ၃", "အလွှာ ၄"],
    "concrete_example": "ဖျံစမ်းသပ်ချက်",
    "changed_view": "အရင် → အခု",
    "source_seed_ids": ["seed-1"],
}

PACK = {
    "main_question": "ဖျံတွေ ဘာကြောင့် နှလုံးခုန်နှေးတာလဲ?",
    "assumed_answer": "အသက်မရှူနိုင်လို့။",
    "mechanism": "Diving reflex က နှလုံးခုန်နှုန်းကို လျှော့ချတယ်။",
    "evidence": [
        {"fact": "Diving seals lower their heart rate through the diving reflex.",
         "why_it_matters": "Mechanism ကို ရှင်းပြတယ်။", "source": "https://example.org/a"},
    ],
    "layers": [{"question": "ဘာကြောင့်လဲ?", "evidence": ["Diving seals lower their heart rate."]}],
    "myanmar_connection": "none found",
    "uncertainties": ["ဂဏန်း ၁၉၃၀ အတိအကျကို မသေချာပါ။ ၁၉၂၀–၁၉၄၀ ကြားဟုသာ ပြောနိုင်သည်။"],
    "forbidden": ["မူရင်း ဗီဒီယိုရဲ့ အစီအစဉ်အတိုင်း မစီရ။ ကိုယ်ပိုင် ဥပမာအစီအစဉ် သုံးပါ။"],
}

OUTLINE = {
    "hook_scene": "ရေအောက် နက်နက်မှာ ဖျံတစ်ကောင် နှလုံးခုန်နှေးသွားတယ်။",
    "big_question": "ဘာကြောင့် နှလုံးခုန်နှေးတာလဲ?",
    "sections": [
        {"question": "ပထမ", "evidence": "Diving reflex", "turn": "နောက်တစ်ခု", "target_chars": 2750},
        {"question": "ဒုတိယ", "evidence": "Study", "turn": "နောက်တစ်ခု", "target_chars": 2750},
        {"question": "တတိယ", "evidence": "Limits", "turn": "နောက်တစ်ခု", "target_chars": 2750},
        {"question": "စတုတ္ထ", "evidence": "Life", "turn": "အဆုံး", "target_chars": 2750},
    ],
    "mid_turn": "ထင်ထားတဲ့ အဖြေ ကွဲသွားတယ်။",
    "ending_takeaway": "အရင် → အခု။",
}

RESEARCH_VERSION = {
    "id": "research-v1",
    "status": "complete",
    "pack": PACK,
    "outline": OUTLINE,
}

CRITIQUE = {
    "summary_my": "အစပိုင်း နည်းနည်းနှေးသည်။ ကျန်အပိုင်းများ ကောင်းပါသည်။",
    "weak_hook": [{
        "problem": "ပထမစာကြောင်းက မြင်ကွင်းမစသေးပါ။",
        "evidence": "ခင်ဗျား ဒီအကြောင်းကို နားထောင်ကြည့်ပါ။",
        "fix": "ရေအောက်မြင်ကွင်းနဲ့ ချက်ချင်းစပါ။",
    }],
    "repetition_drag": [],
    "unsupported_facts": [{
        "problem": "ဂဏန်းတစ်ခု pack ထဲမရှိပါ။",
        "evidence": "၁၉၃၀ ခုနှစ်မှာ သုတေသနလုပ်ခဲ့တယ်။",
        "fix": "၁၉၂၀–၁၉၄၀ ကြားဟု မသေချာကြောင်း ပြောပါ။",
    }],
    "uncertainty_as_fact": [],
    "forbidden_copied": [],
    "length_problems": [],
    "strengths": ["အဆုံးသတ် takeaway ရှင်းလင်းသည်။"],
    "fixes": ["ရေအောက်မြင်ကွင်းနဲ့ ချက်ချင်းစပါ။", "၁၉၂၀–၁၉၄၀ ကြားဟု မသေချာကြောင်း ပြောပါ။"],
}

PRICES = {
    "google/gemini-3.8-flash": {"prompt": 0.000001, "completion": 0.000002},
    "deepseek/deepseek-v4.1-flash-1214": {"prompt": 0.0000001, "completion": 0.0000005},
}


class FakeChampionService:
    def __init__(self, card=CARD):
        self.card = card

    def state(self):
        return {"rounds": [{"chosen": self.card, "shown": [self.card]}],
                "last_choice": {"candidate_id": self.card["candidate_id"]}}


class FakeProvider:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def generate(self, prompt, **kwargs):
        self.calls.append({"prompt": prompt, **kwargs})
        entry = self.responses.pop(0)
        if isinstance(entry, BaseException):
            raise entry
        if isinstance(entry, dict):
            payload = {"text": "", "input_tokens": 100, "output_tokens": 50,
                       "finish_reason": "STOP", "cost_usd": 0.001}
            payload.update(entry)
            return payload
        return {"text": entry, "input_tokens": 100, "output_tokens": 50,
                "finish_reason": "STOP", "cost_usd": 0.001}

    def generate_vision(self, prompt, images, **kwargs):
        raise AssertionError("vision is not used")


def install_fake_openrouter(monkeypatch, provider):
    class Adapter:
        def __init__(self, config):
            self.config = config

        def generate(self, prompt, **kwargs):
            return provider.generate(prompt, **kwargs)

    monkeypatch.setattr("app.llm.OpenRouterProvider", Adapter)


def live_config(tmp_path, *, stub=False):
    return {
        "stub_mode": stub,
        "provider": "fake",
        "model": "fake",
        "roles": {
            "draft": "google/gemini-3.8-flash",
            "revision": "google/gemini-3.8-flash",
            "critique": "deepseek/deepseek-v4.1-flash-1214",
        },
        "retry": {"max_attempts": 3, "backoff_seconds": 0},
        "timeout_seconds": 240,
        "script_thinking_budget": 512,
        "cost_usage_path": tmp_path / "costs.jsonl",
        "quota_counter_path": tmp_path / "counts.json",
        "openrouter": {
            "prices": PRICES,
            "draft_max_output_tokens": 24000,
            "revision_max_output_tokens": 24000,
            "critique_max_output_tokens": 24000,
            "structured_reasoning": {"max_tokens": 8000},
        },
    }


def save_research(tmp_path, versions=None):
    versions = versions if versions is not None else [RESEARCH_VERSION]
    store = ResearchPackStore(tmp_path / "ideas")
    store.save({
        "idea_id": "idea-b1-c1",
        "versions": versions,
        "current_version_id": versions[-1]["id"] if versions else None,
    })


def build_service(tmp_path, responses, *, stub=False, research=True, monkeypatch=None):
    if research:
        save_research(tmp_path)
    provider = FakeProvider(responses)
    service = ScriptStageService(
        tmp_path / "ideas", live_config(tmp_path, stub=stub),
        champion_service=FakeChampionService(CARD), provider=provider,
    )
    if monkeypatch is not None:
        install_fake_openrouter(monkeypatch, provider)
    return service, provider


def burmese_text(target=10000, marker="မူကြမ်း"):
    sentence = "ခင်ဗျား ဒီအကြောင်းကို နားထောင်ကြည့်ပါ။ ဒါပေမဲ့ နောက်ထပ်မေးစရာ တစ်ခုပေါ်လာတယ်။ "
    text = marker + " "
    while len(text) < target:
        text += sentence
    return text[:target].rstrip()


def critique_json():
    return json.dumps(CRITIQUE, ensure_ascii=False)


# ---------- parsing and length ----------

def test_critique_parser_accepts_fence_list_and_alternate_keys():
    fenced = "```json\n" + json.dumps({
        "summary": "အနှစ်ချုပ်",
        "hook": [{"problem": "အစနှေး", "quote": "မင်္ဂလာပါ", "suggestion": "မြင်ကွင်းနဲ့စပါ"}],
        "pacing": [{"issue": "ထပ်နေသည်", "evidence": "ထပ်သောစာကြောင်း", "fix": "ချုံ့ပါ"}],
        "length_issues": [{"problem": "အပိုင်း ၂ ရှည်သည်", "fix": "၂၇၅၀ လုံးထိ ချုံ့ပါ"}],
        "good": ["အဆုံးပိုင်းကောင်းသည်"],
        "fix_instructions": ["ချုံ့ပါ"],
    }, ensure_ascii=False) + "\n```"
    parsed = parse_critique(fenced)
    assert parsed["summary_my"] == "အနှစ်ချုပ်"
    assert parsed["weak_hook"][0]["evidence"] == "မင်္ဂလာပါ"
    assert parsed["weak_hook"][0]["fix"] == "မြင်ကွင်းနဲ့စပါ"
    assert parsed["repetition_drag"][0]["problem"] == "ထပ်နေသည်"
    assert parsed["length_problems"][0]["problem"] == "အပိုင်း ၂ ရှည်သည်"
    assert parsed["strengths"] == ["အဆုံးပိုင်းကောင်းသည်"]

    listed = parse_critique(json.dumps([
        {"type": "unsupported_facts", "issue": "pack မထောက်ပံ့", "quote": "၁၉၃၀", "fix": "ဖယ်ပါ"},
        {"category": "uncertainty_as_fact", "problem": "မသေချာမှုကို အမှန်ပြော", "fix": "မသေချာဟုပြော"},
    ], ensure_ascii=False))
    assert listed["unsupported_facts"][0]["fix"] == "ဖယ်ပါ"
    assert listed["uncertainty_as_fact"][0]["problem"] == "မသေချာမှုကို အမှန်ပြော"
    assert len(listed["issues"]) == 2

    with_prose = "ဒီမှာ စစ်ဆေးချက်ပါ။\n```json\n" + json.dumps({
        "weakHook": ["အစ နှေးသည်"], "lengthIssues": [{"problem": "ရှည်သည်", "fix": "ချုံ့ပါ"}],
    }, ensure_ascii=False) + "\n```"
    parsed_prose = parse_critique(with_prose)
    assert parsed_prose["weak_hook"][0]["problem"] == "အစ နှေးသည်"
    assert parsed_prose["length_problems"][0]["fix"] == "ချုံ့ပါ"


def test_critique_parser_accepts_spoken_style_and_named_reference_categories():
    parsed = parse_critique(json.dumps({
        "summary_my": "ပိုပြောစကားဆန်အောင် ပြင်ရမယ်။",
        "bookish_sentences": [{"problem": "စာအုပ်ဆန်", "evidence": "ဤအချက်ကို တင်ပြသည်။",
                               "fix": "ပြောစကားဆန်အောင် ပြင်ပါ။"}],
        "unexplained_technical_terms": [{"problem": "ဝေါဟာရ မရှင်းပြပါ", "evidence": "diving reflex",
                                         "fix": "နေ့စဉ်ဥပမာနဲ့ ရှင်းပါ။"}],
        "lack_of_humor": [{"problem": "ပေါ့ပါးမှုနည်း", "evidence": "အပိုင်း ၂", "fix": "ဟာသအနည်းငယ်ထည့်ပါ။"}],
        "missing_named_references": [{"problem": "Jane Doe မပါ", "evidence": "သုတေသီများ",
                                      "fix": "Jane Doe ကို ထည့်ပါ။"}],
    }, ensure_ascii=False))
    assert parsed["bookish_phrasing"][0]["fix"] == "ပြောစကားဆန်အောင် ပြင်ပါ။"
    assert parsed["unexplained_terms"][0]["evidence"] == "diving reflex"
    assert parsed["lack_of_lightness"][0]["problem"] == "ပေါ့ပါးမှုနည်း"
    assert parsed["missing_named_reference"][0]["fix"] == "Jane Doe ကို ထည့်ပါ။"


def test_length_band_check_uses_9500_to_12500_around_11000():
    assert TARGET_CHARS == 11000 and BAND_MIN == 9500 and BAND_MAX == 12500
    assert check_length_band("x" * 9499)["in_band"] is False
    assert check_length_band("x" * 9500)["in_band"] is True
    assert check_length_band("x" * 11000)["in_band"] is True
    assert check_length_band("x" * 12500)["in_band"] is True
    assert check_length_band("x" * 12501)["in_band"] is False
    assert length_band_warning(check_length_band("x" * 11000)) == ""
    assert "ပြင်ပ" in length_band_warning(check_length_band("x" * 10))


# ---------- live wiring and prompts ----------

def test_live_pipeline_makes_exactly_three_routed_calls_and_records_cost(tmp_path, monkeypatch):
    draft = burmese_text(10200, "DRAFT-FIRST")
    revision = burmese_text(10300, "REVISION-SECOND")
    service, provider = build_service(
        tmp_path,
        [
            {"text": draft, "cost_usd": 0.001, "reasoning_tokens": 0,
             "usage": {"prompt_tokens": 100, "completion_tokens": 50}},
            critique_json(),
            {"text": revision, "cost_usd": 0.004, "reasoning_tokens": 0,
             "usage": {"prompt_tokens": 100, "completion_tokens": 50}},
        ],
        monkeypatch=monkeypatch,
    )
    before = service.view()
    assert before["missing_research"] is False
    assert before["can_run"] is True
    assert before["estimate"]["model_calls"] == 3
    assert before["estimate"]["roles"] == {
        "draft": "google/gemini-3.8-flash",
        "critique": "deepseek/deepseek-v4.1-flash-1214",
        "revision": "google/gemini-3.8-flash",
    }
    assert abs(before["estimated_cost_usd"] - 0.0796) < 1e-9

    view = service.run()

    assert len(provider.calls) == 3
    assert [call["model"] for call in provider.calls] == [
        "gemini-3.8-flash",
        "deepseek/deepseek-v4.1-flash-1214",
        "gemini-3.8-flash",
    ]
    draft_call, critique_call, revision_call = provider.calls
    assert SCRIPT_PROMPT in draft_call["prompt"]
    assert "9,500" in draft_call["prompt"] and "12,500" in draft_call["prompt"]
    assert "11,000" in draft_call["prompt"]
    assert PACK["uncertainties"][0] in draft_call["prompt"]
    assert PACK["forbidden"][0] in draft_call["prompt"]
    assert "first 30 seconds" in draft_call["prompt"]
    assert "first minute" in draft_call["prompt"]
    assert "No moral lecture and no CTA" in draft_call["prompt"]
    assert draft_call["max_output_tokens"] == SCRIPT_MAX_OUTPUT_TOKENS == 24000
    assert draft_call["thinking_budget"] == 512
    assert critique_call["max_output_tokens"] == CRITIQUE_MAX_OUTPUT_TOKENS == 24000
    assert critique_call["reasoning_max_tokens"] == STRUCTURED_REASONING_MAX_TOKENS == 8000
    assert draft in critique_call["prompt"]
    assert "NOT a pass/fail gate" in critique_call["prompt"]
    assert SCRIPT_PROMPT in revision_call["prompt"]
    assert "TARGETED REVISION" in revision_call["prompt"]
    assert draft in revision_call["prompt"]
    assert "Fix every critiqued issue" in revision_call["prompt"]
    assert CRITIQUE["weak_hook"][0]["fix"] in revision_call["prompt"]
    assert revision_call["max_output_tokens"] == SCRIPT_MAX_OUTPUT_TOKENS == 24000
    assert revision_call["thinking_budget"] == 512

    run = view["current_run"]
    assert run["status"] == "complete"
    assert [call["role"] for call in run["model_calls"]] == ["draft", "critique", "revision"]
    assert [call["route"] for call in run["model_calls"]] == ["ai-studio", "openrouter", "ai-studio"]
    assert all(call["timeout_seconds"] == 240 for call in run["model_calls"])
    assert all("usage" in call and call["finish_reason"] == "STOP" for call in run["model_calls"])
    assert run["model_calls"][1]["model"] == "deepseek/deepseek-v4.1-flash-1214"
    assert view["progress"]["running"] is False
    assert view["progress"]["step"] == "done"
    assert view["progress"]["step_label_my"] == "ပြီးပါပြီ"
    assert view["versions"][0]["kind"] == "revision"
    assert view["versions"][1]["kind"] == "draft"
    assert [v["version_number"] for v in view["versions"]] == [2, 1]
    assert view["draft"]["text"].startswith("DRAFT-FIRST")
    assert view["revision"]["text"].startswith("REVISION-SECOND")
    assert view["draft"]["length_in_band"] is True
    assert view["revision"]["length_in_band"] is True
    assert view["revision"]["char_count"] == len(revision)
    assert view["critique"]["summary_my"] == CRITIQUE["summary_my"]
    assert view["critique"]["data"]["weak_hook"][0]["evidence"].startswith("ခင်ဗျား")

    assert abs(run["actual_cost_usd"] - 0.006) < 1e-9
    assert abs(view["actual_cost_usd"] - 0.006) < 1e-9
    records = [json.loads(line) for line in
               (tmp_path / "costs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(records) == 3
    assert [record["role"] for record in records] == ["draft", "critique", "revision"]
    assert all(record["job_id"] == run["id"] for record in records)
    assert abs(sum(record["cost_usd"] for record in records) - 0.006) < 1e-9


def test_prompts_require_named_refs_spoken_style_light_humour_and_plain_term_examples(tmp_path, monkeypatch):
    evidence = {
        **PACK["evidence"][0],
        "named_people": "Jane Doe",
        "year": "1930",
        "institution_or_place": "Example University",
        "what_they_found": "seal heart rate dropped",
    }
    pack = {**PACK, "evidence": [evidence]}
    save_research(tmp_path, [{**RESEARCH_VERSION, "pack": pack}])
    draft = burmese_text(10200, "DRAFT-NAMED")
    revision = burmese_text(10300, "REV-NAMED")
    extended_critique = {
        **CRITIQUE,
        "bookish_phrasing": [{
            "problem": "ပိုစာအုပ်ဆန်နေတယ်။",
            "evidence": "ဤအချက်ကို ရှင်းလင်းစွာ တင်ပြသည်။",
            "fix": "ပြောစကားဆန်အောင် ပြင်ပါ။",
        }],
        "unexplained_terms": [{
            "problem": "diving reflex ကို မရှင်းပြပါ။",
            "evidence": "diving reflex",
            "fix": "ရေထဲငုပ်တဲ့အခါ ဖြစ်တတ်တဲ့ နေ့စဉ်ဥပမာနဲ့ ရှင်းပါ။",
        }],
        "lack_of_lightness": [{
            "problem": "အပိုင်းတစ်ခုလုံး လေးလံနေတယ်။",
            "evidence": "စာကြောင်းရှည်များ",
            "fix": "ဟာသအနည်းငယ်နဲ့ ပေါ့ပါးအောင် လုပ်ပါ။",
        }],
        "missing_named_reference": [{
            "problem": "Jane Doe မပါပါ။",
            "evidence": "သုတေသီတွေ တွေ့ရှိခဲ့တယ်။",
            "fix": "Jane Doe ရဲ့ တွေ့ရှိချက်ကို ထည့်ပါ။",
        }],
    }
    service, provider = build_service(
        tmp_path,
        [draft, json.dumps(extended_critique, ensure_ascii=False), revision],
        research=False,
        monkeypatch=monkeypatch,
    )
    view = service.run()
    assert len(provider.calls) == 3
    draft_prompt, critique_prompt, revision_prompt = [call["prompt"] for call in provider.calls]

    for prompt in (draft_prompt, critique_prompt, revision_prompt):
        assert "Jane Doe" in prompt
        assert "Example University" in prompt
        assert "what_they_found" in prompt
        assert "not in source" in prompt
        assert "TBH Labs" in prompt
        assert "light humour" in prompt
        assert "occasional slang" in prompt

    assert "bookish" in draft_prompt and "everyday example" in draft_prompt
    assert "Never invent" in draft_prompt
    assert "named_people" in draft_prompt and "institution_or_place" in draft_prompt
    assert '"pack_named_references"' in draft_prompt

    for area in ("bookish_phrasing", "unexplained_terms", "lack_of_lightness", "missing_named_reference"):
        assert area in critique_prompt
    assert "ONLY when pack_named_references lists a named reference" in critique_prompt
    assert "If pack_named_references is empty" in critique_prompt
    assert "do not demand any named reference" in critique_prompt
    assert "plain everyday example" in critique_prompt
    assert "bookish" in critique_prompt
    assert "lecture-like" in critique_prompt

    for fix in ("ပြောစကားဆန်အောင် ပြင်ပါ။", "ရေထဲငုပ်တဲ့အခါ ဖြစ်တတ်တဲ့ နေ့စဉ်ဥပမာနဲ့ ရှင်းပါ။",
                "ဟာသအနည်းငယ်နဲ့ ပေါ့ပါးအောင် လုပ်ပါ။", "Jane Doe ရဲ့ တွေ့ရှိချက်ကို ထည့်ပါ။"):
        assert fix in revision_prompt
    assert "everyday example" in revision_prompt
    assert "not forced into every paragraph" in revision_prompt
    assert "pack_named_references" in revision_prompt

    critique_data = view["critique"]["data"]
    assert critique_data["bookish_phrasing"][0]["fix"] == "ပြောစကားဆန်အောင် ပြင်ပါ။"
    assert critique_data["unexplained_terms"][0]["evidence"] == "diving reflex"
    assert critique_data["lack_of_lightness"][0]["problem"] == "အပိုင်းတစ်ခုလုံး လေးလံနေတယ်။"
    assert critique_data["missing_named_reference"][0]["fix"] == "Jane Doe ရဲ့ တွေ့ရှိချက်ကို ထည့်ပါ။"


def test_critique_prompt_has_no_named_reference_demand_when_pack_provides_none(tmp_path, monkeypatch):
    service, provider = build_service(
        tmp_path,
        [burmese_text(10000, "DRAFT"), critique_json(), burmese_text(10100, "REV")],
        monkeypatch=monkeypatch,
    )
    service.run()
    critique_prompt = provider.calls[1]["prompt"]
    assert '"pack_named_references": []' in critique_prompt
    assert "do not demand any named reference" in critique_prompt
    assert "not in source" in critique_prompt


def test_out_of_band_draft_is_kept_flagged_and_fixed_by_revision_without_regeneration(tmp_path, monkeypatch):
    draft = burmese_text(8000, "SHORT-DRAFT")
    revision = burmese_text(10300, "LENGTH-FIXED")
    service, provider = build_service(
        tmp_path,
        [draft, critique_json(), revision],
        monkeypatch=monkeypatch,
    )
    view = service.run()

    assert len(provider.calls) == 3
    assert [call["role"] for call in view["current_run"]["model_calls"]] == ["draft", "critique", "revision"]
    assert view["draft"]["text"].startswith("SHORT-DRAFT")
    assert view["draft"]["text"] == draft
    assert view["draft"]["char_count"] == len(draft) == 8000
    assert view["draft"]["length_in_band"] is False
    assert view["draft"]["length_band"]["in_band"] is False
    assert view["draft"]["warnings"]
    assert view["revision"]["length_in_band"] is True
    assert len(view["versions"]) == 2

    length_issues = view["critique"]["data"]["length_problems"]
    assert length_issues
    assert any("8,000" in issue["problem"] for issue in length_issues)
    assert any("9,500" in issue["fix"] and "12,500" in issue["fix"] for issue in length_issues)
    assert view["critique"]["data"]["length_in_band"] is False
    assert view["critique"]["data"]["draft_char_count"] == 8000
    assert "8,000" in provider.calls[1]["prompt"]
    assert "9,500" in provider.calls[1]["prompt"] and "12,500" in provider.calls[1]["prompt"]
    assert "MUST add a length_problems" in provider.calls[1]["prompt"]
    assert "8,000" in provider.calls[2]["prompt"]
    assert "9,500" in provider.calls[2]["prompt"] and "12,500" in provider.calls[2]["prompt"]
    assert any("8,000" in issue["problem"] for issue in
               json.loads(provider.calls[2]["prompt"].split("INPUT (JSON):\n", 1)[1])["critique"]["length_problems"])


def test_live_second_round_once_on_latest_version_then_enforced_max(tmp_path, monkeypatch):
    draft = burmese_text(10000, "DRAFT")
    first_revision = burmese_text(10100, "REV1")
    second_revision = burmese_text(10200, "REV2")
    service, provider = build_service(
        tmp_path,
        [draft, critique_json(), first_revision, critique_json(), second_revision],
        monkeypatch=monkeypatch,
    )
    view = service.run()
    first_revision_id = view["revision"]["id"]
    assert view["can_next_round"] is True
    assert view["rounds_completed"] == 1
    assert view["next_round_estimate"]["model_calls"] == 2
    assert view["next_round_estimate"]["roles"] == {
        "critique": "deepseek/deepseek-v4.1-flash-1214",
        "revision": "google/gemini-3.8-flash",
    }
    assert abs(view["next_round_estimate"]["estimated_cost_usd"] - 0.0476) < 1e-9

    view = service.next_round()

    assert len(provider.calls) == 5
    assert [call["model"] for call in provider.calls[3:]] == [
        "deepseek/deepseek-v4.1-flash-1214",
        "gemini-3.8-flash",
    ]
    assert first_revision in provider.calls[3]["prompt"]
    assert first_revision in provider.calls[4]["prompt"]
    run = view["current_run"]
    assert run["round"] == 2
    assert run["base_version_id"] == first_revision_id
    assert [call["role"] for call in run["model_calls"]] == ["critique", "revision"]
    assert view["critique"]["target_version_id"] == first_revision_id
    assert [v["version_number"] for v in view["versions"]] == [3, 2, 1]
    assert [v["kind"] for v in view["versions"]] == ["revision", "revision", "draft"]
    assert view["revision"]["text"].startswith("REV2")
    assert view["rounds_completed"] == 2
    assert view["can_next_round"] is False
    assert view["can_run"] is False
    with pytest.raises(ScriptStageError, match="၂ ကြိမ်"):
        service.begin_next_round()
    calls_before = len(provider.calls)
    with pytest.raises(ScriptStageError):
        service.begin()
    assert len(provider.calls) == calls_before


# ---------- failure, diagnostics, resume ----------

def test_unparsable_critique_keeps_raw_text_and_still_proceeds_to_revision(tmp_path, monkeypatch):
    draft = burmese_text(10000, "DRAFT-KEEP")
    raw_critique = "အစပိုင်းက နှေးနေတယ်။ ဒုတိယအပိုင်းမှာ ထပ်နေတယ်။ JSON မဟုတ်ဘဲ ဒီစာသားအတိုင်း ပြင်ပါ။"
    revision = burmese_text(10100, "REV-AFTER-RAW-CRITIQUE")
    service, provider = build_service(
        tmp_path,
        [draft, raw_critique, revision],
        monkeypatch=monkeypatch,
    )
    view = service.run()
    run = view["current_run"]

    assert len(provider.calls) == 3
    assert [call["role"] for call in run["model_calls"]] == ["draft", "critique", "revision"]
    assert run["status"] == "complete"
    assert run["failed_step"] is None
    assert run["failed_calls"] == []
    assert len(view["versions"]) == 2
    assert len(view["critiques"]) == 1
    assert view["draft"]["text"].startswith("DRAFT-KEEP")
    assert view["revision"]["text"].startswith("REV-AFTER-RAW-CRITIQUE")
    critique = view["critique"]
    assert critique["parse_failed"] is True
    assert critique["raw_text"] == raw_critique
    assert critique["data"]["parse_failed"] is True
    assert critique["data"]["raw_text"] == raw_critique
    for area in ("bookish_phrasing", "unexplained_terms", "lack_of_lightness", "missing_named_reference"):
        assert critique["data"][area] == []
    assert "JSON" in critique["summary_my"]
    assert run["warnings"]
    assert raw_critique in provider.calls[2]["prompt"]
    assert "not valid JSON" in provider.calls[2]["prompt"]


def test_parse_failed_critique_then_revision_failure_resumes_without_re_spending_steps(tmp_path, monkeypatch):
    draft = burmese_text(10000, "DRAFT-RAW-KEEP")
    raw_critique = "ဒီ critique က JSON မဟုတ်ပါ။ အစပိုင်း ပိုမြန်အောင် ပြင်ပါ။"
    revision = burmese_text(10100, "REV-RAW-RESUMED")
    service, provider = build_service(
        tmp_path,
        [draft, raw_critique, "# markdown heading is not allowed"],
        monkeypatch=monkeypatch,
    )
    failed = service.run()
    run = failed["current_run"]
    assert len(provider.calls) == 3
    assert run["status"] == "partial"
    assert run["failed_step"] == "revision"
    assert len(failed["versions"]) == 1
    assert len(failed["critiques"]) == 1
    assert failed["critique"]["parse_failed"] is True
    assert failed["critique"]["raw_text"] == raw_critique
    assert failed["can_resume"] is True and failed["resume_step"] == "revision"
    first_run_id = run["id"]
    draft_id = failed["draft"]["id"]
    critique_id = failed["critique"]["id"]

    provider.responses.append(revision)
    resumed = service.resume()

    assert len(provider.calls) == 4
    assert provider.calls[-1]["model"] == "gemini-3.8-flash"
    new_run = resumed["current_run"]
    assert new_run["id"] != first_run_id
    assert new_run["resume_from"] == "revision"
    assert [call["role"] for call in new_run["model_calls"]] == ["revision"]
    assert resumed["draft"]["id"] == draft_id
    assert resumed["critique"]["id"] == critique_id
    assert resumed["critique"]["raw_text"] == raw_critique
    assert len(resumed["versions"]) == 2
    assert len(resumed["critiques"]) == 1
    assert resumed["revision"]["text"].startswith("REV-RAW-RESUMED")


def test_revision_failure_keeps_draft_and_critique_and_resume_runs_only_revision(tmp_path, monkeypatch):
    draft = burmese_text(10000, "DRAFT")
    revision = burmese_text(10100, "REVISION-RESUMED")
    service, provider = build_service(
        tmp_path,
        [draft, critique_json(), "# markdown heading is not allowed"],
        monkeypatch=monkeypatch,
    )
    failed = service.run()
    run = failed["current_run"]
    assert len(provider.calls) == 3
    assert len(failed["versions"]) == 1
    assert len(failed["critiques"]) == 1
    assert run["status"] == "partial"
    assert run["failed_step"] == "revision"
    assert failed["can_resume"] is True and failed["resume_step"] == "revision"
    assert "ပြင်" in failed["progress"]["error_my"]

    provider.responses.append(revision)
    resumed = service.resume()

    assert len(provider.calls) == 4
    assert provider.calls[-1]["model"] == "gemini-3.8-flash"
    new_run = resumed["current_run"]
    assert new_run["resume_from"] == "revision"
    assert [call["role"] for call in new_run["model_calls"]] == ["revision"]
    assert len(resumed["versions"]) == 2
    assert len(resumed["critiques"]) == 1
    assert resumed["revision"]["text"].startswith("REVISION-RESUMED")


def test_empty_critique_records_diagnostics_and_resume_uses_saved_draft(tmp_path, monkeypatch):
    draft = burmese_text(10000, "DRAFT-DIAG")
    revision = burmese_text(10100, "REV-DIAG")
    empty_payload = {
        "text": "", "input_tokens": 12000, "output_tokens": 24000,
        "reasoning_tokens": 8000, "finish_reason": "length", "native_finish_reason": "length",
        "cost_usd": 0.0,
        "usage": {"prompt_tokens": 12000, "completion_tokens": 24000,
                  "total_tokens": 36000, "reasoning_tokens": 8000},
    }
    service, provider = build_service(
        tmp_path,
        [draft, empty_payload, dict(empty_payload)],
        monkeypatch=monkeypatch,
    )
    failed = service.run()
    run = failed["current_run"]
    # Draft once, then the zero-cost empty critique retries exactly once.
    assert len(provider.calls) == 3
    assert [call["model"] for call in provider.calls] == [
        "gemini-3.8-flash",
        "deepseek/deepseek-v4.1-flash-1214",
        "deepseek/deepseek-v4.1-flash-1214",
    ]
    assert "critique" in failed["progress"]["error_my"] or "စစ်ဆေး" in failed["progress"]["error_my"]
    assert "finish_reason=length" in failed["progress"]["error_detail"]
    assert "reasoning_tokens=8000" in failed["progress"]["error_detail"]
    assert failed["progress"]["error_reason_my"]
    assert failed["can_resume"] is True
    assert run["failed_step"] == "critique"
    failed_call = run["failed_calls"][0]
    assert failed_call["model"] == "deepseek/deepseek-v4.1-flash-1214"
    assert failed_call["route"] == "openrouter"
    assert failed_call["finish_reason"] == "length"
    assert failed_call["reasoning_tokens"] == 8000
    assert failed_call["usage"]["reasoning_tokens"] == 8000
    assert failed_call["timeout_seconds"] == 240

    provider.responses.extend([critique_json(), revision])
    resumed = service.resume()
    assert len(provider.calls) == 5
    assert [call["model"] for call in provider.calls[3:]] == [
        "deepseek/deepseek-v4.1-flash-1214",
        "gemini-3.8-flash",
    ]
    assert resumed["current_run"]["status"] == "complete"
    assert len(resumed["versions"]) == 2


def test_billed_empty_critique_is_not_retried_and_cost_is_recorded(tmp_path, monkeypatch):
    draft = burmese_text(10000, "DRAFT-BILLED")
    empty_payload = {
        "text": "", "input_tokens": 12000, "output_tokens": 24000,
        "reasoning_tokens": 8000, "finish_reason": "length",
        "cost_usd": 0.0123,
        "usage": {"prompt_tokens": 12000, "completion_tokens": 24000,
                  "reasoning_tokens": 8000},
    }
    service, provider = build_service(tmp_path, [draft, empty_payload], monkeypatch=monkeypatch)
    failed = service.run()
    assert len(provider.calls) == 2
    assert failed["current_run"]["failed_step"] == "critique"
    assert len(failed["current_run"]["failed_calls"]) == 1
    assert failed["current_run"]["failed_calls"][0]["attempts"] == 1
    assert abs(failed["current_run"]["actual_cost_usd"] - 0.0133) < 1e-9
    assert failed["can_resume"] is True and failed["resume_step"] == "critique"
    records = [json.loads(line) for line in
               (tmp_path / "costs.jsonl").read_text(encoding="utf-8").splitlines()]
    critique_records = [record for record in records if record["role"] == "critique"]
    assert len(critique_records) == 1
    assert critique_records[0]["error_type"] == "EmptyResponse"
    assert abs(critique_records[0]["cost_usd"] - 0.0123) < 1e-9


def test_draft_failure_is_plain_burmese_and_manual_resume_starts_from_draft(tmp_path, monkeypatch):
    draft = burmese_text(10000, "DRAFT-OK")
    revision = burmese_text(10100, "REV-OK")
    service, provider = build_service(
        tmp_path,
        [RuntimeError("400 INVALID_ARGUMENT: invalid argument bad request")],
        monkeypatch=monkeypatch,
    )
    failed = service.run()
    run = failed["current_run"]
    assert len(provider.calls) == 1
    assert run["status"] == "failed"
    assert run["failed_step"] == "draft"
    assert "မူကြမ်း" in failed["progress"]["error_my"]
    assert failed["progress"]["error_reason_my"]
    assert failed["progress"]["error_detail"]
    assert failed["can_resume"] is True and failed["resume_step"] == "draft"
    assert len(failed["versions"]) == 0
    assert len(failed["current_run"]["failed_calls"]) == 1

    provider.responses.extend([draft, critique_json(), revision])
    resumed = service.resume()
    assert len(provider.calls) == 4
    new_run = resumed["current_run"]
    assert new_run["resume_from"] == "draft"
    assert [call["role"] for call in new_run["model_calls"]] == ["draft", "critique", "revision"]
    assert resumed["progress"]["running"] is False
    assert resumed["progress"]["state"] == "complete"
    assert resumed["progress"]["error_my"] == ""
    assert resumed["error_my"] == ""
    assert len(resumed["versions"]) == 2


def test_resume_rejects_incomplete_run_that_has_nothing_to_resume(tmp_path, monkeypatch):
    service, _ = build_service(tmp_path, [], monkeypatch=monkeypatch)
    with pytest.raises(ScriptStageError):
        service.begin_resume()
    assert service.view()["can_resume"] is False


# ---------- stub, rounds, append-only, stale, missing research ----------

def test_stub_mode_runs_rounds_keeps_append_only_versions_and_never_overwrites(tmp_path):
    service, provider = build_service(tmp_path, [], stub=True)
    view = service.run()
    assert provider.calls == []
    assert view["current_run"]["status"] == "complete"
    assert view["progress"]["running"] is False
    assert view["progress"]["step"] == "done"
    assert len(view["versions"]) == 2
    assert [v["kind"] for v in view["versions"]] == ["revision", "draft"]
    assert [v["version_number"] for v in view["versions"]] == [2, 1]
    for version in view["versions"]:
        band = check_length_band(version["text"])
        assert band["in_band"] is True
        assert version["char_count"] == len(version["text"])
        assert version["length_in_band"] is True
    assert view["draft"]["text"] != view["revision"]["text"]
    assert view["can_next_round"] is True

    document_before = json.loads((tmp_path / "ideas" / "scripts" / "idea-b1-c1.json").read_text(encoding="utf-8"))
    first_versions = json.loads(json.dumps(document_before["versions"]))
    second = service.next_round()
    assert second["current_run"]["status"] == "complete"
    assert len(second["versions"]) == 3
    assert [v["version_number"] for v in second["versions"]] == [3, 2, 1]
    assert [v["kind"] for v in second["versions"]] == ["revision", "revision", "draft"]
    assert len(second["critiques"]) == 2
    assert second["can_next_round"] is False
    with pytest.raises(ScriptStageError):
        service.begin_next_round()

    document_after = json.loads((tmp_path / "ideas" / "scripts" / "idea-b1-c1.json").read_text(encoding="utf-8"))
    assert document_after["versions"][:2] == first_versions
    assert len(document_after["versions"]) == 3
    assert len(document_after["critiques"]) == 2


def test_missing_research_shows_plain_burmese_and_no_run(tmp_path, monkeypatch):
    service, provider = build_service(tmp_path, [], research=False, monkeypatch=monkeypatch)
    view = service.view()
    assert view["chosen"]["candidate_id"] == "b1-c1"
    assert view["missing_research"] is True
    assert view["can_run"] is False
    assert view["can_resume"] is False
    assert view["can_next_round"] is False
    assert view["can_send"] is False
    assert view["message_my"] == MISSING_RESEARCH_MY
    assert "research" in view["message_my"].lower()
    assert view["progress"]["running"] is False
    assert view["progress"]["message_my"] == MISSING_RESEARCH_MY
    with pytest.raises(ScriptStageError, match="research"):
        service.begin()
    assert provider.calls == []


def test_incomplete_research_version_is_not_used(tmp_path):
    bad = {"id": "research-v1", "status": "failed", "pack": PACK, "outline": OUTLINE}
    save_research(tmp_path, [bad])
    service = ScriptStageService(
        tmp_path / "ideas", live_config(tmp_path, stub=True),
        champion_service=FakeChampionService(CARD), provider=FakeProvider([]),
    )
    view = service.view()
    assert view["missing_research"] is True
    assert view["can_run"] is False
    assert view["message_my"] == MISSING_RESEARCH_MY


def test_latest_complete_research_version_is_selected_and_reported(tmp_path, monkeypatch):
    old = {**RESEARCH_VERSION, "id": "research-v1", "pack": {**PACK, "forbidden": ["OLD-FORBIDDEN"]}}
    new = {**RESEARCH_VERSION, "id": "research-v2", "pack": {**PACK, "forbidden": ["NEW-FORBIDDEN"]}}
    failed = {"id": "research-v3", "status": "failed", "pack": PACK, "outline": OUTLINE}
    save_research(tmp_path, [old, new, failed])
    draft = burmese_text(10000, "DRAFT")
    revision = burmese_text(10100, "REV")
    provider = FakeProvider([draft, critique_json(), revision])
    install_fake_openrouter(monkeypatch, provider)
    service = ScriptStageService(
        tmp_path / "ideas", live_config(tmp_path), champion_service=FakeChampionService(CARD),
        provider=provider,
    )
    view = service.run()
    assert view["research_version_used"] == "research-v2"
    assert view["current_run"]["research_version_id"] == "research-v2"
    assert "NEW-FORBIDDEN" in provider.calls[0]["prompt"]
    assert "OLD-FORBIDDEN" not in provider.calls[0]["prompt"]


def test_stale_running_state_recovers_and_allows_resume(tmp_path, monkeypatch):
    service, provider = build_service(tmp_path, [], monkeypatch=monkeypatch)
    draft = burmese_text(10000, "DRAFT-STALE")
    version = {
        "id": "v1-draft-stale", "text": draft, "kind": "draft",
        "label_my": "မူကြမ်း v1", "version_number": 1,
        "created_at": "2026-12-19T00:00:00+00:00", "char_count": len(draft),
        "length_in_band": True, "length_band": check_length_band(draft),
        "round": 1, "run_id": "script:idea-b1-c1:old", "research_version_id": "research-v1",
    }
    document = {
        "idea_id": "idea-b1-c1",
        "champion": CARD,
        "research_version_id": "research-v1",
        "versions": [version],
        "critiques": [],
        "runs": [{
            "id": "script:idea-b1-c1:old", "run_id": "script:idea-b1-c1:old",
            "seq": 1, "round": 1, "status": "running", "failed_step": None,
            "created_at": "2026-12-19T00:00:00+00:00", "finished_at": None,
            "research_version_id": "research-v1", "draft_version_id": version["id"],
            "critique_id": None, "revision_version_id": None,
            "failures": [], "failed_calls": [], "model_calls": [],
            "prior_cost_usd": 0.0, "actual_cost_usd": 0.0, "total_cost_usd": 0.0,
            "error_my": "", "error_reason_my": "", "error_detail": "",
        }],
        "current_run_id": "script:idea-b1-c1:old",
        "progress": {
            "state": "running", "running": True, "run_id": "script:idea-b1-c1:old",
            "round": 1, "step": "critique", "step_label_my": "စစ်ဆေး",
            "message_my": "စစ်ဆေးနေသည်…", "error_my": "", "error_reason_my": "",
            "error_detail": "", "updated_at": "2020-01-01T00:00:00+00:00",
        },
    }
    service.store.save(document)

    stale = service.view()
    recovered_run = stale["current_run"]
    assert stale["progress"]["running"] is False
    assert stale["progress"]["state"] == "stale"
    assert recovered_run["status"] == "partial"
    assert recovered_run["failed_step"] == "critique"
    assert stale["can_resume"] is True and stale["resume_step"] == "critique"
    assert "ပြတ်တောက်" in stale["progress"]["message_my"]

    provider.responses.extend([critique_json(), burmese_text(10100, "REV-RESUMED")])
    resumed = service.resume()
    assert resumed["progress"]["state"] == "complete"
    assert resumed["progress"]["error_my"] == ""
    assert resumed["error_my"] == ""
    assert len(provider.calls) == 2
    assert len(resumed["versions"]) == 2


def test_ui_and_routes_contract():
    root = Path(__file__).resolve().parents[1]
    main_source = (root / "app" / "main.py").read_text(encoding="utf-8")
    html = (root / "app" / "static" / "script.html").read_text(encoding="utf-8")
    js = (root / "app" / "static" / "script.js").read_text(encoding="utf-8")
    research_html = (root / "app" / "static" / "research.html").read_text(encoding="utf-8")
    champions_html = (root / "app" / "static" / "champions.html").read_text(encoding="utf-8")

    assert '@app.get("/script"' in main_source
    assert '@app.get("/api/script")' in main_source
    assert '@app.get("/api/script/versions/{version_id}")' in main_source
    assert '@app.post("/api/script/run"' in main_source
    assert '@app.post("/api/script/resume"' in main_source
    assert '@app.post("/api/script/next-round"' in main_source
    assert '@app.post("/api/script/send-to-job"' in main_source
    assert 'href="/script"' in research_html
    assert 'href="/script"' in champions_html

    for text in ("Script ရေးမယ်", "နောက်တစ်ကြိမ် စစ်ဆေးပြင်ဆင်မယ်", "မူကြမ်း", "စစ်ဆေး", "ပြင်ဆင်", "Copy"):
        assert text in html or text in js
    assert "progress.running" in js and "schedulePoll" in js
    assert "if (data.progress && data.progress.running) schedulePoll();" in js
    assert "estimated_cost_usd" in js and "actual_cost_usd" in js
    assert "next_round_estimate" in js and "နောက်တစ်ကြိမ် စစ်ဆေးပြင်ဆင်မှု ခန့်မှန်း" in js
    assert "char_count" in js and "clipboard" in js
    assert "data-send-version" in js and "version_id: sendVersionButton.dataset.sendVersion" in js
    assert "parse_failed" in js and "raw_text" in js
    for field in ("bookish_phrasing", "unexplained_terms", "lack_of_lightness", "missing_named_reference"):
        assert field in js
    assert "/api/script/run" in js and "/api/script/resume" in js
    assert "/api/script/next-round" in js and "/api/script/send-to-job" in js
    assert "missing_research" in js and "runButton.hidden = missing" in js


def test_script_page_and_api_routes_accept_run_and_reject_missing_research(tmp_path, monkeypatch):
    service, _ = build_service(tmp_path / "live", [], stub=True, monkeypatch=monkeypatch)
    missing, _ = build_service(tmp_path / "missing", [], stub=True, research=False, monkeypatch=monkeypatch)
    from app import main
    client = TestClient(main.app)
    monkeypatch.setattr(main, "script_service", service)
    submitted = []

    class FakeWorkers:
        def submit(self, fn, *args):
            submitted.append((fn, args))

    monkeypatch.setattr(main, "WORKERS", FakeWorkers())

    page = client.get("/script")
    assert page.status_code == 200
    assert "Script ရေးမယ်" in page.text
    view = client.get("/api/script").json()
    assert view["chosen"]["candidate_id"] == "b1-c1"
    assert view["missing_research"] is False
    assert view["estimate"]["model_calls"] == 3
    accepted = client.post("/api/script/run")
    assert accepted.status_code == 202
    payload = accepted.json()
    assert payload["accepted"] is True
    assert submitted and submitted[0][1][0] == "idea-b1-c1"
    assert submitted[0][1][1] == payload["run_id"]

    monkeypatch.setattr(main, "script_service", missing)
    rejected = client.post("/api/script/run")
    assert rejected.status_code == 422
    assert MISSING_RESEARCH_MY in rejected.json()["detail"]
    assert client.post("/api/script/send-to-job").status_code == 404


def test_send_final_revised_script_uses_own_script_job_input_shape(tmp_path, monkeypatch):
    service, _ = build_service(tmp_path, [], stub=True)
    view = service.run()
    final_text = view["revision"]["text"]
    job_store = JobStore(tmp_path / "jobs")
    submitted = []

    class FakeWorkers:
        def submit(self, fn, *args):
            submitted.append((fn, args))

    from app import main
    client = TestClient(main.app)
    monkeypatch.setattr(main, "store", job_store)
    monkeypatch.setattr(main, "script_service", service)
    monkeypatch.setattr(main, "WORKERS", FakeWorkers())

    response = client.post("/api/script/send-to-job")
    assert response.status_code == 202
    payload = response.json()
    job = job_store.load(payload["job_id"])
    assert job["input"] == {
        "script": final_text,
        "genres": [],
        "duration_minutes": None,
        "topic": CARD["title_my"],
    }
    assert payload["script"] == final_text
    assert payload["research_version_id"] == RESEARCH_VERSION["id"]
    assert submitted and submitted[0][1] == (payload["job_id"],)
    document = json.loads((tmp_path / "ideas" / "scripts" / "idea-b1-c1.json").read_text(encoding="utf-8"))
    assert document["sent_job_id"] == payload["job_id"]
    assert document["sent_version_id"] == view["revision"]["id"]
    assert document["sent_research_version_id"] == RESEARCH_VERSION["id"]
    assert service.final_script()["text"] == final_text


def test_any_saved_version_is_sendable_and_research_version_is_recorded(tmp_path, monkeypatch):
    service, _ = build_service(tmp_path, [], stub=True)
    first = service.run()
    second = service.next_round()
    versions = second["versions"]
    assert len(versions) == 3
    assert [version["kind"] for version in versions] == ["revision", "revision", "draft"]

    job_store = JobStore(tmp_path / "jobs")
    submitted = []

    class FakeWorkers:
        def submit(self, fn, *args):
            submitted.append((fn, args))

    from app import main
    client = TestClient(main.app)
    monkeypatch.setattr(main, "store", job_store)
    monkeypatch.setattr(main, "script_service", service)
    monkeypatch.setattr(main, "WORKERS", FakeWorkers())

    for version in versions:
        response = client.post("/api/script/send-to-job", json={"version_id": version["id"]})
        assert response.status_code == 202
        payload = response.json()
        assert payload["version_id"] == version["id"]
        assert payload["kind"] == version["kind"]
        assert payload["research_version_id"] == RESEARCH_VERSION["id"]
        assert payload["script"] == version["text"]
        job = job_store.load(payload["job_id"])
        assert job["input"] == {
            "script": version["text"],
            "genres": [],
            "duration_minutes": None,
            "topic": CARD["title_my"],
        }
        document = json.loads(
            (tmp_path / "ideas" / "scripts" / "idea-b1-c1.json").read_text(encoding="utf-8")
        )
        assert document["sent_job_id"] == payload["job_id"]
        assert document["sent_version_id"] == version["id"]
        assert document["sent_run_id"] == version["run_id"]
        assert document["sent_research_version_id"] == RESEARCH_VERSION["id"]
        view = service.view()
        assert view["sent_version_id"] == version["id"]
        assert view["sent_research_version_id"] == RESEARCH_VERSION["id"]

    assert len(submitted) == 3
    bad = client.post("/api/script/send-to-job", json={"version_id": "missing-version"})
    assert bad.status_code == 404
    wrong_type = client.post("/api/script/send-to-job", json={"version_id": 123})
    assert wrong_type.status_code == 422
