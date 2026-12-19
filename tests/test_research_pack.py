import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.research_pack import (
    MAX_PACK_PAGE_CHARS,
    MAX_PACK_TOTAL_CHARS,
    NOT_IN_SOURCE,
    OUTLINE_MAX_OUTPUT_TOKENS,
    PACK_MAX_OUTPUT_TOKENS,
    ResearchPackError,
    ResearchPackService,
    apply_evidence_guard,
    describe_error,
    parse_outline,
    parse_pack,
    parse_questions,
    trim_pages_for_pack,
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

SEEDS = [{
    "source_video_id": "seed-1",
    "source_channel": "Test Channel",
    "source_title": "Diving seals",
    "question": "Why do diving seals slow their heart?",
    "assumed_answer": "Because they hold their breath.",
    "mechanism": "The diving reflex lowers heart rate.",
    "impact": "It saves oxygen.",
    "key_facts": ["Diving seals lower their heart rate through the diving reflex."],
}]

QUESTIONS = ["q1 diving reflex evidence", "q2 seal heart rate study", "q3 seal experiment numbers"]


class FakeChampionService:
    def __init__(self, card):
        self.card = card

    def state(self):
        return {"rounds": [{"chosen": self.card, "shown": [self.card]}],
                "last_choice": {"candidate_id": self.card["candidate_id"]}}


class FakeSeedBank:
    def __init__(self, seeds):
        self._seeds = seeds

    def seeds(self):
        return {"seeds": self._seeds}


class FakeExa:
    def __init__(self, pages=None, fail_queries=None, error="Web ရှာဖွေမှု မအောင်မြင်ပါ (Exa)။"):
        self.pages = pages or {}
        self.fail_queries = set(fail_queries or [])
        self.error = error
        self.queries = []

    def search(self, query):
        self.queries.append(query)
        if query in self.fail_queries or (not self.pages and not self.fail_queries):
            raise ResearchPackError(self.error)
        return self.pages.get(query, [])


class FakeProvider:
    def __init__(self, responses, costs=None):
        self.responses = list(responses)
        self.costs = list(costs or [0.001] * len(responses))
        self.calls = []

    def generate(self, prompt, **kwargs):
        self.calls.append({"prompt": prompt, **kwargs})
        entry = self.responses.pop(0)
        if isinstance(entry, BaseException):
            raise entry
        if isinstance(entry, dict):
            payload = {"text": "", "input_tokens": 10, "output_tokens": 5,
                       "finish_reason": "STOP", **entry}
            cost = payload.pop("cost_usd", None)
            if cost is None:
                cost = self.costs.pop(0) if self.costs else 0.001
            return {**payload, "cost_usd": cost}
        text = entry
        cost = self.costs.pop(0) if self.costs else 0.001
        return {"text": text, "input_tokens": 10, "output_tokens": 5,
                "cost_usd": cost, "finish_reason": "STOP"}

    def generate_vision(self, prompt, images, **kwargs):
        raise AssertionError("vision is not used")


def config(tmp_path, *, stub=False, prices=None, exa_key="test-exa-key", exa=None):
    value = {
        "stub_mode": stub,
        "provider": "fake",
        "model": "fake",
        "roles": {"research": "fake-research", "outline": "fake-outline"},
        "retry": {"max_attempts": 1},
        "cost_usage_path": tmp_path / "costs.jsonl",
        "quota_counter_path": tmp_path / "counts.json",
        "openrouter": {"prices": prices or {
            "fake-research": {"prompt": 0.0000001, "completion": 0.0000005},
            "fake-outline": {"prompt": 0.0000001, "completion": 0.0000005},
        }},
    }
    if exa_key is not None:
        value["exa_api_key"] = exa_key
    if exa is not None:
        value["exa"] = exa
    return value


def pack_response():
    return json.dumps({
        "main_question": "ဖျံတွေ ဘာကြောင့် နှလုံးခုန်နှေးတာလဲ?",
        "assumed_answer": "အသက်မရှူနိုင်လို့။",
        "mechanism": "Diving reflex က နှလုံးခုန်နှုန်းကို လျှော့ချတယ်။",
        "evidence": [
            {"fact": "Diving seals lower their heart rate through the diving reflex.",
             "why_it_matters": "Mechanism ကို ရှင်းပြတယ်။", "source": "https://example.org/q1-a"},
            {"fact": "Ancient Egyptians measured the Nile flood with a stone tablet in 1820.",
             "why_it_matters": "ဒါက မထောက်ပံ့ပါ။", "source": "https://example.org/q2-a"},
            {"fact": "A controlled study measured heart rate reduction in seals.",
             "why_it_matters": "ဥပမာကို ထောက်ပံ့တယ်။", "source": "https://example.org/q2-a"},
            {"fact": "The 1930 experiment used three seals.",
             "why_it_matters": "မရှိသော ရင်းမြစ်။", "source": "https://not-kept.example/page"},
        ],
        "layers": [
            {"question": "ဘာကြောင့် နှလုံးခုန်နှေးတာလဲ?", "evidence": ["Diving seals lower their heart rate through the diving reflex."]},
            {"question": "ဘယ်လို သက်သေပြခဲ့လဲ?", "evidence": ["A controlled study measured heart rate reduction in seals."]},
            {"question": "ဘယ်လို ကန့်သတ်ချက်ရှိလဲ?", "evidence": ["A controlled study measured heart rate reduction in seals."]},
            {"question": "ဘဝမှာ ဘယ်လိုသက်ရောက်လဲ?", "evidence": ["Diving seals lower their heart rate through the diving reflex."]},
        ],
        "myanmar_connection": "none found",
        "uncertainties": [],
        "forbidden": ["မူရင်း ဗီဒီယို အစီအစဉ်ကို မကူးယူရ။"],
    }, ensure_ascii=False)


def outline_response():
    return json.dumps({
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
    }, ensure_ascii=False)


def build_service(tmp_path, *, stub=False, provider=None, exa=None, exa_key="test-exa-key", prices=None,
                  exa_config=None):
    return ResearchPackService(
        tmp_path / "ideas", config(tmp_path, stub=stub, prices=prices, exa_key=exa_key, exa=exa_config),
        champion_service=FakeChampionService(CARD), seed_bank=FakeSeedBank(SEEDS),
        provider=provider, exa_client=exa,
    )


def pages():
    return {
        QUESTIONS[0]: [{"title": "Diving reflex", "url": "https://example.org/q1-a",
                        "text": "Diving seals lower their heart rate through the diving reflex.", "question": QUESTIONS[0]}],
        QUESTIONS[1]: [{"title": "Seal study", "url": "https://example.org/q2-a",
                        "text": "A controlled study measured heart rate reduction in seals.", "question": QUESTIONS[1]}],
        QUESTIONS[2]: [{"title": "Seal numbers", "url": "https://example.org/q3-a",
                        "text": "The 1930 experiment used three seals.", "question": QUESTIONS[2]}],
    }


# ---------- parsers ----------

def test_questions_parser_accepts_object_list_and_markdown_fence():
    assert parse_questions('```json\n{"questions":["a","b","c"]}\n```') == ["a", "b", "c"]
    assert parse_questions('[{"query":"q one"}, "q two", "q three"]') == ["q one", "q two", "q three"]


def test_pack_parser_accepts_list_fence_and_alternate_field_names():
    raw = "```json\n" + json.dumps([{
        "question": "Q", "assumption": "A", "real_mechanism": "M",
        "evidence_items": [{"claim": "F", "why": "W", "url": "seed"}],
        "layer_map": [{"layer_question": "LQ", "answers": ["F"]}],
        "myanmar_link": "none found", "caveats": ["C"], "avoid": ["X"],
    }], ensure_ascii=False) + "\n```"
    pack = parse_pack(raw)
    assert pack["main_question"] == "Q"
    assert pack["assumed_answer"] == "A"
    assert pack["mechanism"] == "M"
    assert pack["evidence"] == [{
        "fact": "F", "why_it_matters": "W", "source": "seed",
        "named_people": "not in source", "year": "not in source",
        "institution_or_place": "not in source", "what_they_found": "not in source",
        "concrete_detail": "not in source",
    }]
    assert pack["layers"] == [{"question": "LQ", "evidence": ["F"]}]
    assert pack["uncertainties"] == ["C"]
    assert pack["forbidden"] == ["X"]


def test_pack_parser_records_named_source_fields_and_defaults_not_in_source():
    raw = json.dumps({
        "question": "Q", "assumption": "A", "mechanism": "M",
        "evidence": [
            {"fact": "F1", "why_it_matters": "W", "source": "u",
             "named_people": "Jane Doe", "year": "1930",
             "institution_or_place": "Example University",
             "what_they_found": "heart rate fell in seals",
             "concrete_detail": "a seal with a monitor strapped to its chest"},
            {"fact": "F2", "why_it_matters": "W2", "source": "u2",
             "named_people": "", "year": "Not In Source",
             "institution": "not in source", "finding_summary": "not in source"},
        ],
        "myanmar_connection": "none found", "uncertainties": [], "forbidden": [],
    }, ensure_ascii=False)
    pack = parse_pack(raw)
    assert pack["evidence"][0] == {
        "fact": "F1", "why_it_matters": "W", "source": "u",
        "named_people": "Jane Doe", "year": "1930",
        "institution_or_place": "Example University",
        "what_they_found": "heart rate fell in seals",
        "concrete_detail": "a seal with a monitor strapped to its chest",
    }
    assert pack["evidence"][1]["named_people"] == NOT_IN_SOURCE
    assert pack["evidence"][1]["year"] == NOT_IN_SOURCE
    assert pack["evidence"][1]["institution_or_place"] == NOT_IN_SOURCE
    assert pack["evidence"][1]["what_they_found"] == NOT_IN_SOURCE
    assert pack["evidence"][1]["concrete_detail"] == NOT_IN_SOURCE


def test_evidence_guard_preserves_named_source_fields_for_supported_fact():
    pack = parse_pack(json.dumps({
        "main_question": "Q", "assumed_answer": "A", "mechanism": "M",
        "evidence": [{
            "fact": "Diving seals lower their heart rate through the diving reflex.",
            "why_it_matters": "W", "source": "https://example.org/q1-a",
            "named_people": "Jane Doe", "year": "1930",
            "institution_or_place": "Example University",
            "what_they_found": "heart rate fell in seals",
            "concrete_detail": "seal in cold water",
        }],
        "myanmar_connection": "none found", "uncertainties": [], "forbidden": [],
    }, ensure_ascii=False))
    kept = list(pages().values())[0] + list(pages().values())[1] + list(pages().values())[2]
    guarded, moved = apply_evidence_guard(pack, SEEDS, kept)
    assert moved == []
    assert guarded["evidence"][0]["named_people"] == "Jane Doe"
    assert guarded["evidence"][0]["year"] == "1930"
    assert guarded["evidence"][0]["institution_or_place"] == "Example University"
    assert guarded["evidence"][0]["what_they_found"] == "heart rate fell in seals"
    assert guarded["evidence"][0]["concrete_detail"] == "seal in cold water"


def test_outline_parser_accepts_fence_alternate_names_and_fills_target_chars():
    raw = "```json\n" + json.dumps({
        "hook": "H", "main_question": "Q",
        "section_list": [
            {"section_question": "S1", "evidence_used": ["E"], "transition": "T"},
            {"section_question": "S2", "evidence_used": "E", "transition": "T"},
            {"section_question": "S3", "evidence_used": "E", "transition": "T"},
            {"section_question": "S4", "evidence_used": "E", "transition": "T"},
        ],
        "mid_video_turn": "M", "ending": "E",
    }, ensure_ascii=False) + "\n```"
    outline = parse_outline(raw)
    assert outline["hook_scene"] == "H"
    assert outline["big_question"] == "Q"
    assert len(outline["sections"]) == 4
    assert all(section["target_chars"] > 0 for section in outline["sections"])
    assert all("anchors" in section and "concrete_scene" in section for section in outline["sections"])
    assert outline["mid_turn"] == "M"
    assert outline["ending_takeaway"] == "E"

    with_anchors = parse_outline(json.dumps({
        "hook_scene": "H", "big_question": "Q",
        "sections": [
            {"question": "S1", "evidence": "E", "anchors": ["Jane Doe", "1930"],
             "concrete_scene": "a seal diving in cold water", "turn": "T", "target_chars": 2750},
        ],
        "mid_turn": "M", "ending_takeaway": "E",
    }, ensure_ascii=False))
    section = with_anchors["sections"][0]
    assert section["anchors"] == ["Jane Doe", "1930"]
    assert section["concrete_scene"] == "a seal diving in cold water"


def test_unsupported_and_unknown_source_evidence_moves_to_uncertainties():
    pack = parse_pack(pack_response())
    guarded, moved = apply_evidence_guard(pack, SEEDS, list(pages().values())[0] + list(pages().values())[1] + list(pages().values())[2])
    facts = [item["fact"] for item in guarded["evidence"]]
    assert "Diving seals lower their heart rate through the diving reflex." in facts
    assert "A controlled study measured heart rate reduction in seals." in facts
    assert "Ancient Egyptians measured the Nile flood with a stone tablet in 1820." not in facts
    assert "The 1930 experiment used three seals." not in facts
    assert any("Ancient Egyptians" in item for item in guarded["uncertainties"])
    assert any("1930 experiment" in item for item in guarded["uncertainties"])
    assert moved


def test_prompts_ask_anchor_questions_and_outline_has_chain_anchors_and_scene(tmp_path):
    provider = FakeProvider([json.dumps({"questions": QUESTIONS}), pack_response(), outline_response()])
    service = build_service(tmp_path, provider=provider, exa=FakeExa(pages()))
    service.run()
    questions_prompt = provider.calls[0]["prompt"]
    assert "anchor-seeking questions" in questions_prompt
    for word in ("who", "when", "where", "how many"):
        assert word in questions_prompt
    assert "main mechanism" in questions_prompt and "evidence" in questions_prompt

    outline_prompt = provider.calls[2]["prompt"]
    assert "question->answer->deeper-question chain" in outline_prompt
    assert "anchors" in outline_prompt
    assert "concrete scene/object" in outline_prompt
    assert "concrete_scene" in outline_prompt


# ---------- live wiring ----------

def test_live_run_makes_exactly_three_model_calls_and_keeps_pages(tmp_path):
    provider = FakeProvider([json.dumps({"questions": QUESTIONS}), pack_response(), outline_response()])
    exa = FakeExa(pages())
    service = build_service(tmp_path, provider=provider, exa=exa)
    view = service.run()
    version = view["current_version"]

    assert len(provider.calls) == 3
    assert [call["model"] for call in provider.calls] == ["fake-research", "fake-research", "fake-outline"]
    assert exa.queries == QUESTIONS
    assert len(version["pages"]) == 3
    assert version["pages"][0]["chars"] > 0
    assert len(version["pack"]["evidence"]) == 2
    assert len(version["outline"]["sections"]) == 4
    assert version["status"] == "complete"
    assert view["progress"]["running"] is False
    assert abs(version["actual_cost_usd"] - 0.003) < 1e-9
    assert provider.calls[1]["max_output_tokens"] == 24000
    assert provider.calls[1]["reasoning_max_tokens"] == 8000
    assert "exclude_reasoning" not in provider.calls[1]
    assert provider.calls[2]["max_output_tokens"] == 24000
    assert provider.calls[2]["reasoning_max_tokens"] == 8000
    assert "exclude_reasoning" not in provider.calls[2]
    assert version["model_calls"][1]["finish_reason"] == "STOP"
    assert version["model_calls"][1]["reasoning_tokens"] == 0
    assert "usage" in version["model_calls"][1]


def test_live_pack_prompt_uses_pages_and_forbids_invented_facts(tmp_path):
    provider = FakeProvider([json.dumps({"questions": QUESTIONS}), pack_response(), outline_response()])
    service = build_service(tmp_path, provider=provider, exa=FakeExa(pages()))
    service.run()
    prompt = provider.calls[1]["prompt"]
    assert "Use ONLY facts present in the seed records" in prompt
    assert "https://example.org/q1-a" in prompt
    assert "Never introduce facts absent from the pack" in provider.calls[2]["prompt"]
    assert '"named_people":"... or not in source"' in prompt
    assert '"year":"... or not in source"' in prompt
    assert '"institution_or_place":"... or not in source"' in prompt
    assert '"what_they_found":"... or not in source"' in prompt
    assert '"concrete_detail":"... or not in source"' in prompt
    assert 'write exactly "not in source"' in prompt
    assert "Never infer, guess, combine, or invent a person, year, institution, place" in prompt
    assert "concrete detail/scene/object" in prompt


def test_exa_failure_degrades_to_seed_only_and_is_marked(tmp_path):
    pack = json.loads(pack_response())
    pack["evidence"] = [{"fact": "Diving seals lower their heart rate through the diving reflex.",
                         "why_it_matters": "Mechanism", "source": "seed"}]
    provider = FakeProvider([json.dumps({"questions": QUESTIONS}), json.dumps(pack, ensure_ascii=False), outline_response()])
    service = build_service(tmp_path, provider=provider, exa=FakeExa(fail_queries=set(QUESTIONS)))
    view = service.run()
    version = view["current_version"]

    assert version["seed_only"] is True
    assert version["pages"] == []
    assert view["web_search_failed"] is True
    assert any(item["step"] == "search" for item in version["failures"])
    assert version["pack"]["evidence"][0]["source"] == "seed"
    assert version["status"] == "complete"


def test_one_failed_exa_search_does_not_fail_the_run(tmp_path):
    provider = FakeProvider([json.dumps({"questions": QUESTIONS}), pack_response(), outline_response()])
    exa = FakeExa(pages(), fail_queries={QUESTIONS[1]})
    service = build_service(tmp_path, provider=provider, exa=exa)
    view = service.run()
    version = view["current_version"]

    assert version["seed_only"] is False
    assert len(version["pages"]) == 2
    assert any(item["step"] == "search" for item in version["failures"])
    assert version["status"] == "complete"


def test_model_failure_stops_without_retry_and_keeps_partial_state(tmp_path):
    provider = FakeProvider(["not json at all"])
    service = build_service(tmp_path, provider=provider, exa=FakeExa(pages()))
    view = service.run()
    version = view["current_version"]

    assert len(provider.calls) == 1
    assert version["status"] == "failed"
    assert version["failed_step"] == "questions"
    assert view["progress"]["running"] is False
    assert "မေးခွန်း" in view["progress"]["error_my"]


def test_new_run_clears_previous_error(tmp_path):
    bad = FakeProvider(["not json at all"])
    service = build_service(tmp_path, provider=bad, exa=FakeExa(pages()))
    service.run()
    assert service.view()["progress"]["error_my"]

    service.provider = FakeProvider([json.dumps({"questions": QUESTIONS}), pack_response(), outline_response()])
    view = service.run()
    assert view["progress"]["error_my"] == ""
    assert view["progress"]["state"] == "complete"
    assert len(view["versions"]) == 2


def test_exa_client_uses_exact_endpoint_full_text_and_timeout():
    from app.research_pack import ExaClient

    seen = {}

    class Response:
        status = 200

        def read(self):
            return json.dumps({"results": [{"title": "T", "url": "https://example.org/a", "text": "x" * 30000}]}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    def opener(request, timeout):
        seen["url"] = request.full_url
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.data)
        seen["timeout"] = timeout
        return Response()

    client = ExaClient("secret-test-key", opener=opener, timeout_seconds=12)
    pages = client.search("q one")
    assert seen["url"] == "https://api.exa.ai/search"
    assert seen["body"]["contents"]["text"]["maxCharacters"] == 20000
    assert seen["timeout"] == 12
    assert pages[0]["url"] == "https://example.org/a"
    assert len(pages[0]["text"]) == 20000


def test_research_ui_polls_only_while_running_and_shows_step_labels():
    source = (Path(__file__).parents[1] / "app" / "static" / "research.js").read_text(encoding="utf-8")
    module = (Path(__file__).parents[1] / "app" / "research_pack.py").read_text(encoding="utf-8")
    assert "if (data.progress && data.progress.running) schedulePoll();" in source
    assert "seed အချက်အလက်များသာ" in source
    for label in ("မေးခွန်းထုတ်", "web ရှာ", "pack ဆောက်", "outline ဆွဲ"):
        assert label in module


def test_fewer_questions_still_make_three_searches(tmp_path):
    provider = FakeProvider([json.dumps({"questions": ["only one question"]}), pack_response(), outline_response()])
    exa = FakeExa(pages())
    service = build_service(tmp_path, provider=provider, exa=exa)
    view = service.run()
    assert len(exa.queries) == 3
    assert exa.queries[0] == "only one question"
    assert view["current_version"]["status"] == "complete"


# ---------- persistence / cost / stale ----------

def test_versioning_keeps_old_version_on_rerun(tmp_path):
    service = build_service(tmp_path, stub=True)
    first = service.run()["current_version"]
    second = service.run()["current_version"]

    document = service.store.load(service.idea_id(CARD))
    assert len(document["versions"]) == 2
    assert first["id"] != second["id"]
    old = next(item for item in document["versions"] if item["id"] == first["id"])
    assert old["pack"] and old["outline"]
    assert document["current_version_id"] == second["id"]
    assert len(service.view()["versions"]) == 2


def test_estimate_before_run_and_actual_cost_from_usage_log(tmp_path):
    provider = FakeProvider([json.dumps({"questions": QUESTIONS}), pack_response(), outline_response()],
                            costs=[0.002, 0.003, 0.001])
    service = build_service(tmp_path, provider=provider, exa=FakeExa(pages()))
    estimate = service.estimate()
    assert 0 < estimate["estimated_cost_usd"] <= 0.05
    assert estimate["model_calls"] == 3

    version = service.run()["current_version"]
    assert abs(version["actual_cost_usd"] - 0.006) < 1e-9
    records = [json.loads(line) for line in (tmp_path / "costs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len([record for record in records if record["job_id"] == version["run_id"]]) == 3


def test_missing_exa_key_is_plain_burmese_error(tmp_path):
    service = build_service(tmp_path, provider=FakeProvider([]), exa=None, exa_key=None)
    with pytest.raises(ResearchPackError) as error:
        service.begin()
    message = str(error.value)
    assert "EXA_API_KEY" in message and ".env" in message
    assert "Traceback" not in message


def test_stale_running_state_recovers_and_keeps_partial_work(tmp_path):
    service = build_service(tmp_path, stub=True)
    idea_id = service.idea_id(CARD)
    old = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
    service.store.save({
        "idea_id": idea_id, "champion": CARD, "current_version_id": "v1",
        "versions": [{
            "id": "v1", "run_id": "research:stale", "created_at": old, "finished_at": None,
            "status": "running", "failed_step": None, "questions": ["q1"], "pages": [],
            "pack": None, "outline": None, "failures": [], "seed_only": False,
            "estimated_cost_usd": 0.0, "actual_cost_usd": 0.0, "model_calls": [],
        }],
        "progress": {"state": "running", "running": True, "step": "pack",
                     "version_id": "v1", "updated_at": old, "message_my": "pack ဆောက်နေသည်…"},
    })

    view = service.view()
    assert view["progress"]["running"] is False
    assert view["progress"]["state"] == "stale"
    version = view["current_version"]
    assert version["status"] == "partial"
    assert version["failed_step"] == "pack"
    assert version["questions"] == ["q1"]
    assert version["failures"][-1]["step"] == "pack"
    assert version["failures"][-1]["reason_my"]
    assert view["can_resume"] is True
    assert view["resume_step"] == "pack"


def test_no_champion_returns_plain_message_and_no_run(tmp_path):
    service = ResearchPackService(tmp_path / "ideas", config(tmp_path), champion_service=None,
                                  seed_bank=FakeSeedBank(SEEDS), provider=FakeProvider([]))
    view = service.view()
    assert view["chosen"] is None
    assert view["can_run"] is False
    assert view["can_resume"] is False
    assert "Champion မရွေးရသေးပါ" in view["progress"]["message_my"]
    with pytest.raises(ResearchPackError):
        service.begin()
    with pytest.raises(ResearchPackError):
        service.begin_resume()


# ---------- failure detail, pack trimming, resume ----------

@pytest.mark.parametrize(("detail", "expected"), [
    ("LLM provider failed after 1 attempts: EmptyResponse: Provider returned no text", "အဖြေ"),
    ("request timed out after 180s", "အချိန်"),
    ("HTTP 429 rate limit exceeded", "ကန့်သတ်ချက်"),
    ("context length too long", "ကြီးလွန်း"),
    ("JSON ဖတ်၍ မရပါ", "JSON"),
    ("connection reset by peer", "ကွန်ရက်"),
    ("401 unauthorized api key", "API key"),
])
def test_describe_error_maps_common_failures_to_plain_burmese(detail, expected):
    assert expected in describe_error(detail)


def test_pack_empty_response_surfaces_reason_and_detail_in_version_and_progress(tmp_path):
    empty = {"text": "", "input_tokens": 12000, "output_tokens": 8192,
             "reasoning_tokens": 8192, "finish_reason": "length",
             "native_finish_reason": "length", "cost_usd": 0.0,
             "usage": {"prompt_tokens": 12000, "completion_tokens": 8192,
                       "total_tokens": 20192, "reasoning_tokens": 8192}}
    provider = FakeProvider([
        json.dumps({"questions": QUESTIONS}),
        empty, empty,
    ])
    service = build_service(tmp_path, provider=provider, exa=FakeExa(pages()))
    view = service.run()
    version = view["current_version"]

    assert len(provider.calls) == 3
    assert version["status"] == "partial"
    assert version["failed_step"] == "pack"
    assert version["questions"] == QUESTIONS
    assert len(version["pages"]) == 3
    assert "EmptyResponse" in version["error_detail"]
    assert "finish_reason=length" in version["error_detail"]
    assert "reasoning_tokens=8192" in version["error_detail"]
    assert "EmptyResponse" in version["failures"][-1]["detail"]
    failure = next(item for item in version["failures"] if item["step"] == "pack")
    assert "EmptyResponse" in failure["detail"]
    assert failure["reason_my"] == version["error_reason_my"]
    assert "အဖြေ" in failure["reason_my"]
    assert failure["call"]["finish_reason"] == "length"
    assert failure["call"]["reasoning_tokens"] == 8192
    assert version["failed_calls"][-1] == failure["call"]
    assert version["error_my"] == "Research pack ဆောက်၍ မရပါ။"
    assert view["progress"]["error_my"] == version["error_my"]
    assert view["progress"]["error_reason_my"] == version["error_reason_my"]
    assert view["progress"]["error_detail"] == version["error_detail"]
    assert view["error_detail"] == version["error_detail"]
    assert view["can_resume"] is True
    assert view["resume_step"] == "pack"

    document = service.store.load(service.idea_id(CARD))
    assert "EmptyResponse" in document["error_detail"]
    assert document["error_reason_my"]
    assert "test-exa-key" not in json.dumps(document, ensure_ascii=False)


def test_empty_pack_response_retries_once_with_larger_budget_and_bounded_reasoning(tmp_path):
    empty = {"text": "", "input_tokens": 12000, "output_tokens": 24000,
             "reasoning_tokens": 8000, "finish_reason": "length", "cost_usd": 0.0}
    provider = FakeProvider([
        json.dumps({"questions": QUESTIONS}),
        empty, pack_response(), outline_response(),
    ])
    exa = FakeExa(pages())
    service = build_service(tmp_path, provider=provider, exa=exa)
    view = service.run()
    version = view["current_version"]

    assert version["status"] == "complete"
    assert len(provider.calls) == 4
    assert len(exa.queries) == 3
    assert provider.calls[1]["max_output_tokens"] == 24000
    assert provider.calls[2]["max_output_tokens"] == 48000
    for call in provider.calls[1:3]:
        assert call["reasoning_max_tokens"] == 8000
        assert "exclude_reasoning" not in call
    assert provider.calls[3]["max_output_tokens"] == 24000
    assert provider.calls[3]["reasoning_max_tokens"] == 8000
    assert "exclude_reasoning" not in provider.calls[3]
    assert [record["role"] for record in version["model_calls"]] == ["research", "research", "outline"]
    assert version["model_calls"][1]["attempts"] == 2
    assert version["model_calls"][1]["finish_reason"] == "STOP"
    assert version["model_calls"][1]["usage"]
    assert version["failed_calls"] == []
    assert not any(item["step"] == "pack" for item in version["failures"])


def test_trim_pages_for_pack_caps_text_and_keeps_relevant_parts():
    card = {**CARD, "mechanism": "Nesprin-2 mechanical stress suppresses cancer growth"}
    filler = "\n\n".join(f"Filler block {i} " + ("neutral filler text " * 25) for i in range(20))
    relevant = "Nesprin-2 mechanical stress suppresses cancer growth in cardiac tissue."
    page_text = filler + "\n\n" + relevant
    pages_in = [
        {"title": f"T{i}", "url": f"https://example.org/{i}",
         "question": "Nesprin-2 cancer growth study", "text": page_text}
        for i in range(2)
    ]
    trimmed = trim_pages_for_pack(card, SEEDS, pages_in, total_chars=1200, page_chars=900)

    assert len(trimmed) == 2
    assert all(page["trimmed"] for page in trimmed)
    assert all(page["full_chars"] == len(page_text) for page in trimmed)
    assert all(len(page["text"]) <= 600 for page in trimmed)
    assert sum(len(page["text"]) for page in trimmed) <= 1200
    assert all("Nesprin-2 mechanical stress suppresses cancer growth" in page["text"] for page in trimmed)
    assert all(len(page["text"]) < len(page_text) for page in trimmed)


def test_pack_prompt_uses_configured_trim_caps(tmp_path):
    question = QUESTIONS[0]
    filler = "\n\n".join("Generic filler paragraph " + ("noise " * 80) for _ in range(4))
    relevant = "Nesprin-2 cardiac mechanical stress suppresses tumor growth in heart tissue."
    custom_pages = {
        question: [{"title": "Mechanic study", "url": "https://example.org/mech",
                    "question": "What studies show Nesprin-2 mechanical stress suppresses tumor growth?",
                    "text": filler + "\n\n" + relevant}],
        QUESTIONS[1]: [{"title": "Study", "url": "https://example.org/q2-a", "question": QUESTIONS[1],
                        "text": "A controlled study measured heart rate reduction in seals."}],
        QUESTIONS[2]: [{"title": "Numbers", "url": "https://example.org/q3-a", "question": QUESTIONS[2],
                        "text": "The 1930 experiment used three seals."}],
    }
    provider = FakeProvider([json.dumps({"questions": QUESTIONS}), pack_response(), outline_response()])
    service = build_service(tmp_path, provider=provider, exa=FakeExa(custom_pages),
                            exa_config={"pack_total_chars": 900, "pack_page_chars": 300})
    view = service.run()

    assert service.pack_total_chars == 900
    assert service.pack_page_chars == 300
    assert view["current_version"]["status"] == "complete"
    prompt = provider.calls[1]["prompt"]
    assert '"trimmed": true' in prompt
    assert "Nesprin-2 cardiac mechanical stress suppresses tumor growth" in prompt
    assert "Generic filler paragraph" not in prompt
    assert "noise noise noise" not in prompt


def test_resume_after_pack_failure_reuses_questions_and_pages_without_new_search_or_model_calls(tmp_path):
    empty = {"text": "", "input_tokens": 12000, "output_tokens": 8192,
             "reasoning_tokens": 8192, "finish_reason": "length", "cost_usd": 0.0}
    provider = FakeProvider([
        json.dumps({"questions": QUESTIONS}),
        empty, empty,
    ])
    exa = FakeExa(pages())
    service = build_service(tmp_path, provider=provider, exa=exa)
    failed = service.run()["current_version"]

    assert failed["status"] == "partial"
    assert failed["failed_step"] == "pack"
    assert len(exa.queries) == 3
    assert len(provider.calls) == 3
    saved_questions = list(failed["questions"])
    saved_urls = [page["url"] for page in failed["pages"]]
    prior_calls = len(provider.calls)

    provider.responses.extend([pack_response(), outline_response()])
    view = service.resume(failed["id"])
    resumed = view["current_version"]

    assert resumed["id"] != failed["id"]
    assert resumed["status"] == "complete"
    assert resumed["resumed_from"] == failed["id"]
    assert resumed["resume_from"] == "pack"
    assert resumed["questions"] == saved_questions
    assert [page["url"] for page in resumed["pages"]] == saved_urls
    assert resumed["pack"] and resumed["outline"]
    assert len(exa.queries) == 3
    new_calls = provider.calls[prior_calls:]
    assert [call["model"] for call in new_calls] == ["fake-research", "fake-outline"]
    assert [record["role"] for record in resumed["model_calls"]] == ["research", "outline"]
    assert abs(resumed["prior_cost_usd"] - failed["total_cost_usd"]) < 1e-9
    assert abs(resumed["total_cost_usd"] - (failed["total_cost_usd"] + resumed["actual_cost_usd"])) < 1e-9
    assert view["can_resume"] is False

    document = service.store.load(service.idea_id(CARD))
    assert len(document["versions"]) == 2
    original = next(item for item in document["versions"] if item["id"] == failed["id"])
    assert original["status"] == "partial"
    assert "EmptyResponse" in original["failures"][-1]["detail"]


def test_resume_after_outline_failure_only_calls_outline(tmp_path):
    provider = FakeProvider([
        json.dumps({"questions": QUESTIONS}),
        pack_response(),
        RuntimeError("request timed out"),
        RuntimeError("request timed out"),
    ])
    exa = FakeExa(pages())
    service = build_service(tmp_path, provider=provider, exa=exa)
    failed = service.run()["current_version"]

    assert failed["status"] == "partial"
    assert failed["failed_step"] == "outline"
    assert failed["pack"] and failed["outline"] is None
    assert "timed out" in failed["failures"][-1]["detail"]
    assert "အချိန်" in failed["failures"][-1]["reason_my"]
    assert len(provider.calls) == 4
    assert len(exa.queries) == 3
    prior_calls = len(provider.calls)
    saved_pack = failed["pack"]

    provider.responses.append(outline_response())
    resumed = service.resume()["current_version"]

    assert resumed["status"] == "complete"
    assert resumed["resumed_from"] == failed["id"]
    assert resumed["resume_from"] == "outline"
    assert resumed["questions"] == QUESTIONS
    assert [page["url"] for page in resumed["pages"]] == [page["url"] for page in failed["pages"]]
    assert resumed["pack"] == saved_pack
    assert resumed["outline"]
    assert len(exa.queries) == 3
    assert [call["model"] for call in provider.calls[prior_calls:]] == ["fake-outline"]
    assert [record["role"] for record in resumed["model_calls"]] == ["outline"]


def test_resume_search_plan_reuses_questions_only_and_reruns_search_pack_outline(tmp_path):
    provider = FakeProvider([pack_response(), outline_response()])
    exa = FakeExa(pages())
    service = build_service(tmp_path, provider=provider, exa=exa)
    idea_id = service.idea_id(CARD)
    old_id = "v1-search-partial"
    now = datetime.now(timezone.utc).isoformat()
    service.store.save({
        "idea_id": idea_id, "champion": CARD, "current_version_id": old_id,
        "versions": [{
            "id": old_id, "run_id": "research:search-partial", "created_at": now, "finished_at": now,
            "status": "partial", "failed_step": "search", "mode": "live",
            "questions": list(QUESTIONS), "pages": [], "pack": None, "outline": None,
            "outline_warnings": [], "failures": [], "warnings": [], "seed_only": False,
            "estimated_cost_usd": 0.01, "actual_cost_usd": 0.001, "prior_cost_usd": 0.0,
            "total_cost_usd": 0.001, "model_calls": [], "error_my": "", "error_reason_my": "",
            "error_detail": "",
        }],
        "progress": {"state": "partial", "running": False, "step": "search", "version_id": old_id,
                     "message_my": "Web ရှာနေသည်…", "error_my": "", "error_reason_my": "",
                     "error_detail": "", "updated_at": now},
    })

    view = service.view()
    assert view["can_resume"] is True
    assert view["resume_step"] == "search"

    resumed = service.resume(old_id)["current_version"]
    assert resumed["status"] == "complete"
    assert resumed["resume_from"] == "search"
    assert resumed["questions"] == QUESTIONS
    assert len(resumed["pages"]) == 3
    assert exa.queries == QUESTIONS
    assert [call["model"] for call in provider.calls] == ["fake-research", "fake-outline"]
    assert [record["role"] for record in resumed["model_calls"]] == ["research", "outline"]
    assert abs(resumed["prior_cost_usd"] - 0.001) < 1e-9
    assert abs(resumed["total_cost_usd"] - (resumed["prior_cost_usd"] + resumed["actual_cost_usd"])) < 1e-9


def test_stub_resume_from_pack_keeps_saved_questions_and_pages(tmp_path):
    service = build_service(tmp_path, stub=True, exa=FakeExa(pages()))
    idea_id = service.idea_id(CARD)
    old_id = "v1-stub-partial"
    now = datetime.now(timezone.utc).isoformat()
    saved_page = {"title": "Saved", "url": "https://example.org/saved",
                  "text": "Saved stub page text.", "question": "saved question", "chars": 22}
    service.store.save({
        "idea_id": idea_id, "champion": CARD, "current_version_id": old_id,
        "versions": [{
            "id": old_id, "run_id": "research:stub-partial", "created_at": now, "finished_at": now,
            "status": "partial", "failed_step": "pack", "mode": "stub",
            "questions": ["saved question"], "pages": [saved_page], "pack": None, "outline": None,
            "outline_warnings": [], "failures": [], "warnings": [], "seed_only": False,
            "estimated_cost_usd": 0.0, "actual_cost_usd": 0.0, "prior_cost_usd": 0.0,
            "total_cost_usd": 0.0, "model_calls": [], "error_my": "", "error_reason_my": "",
            "error_detail": "",
        }],
        "progress": {"state": "partial", "running": False, "step": "pack", "version_id": old_id,
                     "message_my": "pack", "error_my": "", "error_reason_my": "", "error_detail": "",
                     "updated_at": now},
    })
    assert service.view()["can_resume"] is True

    resumed = service.resume(old_id)["current_version"]
    assert resumed["status"] == "complete"
    assert resumed["resume_from"] == "pack"
    assert resumed["questions"] == ["saved question"]
    assert resumed["pages"] == [saved_page]
    assert resumed["pack"]["main_question"]
    assert resumed["outline"]["sections"]
    assert resumed["resumed_from"] == old_id


def test_resume_rejects_complete_version_without_creating_a_version(tmp_path):
    service = build_service(tmp_path, stub=True)
    complete = service.run()["current_version"]
    with pytest.raises(ResearchPackError) as error:
        service.resume(complete["id"])
    assert "ဆက်လုပ်" in str(error.value)
    document = service.store.load(service.idea_id(CARD))
    assert len(document["versions"]) == 1
    assert service.view()["can_resume"] is False


def test_ui_and_config_expose_resume_failure_detail_and_keep_roles():
    root = Path(__file__).parents[1]
    js = (root / "app" / "static" / "research.js").read_text(encoding="utf-8")
    html = (root / "app" / "static" / "research.html").read_text(encoding="utf-8")
    main_source = (root / "app" / "main.py").read_text(encoding="utf-8")
    config_text = (root / "config.yaml").read_text(encoding="utf-8")

    assert 'id="resume-research"' in html
    assert "/api/research/resume" in js
    assert '@app.post("/api/research/resume"' in main_source
    for token in ("resumeButton", "error_detail", "error_reason_my"):
        assert token in js
    assert MAX_PACK_TOTAL_CHARS == 24000
    assert MAX_PACK_PAGE_CHARS == 6000
    assert PACK_MAX_OUTPUT_TOKENS == 24000
    assert OUTLINE_MAX_OUTPUT_TOKENS == 24000

    import yaml
    loaded = yaml.safe_load(config_text)
    assert loaded["roles"]["research"] == "deepseek/deepseek-v4.1-flash-1214"
    assert loaded["roles"]["outline"] == "deepseek/deepseek-v4.1-flash-1214"
    assert loaded["exa"]["pack_total_chars"] == 24000
    assert loaded["exa"]["pack_page_chars"] == 6000
    assert loaded["openrouter"]["pack_max_output_tokens"] == 24000
    assert loaded["openrouter"]["outline_max_output_tokens"] == 24000
    assert loaded["openrouter"]["structured_reasoning"] == {"max_tokens": 8000}
