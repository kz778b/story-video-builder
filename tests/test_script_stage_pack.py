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
    MAX_REVISIONS,
    MISSING_RESEARCH_MY,
    SCRIPT_MAX_OUTPUT_TOKENS,
    STEPS,
    STRUCTURED_REASONING_MAX_TOKENS,
    TARGET_CHARS,
    TARGET_SCORE,
    TASTE_PROFILE,
    VOICE_RULES,
    ScriptStageError,
    ScriptStageService,
    apply_length_judgement,
    check_length_band,
    fallback_judgement,
    length_band_warning,
    parse_judgement,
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
    "big_question": "ဘာကြောင့် နှလုံးနှေးတာလဲ?",
    "sections": [
        {"question": "ပထမ", "evidence": "Diving reflex", "anchors": [], "concrete_scene": "ရေအောက်မြင်ကွင်း",
         "turn": "နောက်တစ်ခု", "target_chars": 2750},
        {"question": "ဒုတိယ", "evidence": "Study", "anchors": [], "concrete_scene": "စမ်းသပ်ခန်း",
         "turn": "နောက်တစ်ခု", "target_chars": 2750},
        {"question": "တတိယ", "evidence": "Limits", "anchors": [], "concrete_scene": "အန္တရာယ်",
         "turn": "နောက်တစ်ခု", "target_chars": 2750},
        {"question": "စတုတ္ထ", "evidence": "Life", "anchors": [], "concrete_scene": "နေ့စဉ်ဘဝ",
         "turn": "အဆုံး", "target_chars": 2750},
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

PASSING_JUDGE = {
    "score": 8,
    "defects": [],
    "strengths": ["Hook နှင့် cause-effect ကွင်းဆက် ကောင်းသည်။"],
    "summary_my": "ထုတ်ဝေနိုင်ပါပြီ။",
}

FAILING_JUDGE = {
    "score": 6,
    "defects": [{
        "quote": "ခင်ဗျား ဒီအကြောင်းကို နားထောင်ကြည့်ပါ။",
        "rule": "bookish_phrasing / weak_hook",
        "fix": "ရေအောက်မြင်ကွင်းနဲ့ ချက်ချင်းစပြီး ပြောစကားဆန်အောင် ပြင်ပါ။",
    }],
    "strengths": ["အဆုံးသတ် takeaway ရှင်းလင်းသည်။"],
    "summary_my": "အစပိုင်း နည်းနည်းနှေးပြီး စာအုပ်ဆန်နေသည်။",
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


def judge_json(data=None, **overrides):
    payload = dict(data or PASSING_JUDGE)
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


# ---------- parsing and length ----------

def test_judge_parser_accepts_fence_list_wrappers_alternate_keys_and_legacy_categories():
    fenced = "```json\n" + json.dumps({
        "score": "8/10",
        "defects": [{"quote": "မင်္ဂလာပါ", "rule": "weak hook", "fix": "မြင်ကွင်းနဲ့စပါ"}],
        "strengths": ["အဆုံးပိုင်းကောင်းသည်"],
        "summary": "အနှစ်ချုပ်",
    }, ensure_ascii=False) + "\n```"
    parsed = parse_judgement(fenced)
    assert parsed["score"] == 8.0
    assert parsed["defects"][0] == {
        "quote": "မင်္ဂလာပါ", "rule": "weak hook", "fix": "မြင်ကွင်းနဲ့စပါ",
    }
    assert parsed["strengths"] == ["အဆုံးပိုင်းကောင်းသည်"]
    assert parsed["summary_my"] == "အနှစ်ချုပ်"

    listed = parse_judgement(json.dumps([
        {"quote": "၁၉၃၀", "category": "unsupported_facts", "fix": "ဖယ်ပါ"},
        {"evidence": "ဤအချက်ကို တင်ပြသည်။", "rule": "bookish_phrasing", "suggestion": "ပြောစကားဆန်အောင်"},
    ], ensure_ascii=False))
    assert listed["score"] is None
    assert listed["defects"][0]["rule"] == "unsupported_facts"
    assert listed["defects"][0]["fix"] == "ဖယ်ပါ"
    assert listed["defects"][1]["quote"] == "ဤအချက်ကို တင်ပြသည်။"

    wrapped = parse_judgement("ဒီမှာ ရလဒ်။\n```json\n" + json.dumps({
        "judgement": {
            "rating": 7.5,
            "problems": [{"problem": "ထပ်နေသည်", "quote": "ထပ်သောစာကြောင်း", "fix": "ချုံ့ပါ"}],
        },
        "data": None,
    }, ensure_ascii=False) + "\n```")
    assert wrapped["score"] == 7.5
    assert wrapped["defects"][0]["rule"] == "ထပ်နေသည်"

    legacy = parse_judgement(json.dumps({
        "score": 5,
        "weak_hook": [{"problem": "အစနှေး", "quote": "မင်္ဂလာပါ", "fix": "မြင်ကွင်းနဲ့စပါ"}],
        "bookish_phrasing": [{"problem": "စာအုပ်ဆန်", "evidence": "ဤအချက်ကို တင်ပြသည်။",
                               "fix": "ပြောစကားဆန်အောင် ပြင်ပါ။"}],
        "unexplained_terms": [{"problem": "ဝေါဟာရ မရှင်းပြပါ", "evidence": "diving reflex",
                                 "fix": "နေ့စဉ်ဥပမာနဲ့ ရှင်းပါ။"}],
        "missing_named_references": [{"problem": "Jane Doe မပါ", "evidence": "သုတေသီများ",
                                        "fix": "Jane Doe ကို ထည့်ပါ။"}],
    }, ensure_ascii=False))
    assert legacy["score"] == 5.0
    rules = [item["rule"] for item in legacy["defects"]]
    assert "weak_hook" in rules
    assert "bookish_phrasing" in rules
    assert "missing_named_references" in rules

    clamped = parse_judgement(json.dumps({"score": 12, "defects": [], "strengths": []}))
    assert clamped["score"] == 10.0


def test_unparsable_judge_keeps_raw_text_and_no_score():
    raw = "အစပိုင်းက နှေးနေတယ်။ ထပ်နေတဲ့ စာကြောင်းတွေ ရှိတယ်။"
    fallback = fallback_judgement(raw, ValueError("JSON မမှန်"))
    assert fallback["score"] is None
    assert fallback["parse_failed"] is True
    assert fallback["raw_text"] == raw
    assert fallback["defects"] == []


def test_length_band_check_and_judge_length_defect_enforcement():
    assert TARGET_CHARS == 11000 and BAND_MIN == 9500 and BAND_MAX == 12500
    assert check_length_band("x" * 9499)["in_band"] is False
    assert check_length_band("x" * 9500)["in_band"] is True
    assert check_length_band("x" * 11000)["in_band"] is True
    assert check_length_band("x" * 12500)["in_band"] is True
    assert check_length_band("x" * 12501)["in_band"] is False
    assert length_band_warning(check_length_band("x" * 11000)) == ""
    assert "ပြင်ပ" in length_band_warning(check_length_band("x" * 10))

    data = apply_length_judgement({"score": 6, "defects": [], "strengths": []}, "x" * 8000)
    assert data["draft_char_count"] == 8000
    assert data["length_in_band"] is False
    assert any("8,000" in defect["quote"] for defect in data["defects"])
    assert any("9,500" in defect["rule"] and "12,500" in defect["rule"] for defect in data["defects"])
    assert apply_length_judgement({"score": 8, "defects": [], "strengths": []}, "x" * 11000)["defects"] == []


# ---------- live wiring and prompts ----------

def test_live_loop_stops_early_at_target_score_with_worst_case_estimate(tmp_path, monkeypatch):
    draft = burmese_text(10200, "DRAFT-FIRST")
    service, provider = build_service(
        tmp_path,
        [
            {"text": draft, "cost_usd": 0.001, "reasoning_tokens": 0,
             "usage": {"prompt_tokens": 100, "completion_tokens": 50}},
            {"text": judge_json(PASSING_JUDGE), "cost_usd": 0.0005, "reasoning_tokens": 0,
             "usage": {"prompt_tokens": 100, "completion_tokens": 50}},
        ],
        monkeypatch=monkeypatch,
    )
    before = service.view()
    assert before["missing_research"] is False
    assert before["can_run"] is True
    assert before["estimate"]["model_calls"] == 6
    assert before["estimate"]["worst_case"] is True
    assert before["estimate"]["max_judge_calls"] == 3
    assert before["estimate"]["max_revision_calls"] == 2
    assert before["estimate"]["roles"] == {
        "draft": "google/gemini-3.8-flash",
        "judge": "deepseek/deepseek-v4.1-flash-1214",
        "revision": "google/gemini-3.8-flash",
    }
    assert abs(before["estimated_cost_usd"] - 0.1308) < 1e-9

    view = service.run()

    assert len(provider.calls) == 2
    assert [call["model"] for call in provider.calls] == [
        "gemini-3.8-flash",
        "deepseek/deepseek-v4.1-flash-1214",
    ]
    draft_call, judge_call = provider.calls
    assert SCRIPT_PROMPT in draft_call["prompt"]
    assert "9,500" in draft_call["prompt"] and "12,500" in draft_call["prompt"]
    assert "11,000" in draft_call["prompt"]
    assert PACK["uncertainties"][0] in draft_call["prompt"]
    assert PACK["forbidden"][0] in draft_call["prompt"]
    assert "first 30 seconds" in draft_call["prompt"]
    assert "first minute" in draft_call["prompt"]
    assert "No moral lecture and no CTA" in draft_call["prompt"]
    assert "concrete anchors" in draft_call["prompt"]
    assert "pack_anchors" in draft_call["prompt"]
    assert "concrete_detail" in draft_call["prompt"]
    assert draft_call["max_output_tokens"] == SCRIPT_MAX_OUTPUT_TOKENS == 24000
    assert draft_call["thinking_budget"] == 512

    assert TASTE_PROFILE in judge_call["prompt"]
    assert "9-10" in judge_call["prompt"] and "0-2" in judge_call["prompt"]
    assert "weak hook" in judge_call["prompt"]
    assert "9,500" in judge_call["prompt"] and "12,500" in judge_call["prompt"]
    assert "pack_anchors" in judge_call["prompt"]
    assert "pack_uncertainties" in judge_call["prompt"]
    assert "forbidden_source_structure" in judge_call["prompt"]
    assert "target_length" in judge_call["prompt"]
    assert PACK["uncertainties"][0] in judge_call["prompt"]
    assert PACK["forbidden"][0] in judge_call["prompt"]
    assert "missing named reference ONLY if" in judge_call["prompt"]
    assert "Do NOT deduct for absent humour alone" in judge_call["prompt"]
    assert "forbidden source structure" in judge_call["prompt"]
    assert "facts not supported" in judge_call["prompt"]
    assert draft in judge_call["prompt"]
    assert judge_call["max_output_tokens"] == CRITIQUE_MAX_OUTPUT_TOKENS == 24000
    assert judge_call["reasoning_max_tokens"] == STRUCTURED_REASONING_MAX_TOKENS == 8000

    run = view["current_run"]
    assert run["status"] == "complete"
    assert run["failed_step"] is None
    assert [call["role"] for call in run["model_calls"]] == ["draft", "judge"]
    assert [call["route"] for call in run["model_calls"]] == ["ai-studio", "openrouter"]
    assert all(call["timeout_seconds"] == 240 for call in run["model_calls"])
    assert run["model_calls"][1]["model"] == "deepseek/deepseek-v4.1-flash-1214"
    assert run["model_calls"][1]["reasoning_tokens"] == 0
    assert view["progress"]["running"] is False
    assert view["progress"]["step"] == "done"
    assert view["progress"]["step_label_my"] == "ပြီးပါပြီ"
    assert view["progress"]["judge_calls"] == 1
    assert view["progress"]["revisions_done"] == 0
    assert len(view["versions"]) == 1
    assert view["draft"]["text"].startswith("DRAFT-FIRST")
    assert view["draft"]["score"] == 8.0
    assert view["versions"][0]["score"] == 8.0
    assert view["judge"]["score"] == 8.0
    assert view["judge"]["target_version_id"] == view["draft"]["id"]
    assert view["best_score"] == 8.0
    assert view["target_reached"] is True
    assert view["target_not_reached"] is False
    assert view["recommended_version_id"] == view["draft"]["id"]
    assert view["recommended_version"]["recommended"] is True
    assert view["can_send"] is True
    assert view["can_next_round"] is False

    assert abs(run["actual_cost_usd"] - 0.0015) < 1e-9
    assert abs(view["actual_cost_usd"] - 0.0015) < 1e-9
    records = [json.loads(line) for line in
               (tmp_path / "costs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(records) == 2
    assert [record["role"] for record in records] == ["draft", "critique"]
    assert all(record["job_id"] == run["id"] for record in records)
    assert abs(sum(record["cost_usd"] for record in records) - 0.0015) < 1e-9


def test_prompts_require_pack_anchors_taste_profile_plain_terms_and_revision_guards(tmp_path, monkeypatch):
    evidence = {
        **PACK["evidence"][0],
        "named_people": "Jane Doe",
        "year": "1930",
        "institution_or_place": "Example University",
        "what_they_found": "seal heart rate dropped",
        "concrete_detail": "a seal with a monitor strapped to its chest",
    }
    pack = {**PACK, "evidence": [evidence]}
    save_research(tmp_path, [{**RESEARCH_VERSION, "pack": pack}])
    draft = burmese_text(10200, "DRAFT-NAMED")
    revision = burmese_text(10300, "REV-NAMED")
    service, provider = build_service(
        tmp_path,
        [draft, judge_json(FAILING_JUDGE), revision, judge_json(PASSING_JUDGE)],
        research=False,
        monkeypatch=monkeypatch,
    )
    view = service.run()
    assert len(provider.calls) == 4
    draft_prompt, judge_prompt, revision_prompt, second_judge_prompt = [call["prompt"] for call in provider.calls]

    for prompt in (draft_prompt, judge_prompt, revision_prompt, second_judge_prompt):
        assert "Jane Doe" in prompt
        assert "Example University" in prompt
        assert "a seal with a monitor strapped to its chest" in prompt
        assert "not in source" in prompt
        assert "what_they_found" in prompt
        assert "concrete_detail" in prompt

    assert VOICE_RULES in draft_prompt
    assert "TBH" not in draft_prompt
    assert "thinking aloud" in draft_prompt
    assert "Slang sparse" in draft_prompt
    assert "bookish" in draft_prompt and "everyday example" in draft_prompt
    assert "Never invent" in draft_prompt
    assert '"pack_anchors"' in draft_prompt
    assert "Use pack_anchors and concrete scenes where provided" in draft_prompt

    assert TASTE_PROFILE in judge_prompt
    assert "SCORING GUIDE" in judge_prompt
    assert "missing named reference ONLY if" in judge_prompt
    assert "Do NOT deduct for absent humour alone" in judge_prompt
    assert "uncertainty stated as fact" in judge_prompt
    assert "forbidden source structure" in judge_prompt
    assert "bookish/heavy/dragging" in judge_prompt
    assert "unexplained technical terms" in judge_prompt
    assert "repetition" in judge_prompt
    assert "weak hook" in judge_prompt
    assert "9,500" in judge_prompt and "12,500" in judge_prompt

    assert SCRIPT_PROMPT in revision_prompt
    assert TASTE_PROFILE in revision_prompt
    assert FAILING_JUDGE["defects"][0]["fix"] in revision_prompt
    assert "preserve the listed strengths" in revision_prompt
    assert "targeted edits only" in revision_prompt
    assert "Never invent a named reference" in revision_prompt
    assert "to raise the score" in revision_prompt
    assert "Use ONLY pack facts and pack_anchors" in revision_prompt
    assert "uncertainties must never be stated as fact" in revision_prompt
    assert "forbidden source structure" in revision_prompt
    assert "everyday image/example" in revision_prompt
    assert VOICE_RULES in revision_prompt
    assert "Slang sparse" in revision_prompt
    assert "No other reference may colour register" in revision_prompt

    assert [call["model"] for call in provider.calls] == [
        "gemini-3.8-flash",
        "deepseek/deepseek-v4.1-flash-1214",
        "gemini-3.8-flash",
        "deepseek/deepseek-v4.1-flash-1214",
    ]
    run = view["current_run"]
    assert [call["role"] for call in run["model_calls"]] == ["draft", "judge", "revision", "judge"]
    assert len(view["versions"]) == 2
    assert view["draft"]["score"] == 6.0
    assert view["revision"]["score"] == 8.0
    assert view["recommended_version_id"] == view["revision"]["id"]
    assert view["target_reached"] is True
    assert view["best_score"] == 8.0


def test_judge_prompt_has_no_named_reference_demand_when_pack_provides_none(tmp_path, monkeypatch):
    service, provider = build_service(
        tmp_path,
        [burmese_text(10000, "DRAFT"), judge_json(PASSING_JUDGE)],
        monkeypatch=monkeypatch,
    )
    service.run()
    judge_prompt = provider.calls[1]["prompt"]
    assert '"pack_anchors": []' in judge_prompt
    assert "do NOT deduct for a missing named reference" in judge_prompt
    assert "do not demand one" in judge_prompt
    assert "not in source" in judge_prompt


def test_out_of_band_draft_is_kept_flagged_and_judge_defect_forces_revision(tmp_path, monkeypatch):
    draft = burmese_text(8000, "SHORT-DRAFT")
    revision = burmese_text(10300, "LENGTH-FIXED")
    omitted_length = {"score": 6, "defects": [{
        "quote": "အစပိုင်း", "rule": "weak hook", "fix": "မြင်ကွင်းနဲ့ ချက်ချင်းစပါ။",
    }], "strengths": ["အဆုံးသတ်ကောင်းသည်။"], "summary_my": "အစ နည်းနည်းနှေးသည်။"}
    service, provider = build_service(
        tmp_path,
        [draft, judge_json(omitted_length), revision, judge_json(PASSING_JUDGE)],
        monkeypatch=monkeypatch,
    )
    view = service.run()

    assert len(provider.calls) == 4
    assert [call["role"] for call in view["current_run"]["model_calls"]] == ["draft", "judge", "revision", "judge"]
    assert view["draft"]["text"].startswith("SHORT-DRAFT")
    assert view["draft"]["text"] == draft
    assert view["draft"]["char_count"] == len(draft) == 8000
    assert view["draft"]["length_in_band"] is False
    assert view["draft"]["warnings"]
    assert view["draft"]["score"] == 6.0
    assert view["revision"]["length_in_band"] is True
    assert view["revision"]["score"] == 8.0
    assert len(view["versions"]) == 2

    first_judge = view["judgements"][-1]
    defects = first_judge["defects"]
    assert any("8,000" in defect["quote"] for defect in defects)
    assert any("9,500" in defect["rule"] and "12,500" in defect["rule"] for defect in defects)
    assert first_judge["target_version_id"] == view["draft"]["id"]
    assert "8,000" in provider.calls[1]["prompt"]
    assert "9,500" in provider.calls[1]["prompt"] and "12,500" in provider.calls[1]["prompt"]
    assert "8,000" in provider.calls[2]["prompt"]
    assert "9,500" in provider.calls[2]["prompt"] and "12,500" in provider.calls[2]["prompt"]
    revision_block = json.loads(provider.calls[2]["prompt"].split("INPUT (JSON):\n", 1)[1])
    assert any("8,000" in defect["quote"] for defect in revision_block["defects"])


def test_loop_caps_at_two_revisions_and_recommends_highest_scoring_version(tmp_path, monkeypatch):
    draft = burmese_text(10000, "DRAFT-HIGHSCORE")
    rev1 = burmese_text(10100, "REV1-LOWSCORE")
    rev2 = burmese_text(10200, "REV2-LOWER")
    service, provider = build_service(
        tmp_path,
        [
            draft,
            judge_json({"score": 6.5, "defects": [{"quote": "q", "rule": "vague", "fix": "fix"}],
                        "strengths": ["s"], "summary_my": "m"}),
            rev1,
            judge_json({"score": 5.0, "defects": [{"quote": "q", "rule": "drag", "fix": "fix"}],
                        "strengths": ["s"], "summary_my": "m"}),
            rev2,
            judge_json({"score": 6.0, "defects": [{"quote": "q", "rule": "bookish", "fix": "fix"}],
                        "strengths": ["s"], "summary_my": "m"}),
        ],
        monkeypatch=monkeypatch,
    )
    view = service.run()

    assert len(provider.calls) == 6
    assert [call["model"] for call in provider.calls] == [
        "gemini-3.8-flash",
        "deepseek/deepseek-v4.1-flash-1214",
        "gemini-3.8-flash",
        "deepseek/deepseek-v4.1-flash-1214",
        "gemini-3.8-flash",
        "deepseek/deepseek-v4.1-flash-1214",
    ]
    assert [call["role"] for call in view["current_run"]["model_calls"]] == [
        "draft", "judge", "revision", "judge", "revision", "judge",
    ]
    assert MAX_REVISIONS == 2
    run = view["current_run"]
    assert run["status"] == "complete"
    assert run["revisions_done"] == 2
    assert len(run["revision_version_ids"]) == 2
    assert len(view["versions"]) == 3
    assert view["versions"][0]["text"].startswith("REV2-LOWER")
    assert view["versions"][1]["text"].startswith("REV1-LOWSCORE")
    assert view["versions"][2]["text"].startswith("DRAFT-HIGHSCORE")
    assert [v["score"] for v in view["versions"]] == [6.0, 5.0, 6.5]
    assert view["recommended_version_id"] == view["draft"]["id"]
    assert view["recommended_version"]["recommended"] is True
    assert view["best_score"] == 6.5
    assert view["target_reached"] is False
    assert view["target_not_reached"] is True
    assert "7/10" in view["target_note_my"] and "မရ" in view["target_note_my"]
    assert "အကြံပြု" in view["progress"]["message_my"]
    assert view["can_send"] is True
    assert view["can_run"] is True
    assert len(view["judgements"]) == 3
    assert len(provider.calls) == 6
    assert service.script_for_send()["version_id"] == view["draft"]["id"]
    document = json.loads((tmp_path / "ideas" / "scripts" / "idea-b1-c1.json").read_text(encoding="utf-8"))
    assert [v["version_number"] for v in document["versions"]] == [1, 2, 3]
    assert document["versions"][0]["id"] == view["draft"]["id"]
    assert document["versions"][2]["id"] == view["revision"]["id"]


def test_unparsable_judge_keeps_raw_no_score_and_does_one_revision_from_raw(tmp_path, monkeypatch):
    draft = burmese_text(10000, "DRAFT-KEEP")
    raw_judge = "အစပိုင်းက နှေးနေတယ်။ ဒုတိယအပိုင်းမှာ ထပ်နေတယ်။ JSON မဟုတ်ဘဲ ဒီစာသားအတိုင်း ပြင်ပါ။"
    revision = burmese_text(10100, "REV-AFTER-RAW-JUDGE")
    service, provider = build_service(
        tmp_path,
        [draft, raw_judge, revision, judge_json(PASSING_JUDGE)],
        monkeypatch=monkeypatch,
    )
    view = service.run()
    run = view["current_run"]

    assert len(provider.calls) == 4
    assert [call["role"] for call in run["model_calls"]] == ["draft", "judge", "revision", "judge"]
    assert run["status"] == "complete"
    assert len(view["versions"]) == 2
    assert len(view["judgements"]) == 2
    assert view["draft"]["text"].startswith("DRAFT-KEEP")
    assert view["revision"]["text"].startswith("REV-AFTER-RAW-JUDGE")
    first = view["judgements"][-1]
    assert first["parse_failed"] is True
    assert first["score"] is None
    assert first["raw_text"] == raw_judge
    assert first["target_version_id"] == view["draft"]["id"]
    assert view["draft"]["score"] is None
    assert run["warnings"]
    assert raw_judge in provider.calls[2]["prompt"]
    assert "not valid JSON" in provider.calls[2]["prompt"]
    assert view["revision"]["score"] == 8.0
    assert view["recommended_version_id"] == view["revision"]["id"]
    assert view["target_reached"] is True


# ---------- failure, diagnostics, resume ----------

def test_judge_failure_keeps_draft_sendable_and_resume_only_judges_without_draft_regeneration(tmp_path, monkeypatch):
    draft = burmese_text(10000, "DRAFT-OK")
    service, provider = build_service(
        tmp_path,
        [draft, RuntimeError("400 INVALID_ARGUMENT: provider unavailable")],
        monkeypatch=monkeypatch,
    )
    failed = service.run()
    run = failed["current_run"]
    assert len(provider.calls) == 2
    assert run["status"] == "partial"
    assert run["failed_step"] == "judge"
    assert len(failed["versions"]) == 1
    assert failed["draft"]["text"].startswith("DRAFT-OK")
    assert failed["draft"]["score"] is None
    assert failed["judgements"] == []
    assert "Taste judge" in failed["progress"]["error_my"] or "စစ်ဆေး" in failed["progress"]["error_my"]
    assert failed["can_resume"] is True and failed["resume_step"] == "judge"
    assert failed["can_send"] is True
    assert failed["recommended_version_id"] == failed["draft"]["id"]
    assert service.script_for_send()["version_id"] == failed["draft"]["id"]
    draft_id = failed["draft"]["id"]

    provider.responses.append(judge_json(PASSING_JUDGE))
    resumed = service.resume()

    assert len(provider.calls) == 3
    assert [call["model"] for call in provider.calls] == [
        "gemini-3.8-flash", "deepseek/deepseek-v4.1-flash-1214", "deepseek/deepseek-v4.1-flash-1214",
    ]
    new_run = resumed["current_run"]
    assert new_run["resume_from"] == "judge"
    assert [call["role"] for call in new_run["model_calls"]] == ["judge"]
    assert resumed["draft"]["id"] == draft_id
    assert resumed["draft"]["score"] == 8.0
    assert len(resumed["versions"]) == 1
    assert len(resumed["judgements"]) == 1
    assert resumed["progress"]["error_my"] == ""
    assert resumed["current_run"]["status"] == "complete"


def test_revision_failure_keeps_scored_versions_and_resume_skips_draft_and_rejudging(tmp_path, monkeypatch):
    draft = burmese_text(10000, "DRAFT")
    revision = burmese_text(10100, "REVISION-RESUMED")
    service, provider = build_service(
        tmp_path,
        [draft, judge_json(FAILING_JUDGE), RuntimeError("400 INVALID_ARGUMENT: revision provider down")],
        monkeypatch=monkeypatch,
    )
    failed = service.run()
    run = failed["current_run"]
    assert len(provider.calls) == 3
    assert len(failed["versions"]) == 1
    assert len(failed["judgements"]) == 1
    assert failed["draft"]["score"] == 6.0
    assert run["status"] == "partial"
    assert run["failed_step"] == "revision"
    assert failed["can_resume"] is True and failed["resume_step"] == "revision"
    assert failed["can_send"] is True
    assert failed["recommended_version_id"] == failed["draft"]["id"]
    assert "ပြင်" in failed["progress"]["error_my"]
    draft_id = failed["draft"]["id"]
    judgement_id = failed["judge"]["id"]
    document_before = json.loads((tmp_path / "ideas" / "scripts" / "idea-b1-c1.json").read_text(encoding="utf-8"))
    versions_before = json.loads(json.dumps(document_before["versions"]))

    provider.responses.extend([revision, judge_json(PASSING_JUDGE)])
    resumed = service.resume()

    assert len(provider.calls) == 5
    assert [call["model"] for call in provider.calls[3:]] == [
        "gemini-3.8-flash", "deepseek/deepseek-v4.1-flash-1214",
    ]
    assert provider.calls[3]["prompt"].count("DRAFT") >= 1
    new_run = resumed["current_run"]
    assert new_run["resume_from"] == "revision"
    assert [call["role"] for call in new_run["model_calls"]] == ["revision", "judge"]
    assert len(resumed["versions"]) == 2
    assert len(resumed["judgements"]) == 2
    assert resumed["draft"]["id"] == draft_id
    assert resumed["draft"]["score"] == 6.0
    assert resumed["revision"]["text"].startswith("REVISION-RESUMED")
    assert resumed["revision"]["score"] == 8.0
    assert resumed["recommended_version_id"] == resumed["revision"]["id"]
    assert resumed["progress"]["error_my"] == ""
    document_after = json.loads((tmp_path / "ideas" / "scripts" / "idea-b1-c1.json").read_text(encoding="utf-8"))
    assert document_after["versions"][:len(versions_before)] == versions_before
    assert document_after["judgements"][0]["id"] == judgement_id


def test_mid_loop_judge_failure_after_revision_resumes_without_respending_scored_work(tmp_path, monkeypatch):
    draft = burmese_text(10000, "DRAFT-MID")
    rev1 = burmese_text(10100, "REV1-MID")
    rev2 = burmese_text(10200, "REV2-MID")
    service, provider = build_service(
        tmp_path,
        [draft, judge_json(FAILING_JUDGE), rev1, RuntimeError("400 INVALID_ARGUMENT: judge provider down")],
        monkeypatch=monkeypatch,
    )
    failed = service.run()
    assert len(provider.calls) == 4
    assert failed["current_run"]["failed_step"] == "judge"
    assert len(failed["versions"]) == 2
    assert failed["draft"]["score"] == 6.0
    assert failed["revision"]["score"] is None
    assert failed["can_resume"] is True and failed["resume_step"] == "judge"
    assert failed["can_send"] is True
    assert failed["recommended_version_id"] == failed["draft"]["id"]
    assert len(failed["judgements"]) == 1

    provider.responses.extend([
        judge_json({"score": 5, "defects": [{"quote": "q", "rule": "drag", "fix": "fix"}],
                    "strengths": ["s"], "summary_my": "m"}),
        rev2,
        judge_json(PASSING_JUDGE),
    ])
    resumed = service.resume()

    assert len(provider.calls) == 7
    assert [call["role"] for call in resumed["current_run"]["model_calls"]] == ["judge", "revision", "judge"]
    assert len(resumed["versions"]) == 3
    assert len(resumed["judgements"]) == 3
    judgements_on_draft = [j for j in resumed["judgements"] if j["target_version_id"] == failed["draft"]["id"]]
    assert len(judgements_on_draft) == 1
    assert [v["score"] for v in resumed["versions"]] == [8.0, 5.0, 6.0]
    assert resumed["recommended_version_id"] == resumed["revision"]["id"]


def test_empty_judge_records_diagnostics_and_resume_uses_saved_draft(tmp_path, monkeypatch):
    draft = burmese_text(10000, "DRAFT-DIAG")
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
    assert len(provider.calls) == 3
    assert [call["model"] for call in provider.calls] == [
        "gemini-3.8-flash",
        "deepseek/deepseek-v4.1-flash-1214",
        "deepseek/deepseek-v4.1-flash-1214",
    ]
    assert failed["progress"]["error_my"]
    assert "finish_reason=length" in failed["progress"]["error_detail"]
    assert "reasoning_tokens=8000" in failed["progress"]["error_detail"]
    assert failed["progress"]["error_reason_my"]
    assert failed["can_resume"] is True and failed["resume_step"] == "judge"
    assert run["failed_step"] == "judge"
    failed_call = run["failed_calls"][0]
    assert failed_call["model"] == "deepseek/deepseek-v4.1-flash-1214"
    assert failed_call["route"] == "openrouter"
    assert failed_call["finish_reason"] == "length"
    assert failed_call["reasoning_tokens"] == 8000
    assert failed_call["usage"]["reasoning_tokens"] == 8000
    assert failed_call["timeout_seconds"] == 240

    provider.responses.extend([judge_json(PASSING_JUDGE)])
    resumed = service.resume()
    assert len(provider.calls) == 4
    assert [call["model"] for call in provider.calls[3:]] == ["deepseek/deepseek-v4.1-flash-1214"]
    assert resumed["current_run"]["status"] == "complete"
    assert len(resumed["versions"]) == 1
    assert resumed["draft"]["score"] == 8.0


def test_billed_empty_judge_is_not_retried_and_cost_is_recorded(tmp_path, monkeypatch):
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
    assert failed["current_run"]["failed_step"] == "judge"
    assert len(failed["current_run"]["failed_calls"]) == 1
    assert failed["current_run"]["failed_calls"][0]["attempts"] == 1
    assert abs(failed["current_run"]["actual_cost_usd"] - 0.0133) < 1e-9
    assert failed["can_resume"] is True and failed["resume_step"] == "judge"
    records = [json.loads(line) for line in
               (tmp_path / "costs.jsonl").read_text(encoding="utf-8").splitlines()]
    judge_records = [record for record in records if record["role"] == "critique"]
    assert len(judge_records) == 1
    assert judge_records[0]["error_type"] == "EmptyResponse"
    assert abs(judge_records[0]["cost_usd"] - 0.0123) < 1e-9


def test_draft_failure_is_plain_burmese_and_manual_resume_starts_from_draft(tmp_path, monkeypatch):
    draft = burmese_text(10000, "DRAFT-OK")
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
    assert failed["can_send"] is False
    assert len(failed["current_run"]["failed_calls"]) == 1

    provider.responses.extend([draft, judge_json(PASSING_JUDGE)])
    resumed = service.resume()
    assert len(provider.calls) == 3
    new_run = resumed["current_run"]
    assert new_run["resume_from"] == "draft"
    assert [call["role"] for call in new_run["model_calls"]] == ["draft", "judge"]
    assert resumed["progress"]["running"] is False
    assert resumed["progress"]["state"] == "complete"
    assert resumed["progress"]["error_my"] == ""
    assert resumed["error_my"] == ""
    assert len(resumed["versions"]) == 1
    assert resumed["draft"]["score"] == 8.0


def test_resume_rejects_incomplete_run_that_has_nothing_to_resume(tmp_path, monkeypatch):
    service, _ = build_service(tmp_path, [], monkeypatch=monkeypatch)
    with pytest.raises(ScriptStageError):
        service.begin_resume()
    assert service.view()["can_resume"] is False


# ---------- stub, append-only, stale, missing research ----------

def test_stub_mode_runs_taste_loop_keeps_append_only_versions_and_no_manual_second_round(tmp_path):
    service, provider = build_service(tmp_path, [], stub=True)
    view = service.run()
    assert provider.calls == []
    assert view["current_run"]["status"] == "complete"
    assert view["progress"]["running"] is False
    assert view["progress"]["step"] == "done"
    assert len(view["versions"]) == 2
    assert [v["kind"] for v in view["versions"]] == ["revision", "draft"]
    assert [v["version_number"] for v in view["versions"]] == [2, 1]
    assert [v["score"] for v in view["versions"]] == [8.0, 6.0]
    assert len(view["judgements"]) == 2
    assert view["recommended_version_id"] == view["revision"]["id"]
    assert view["recommended_version"]["recommended"] is True
    assert view["target_reached"] is True
    assert view["can_next_round"] is False
    assert view["can_run"] is True
    for version in view["versions"]:
        band = check_length_band(version["text"])
        assert band["in_band"] is True
        assert version["char_count"] == len(version["text"])
        assert version["length_in_band"] is True
    assert view["draft"]["text"] != view["revision"]["text"]

    document_before = json.loads((tmp_path / "ideas" / "scripts" / "idea-b1-c1.json").read_text(encoding="utf-8"))
    first_versions = json.loads(json.dumps(document_before["versions"]))
    with pytest.raises(ScriptStageError):
        service.begin_resume()
    assert not hasattr(service, "begin_next_round")
    assert not hasattr(service, "next_round")
    assert STEPS == ("draft", "judge", "revision")
    document_after = json.loads((tmp_path / "ideas" / "scripts" / "idea-b1-c1.json").read_text(encoding="utf-8"))
    assert document_after["versions"] == first_versions


def test_missing_research_shows_plain_burmese_and_no_run(tmp_path, monkeypatch):
    service, provider = build_service(tmp_path, [], research=False, monkeypatch=monkeypatch)
    view = service.view()
    assert view["chosen"]["candidate_id"] == "b1-c1"
    assert view["missing_research"] is True
    assert view["can_run"] is False
    assert view["can_resume"] is False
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
    provider = FakeProvider([draft, judge_json(PASSING_JUDGE)])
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


def test_stale_running_state_recovers_and_allows_resume_from_judge(tmp_path, monkeypatch):
    service, provider = build_service(tmp_path, [], monkeypatch=monkeypatch)
    draft = burmese_text(10000, "DRAFT-STALE")
    version = {
        "id": "v1-draft-stale", "text": draft, "kind": "draft",
        "label_my": "မူကြမ်း v1", "version_number": 1,
        "created_at": "2026-12-19T00:00:00+00:00", "char_count": len(draft),
        "length_in_band": True, "length_band": check_length_band(draft),
        "round": 1, "run_id": "script:idea-b1-c1:old", "research_version_id": "research-v1",
        "score": None,
    }
    document = {
        "idea_id": "idea-b1-c1",
        "champion": CARD,
        "research_version_id": "research-v1",
        "versions": [version],
        "judgements": [],
        "runs": [{
            "id": "script:idea-b1-c1:old", "run_id": "script:idea-b1-c1:old",
            "seq": 1, "round": 1, "status": "running", "failed_step": None,
            "created_at": "2026-12-19T00:00:00+00:00", "finished_at": None,
            "research_version_id": "research-v1", "draft_version_id": version["id"],
            "current_version_id": version["id"], "revision_version_ids": [],
            "judgement_ids": [], "judged_version_ids": [], "last_judgement_id": None,
            "last_score": None, "last_parse_failed": False, "last_has_raw": False,
            "last_has_guidance": False, "revisions_done": 0,
            "failures": [], "failed_calls": [], "model_calls": [],
            "prior_cost_usd": 0.0, "actual_cost_usd": 0.0, "total_cost_usd": 0.0,
            "error_my": "", "error_reason_my": "", "error_detail": "",
        }],
        "current_run_id": "script:idea-b1-c1:old",
        "progress": {
            "state": "running", "running": True, "run_id": "script:idea-b1-c1:old",
            "round": 1, "step": "judge", "step_label_my": "Taste judge စစ်ဆေး",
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
    assert recovered_run["failed_step"] == "judge"
    assert stale["can_resume"] is True and stale["resume_step"] == "judge"
    assert stale["can_send"] is True
    assert "ပြတ်တောက်" in stale["progress"]["message_my"]

    provider.responses.extend([judge_json(PASSING_JUDGE)])
    resumed = service.resume()
    assert resumed["progress"]["state"] == "complete"
    assert resumed["progress"]["error_my"] == ""
    assert resumed["error_my"] == ""
    assert len(provider.calls) == 1
    assert len(resumed["versions"]) == 1
    assert resumed["draft"]["score"] == 8.0


def test_ui_and_routes_contract_remove_critique_stage_and_manual_round_button():
    root = Path(__file__).resolve().parents[1]
    main_source = (root / "app" / "main.py").read_text(encoding="utf-8")
    html = (root / "app" / "static" / "script.html").read_text(encoding="utf-8")
    js = (root / "app" / "static" / "script.js").read_text(encoding="utf-8")
    stage_source = (root / "app" / "script_stage.py").read_text(encoding="utf-8")
    research_html = (root / "app" / "static" / "research.html").read_text(encoding="utf-8")
    champions_html = (root / "app" / "static" / "champions.html").read_text(encoding="utf-8")

    assert '@app.get("/script"' in main_source
    assert '@app.get("/api/script")' in main_source
    assert '@app.get("/api/script/versions/{version_id}")' in main_source
    assert '@app.post("/api/script/run"' in main_source
    assert '@app.post("/api/script/resume"' in main_source
    assert '@app.post("/api/script/send-to-job"' in main_source
    assert 'href="/script"' in research_html
    assert 'href="/script"' in champions_html
    assert "/api/script/next-round" not in main_source
    assert "next-round" not in main_source
    assert "next-round" not in html and "next-round" not in js
    assert 'id="next-round"' not in html
    assert "nextRoundButton" not in js and "begin_next_round" not in stage_source
    assert "begin_next_round" not in stage_source and "def next_round" not in stage_source

    for text in ("Script ရေးမယ်", "Taste judge", "မူကြမ်း", "ပြင်ဆင်", "Copy", "target"):
        assert text in html or text in js or text in stage_source
    assert "progress.running" in js and "schedulePoll" in js
    assert "if (data.progress && data.progress.running) schedulePoll();" in js
    assert "estimated_cost_usd" in js and "actual_cost_usd" in js
    assert "max_judge_calls" in js and "max_revisions" in js
    assert "char_count" in js and "clipboard" in js
    assert "data-send-version" in js and "version_id: sendVersionButton.dataset.sendVersion" in js
    assert "parse_failed" in js and "raw_text" in js
    assert "score" in js and "defects" in js
    assert "target_not_reached" in stage_source and "target_note_my" in js
    assert "recommended_version" in js and "အကြံပြု" in js
    assert "/api/script/run" in js and "/api/script/resume" in js
    assert "/api/script/send-to-job" in js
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
    assert "Taste judge" in page.text
    view = client.get("/api/script").json()
    assert view["chosen"]["candidate_id"] == "b1-c1"
    assert view["missing_research"] is False
    assert view["estimate"]["model_calls"] == 6
    accepted = client.post("/api/script/run")
    assert accepted.status_code == 202
    payload = accepted.json()
    assert payload["accepted"] is True
    assert payload["estimate"]["model_calls"] == 6
    assert submitted and submitted[0][1][0] == "idea-b1-c1"
    assert submitted[0][1][1] == payload["run_id"]
    assert client.post("/api/script/next-round").status_code == 404

    monkeypatch.setattr(main, "script_service", missing)
    rejected = client.post("/api/script/run")
    assert rejected.status_code == 422
    assert MISSING_RESEARCH_MY in rejected.json()["detail"]
    assert client.post("/api/script/send-to-job").status_code == 404


def test_send_recommended_script_uses_own_script_job_input_shape_and_records_research_version(tmp_path, monkeypatch):
    service, _ = build_service(tmp_path, [], stub=True)
    view = service.run()
    recommended_text = view["recommended_version"]["text"]
    assert view["recommended_version_id"] == view["revision"]["id"]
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
        "script": recommended_text,
        "genres": [],
        "duration_minutes": None,
        "topic": CARD["title_my"],
    }
    assert payload["script"] == recommended_text
    assert payload["research_version_id"] == RESEARCH_VERSION["id"]
    assert submitted and submitted[0][1] == (payload["job_id"],)
    document = json.loads((tmp_path / "ideas" / "scripts" / "idea-b1-c1.json").read_text(encoding="utf-8"))
    assert document["sent_job_id"] == payload["job_id"]
    assert document["sent_version_id"] == view["recommended_version_id"]
    assert document["sent_research_version_id"] == RESEARCH_VERSION["id"]
    assert service.final_script()["text"] == recommended_text


def test_partial_run_highest_scored_version_remains_sendable_and_records_research_version(tmp_path, monkeypatch):
    service, provider = build_service(
        tmp_path,
        [burmese_text(10000, "DRAFT-PARTIAL"), judge_json(FAILING_JUDGE), RuntimeError("400 INVALID_ARGUMENT: revision down")],
        monkeypatch=monkeypatch,
    )
    failed = service.run()
    assert failed["can_send"] is True
    assert failed["recommended_version_id"] == failed["draft"]["id"]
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
    assert payload["version_id"] == failed["draft"]["id"]
    assert payload["research_version_id"] == RESEARCH_VERSION["id"]
    assert payload["script"].startswith("DRAFT-PARTIAL")
    document = json.loads((tmp_path / "ideas" / "scripts" / "idea-b1-c1.json").read_text(encoding="utf-8"))
    assert document["sent_version_id"] == failed["draft"]["id"]
    assert document["sent_research_version_id"] == RESEARCH_VERSION["id"]


def test_any_saved_version_is_sendable_and_research_version_is_recorded(tmp_path, monkeypatch):
    service, _ = build_service(tmp_path, [], stub=True)
    view = service.run()
    versions = view["versions"]
    assert len(versions) == 2
    assert [version["kind"] for version in versions] == ["revision", "draft"]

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

    assert len(submitted) == 2
    bad = client.post("/api/script/send-to-job", json={"version_id": "missing-version"})
    assert bad.status_code == 404
    wrong_type = client.post("/api/script/send-to-job", json={"version_id": 123})
    assert wrong_type.status_code == 422


def test_recommended_version_tie_prefers_in_band_then_closest_to_target():
    document = {"versions": [
        {"id": "v4", "kind": "revision", "version_number": 4, "score": 6.0,
         "char_count": 9752, "text": "x"},
        {"id": "v5", "kind": "revision", "version_number": 5, "score": 6.0,
         "char_count": 8511, "text": "x"},
    ]}
    assert ScriptStageService._recommended_version(document)["id"] == "v4"

    document["versions"][1]["char_count"] = 10900
    assert ScriptStageService._recommended_version(document)["id"] == "v5"

    document["versions"][0]["score"] = 6.5
    assert ScriptStageService._recommended_version(document)["id"] == "v4"
