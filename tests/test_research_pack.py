import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.research_pack import (
    ResearchPackError,
    ResearchPackService,
    apply_evidence_guard,
    parse_outline,
    parse_pack,
    parse_questions,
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
        text = self.responses.pop(0)
        return {"text": text, "input_tokens": 10, "output_tokens": 5,
                "cost_usd": self.costs.pop(0), "finish_reason": "STOP"}

    def generate_vision(self, prompt, images, **kwargs):
        raise AssertionError("vision is not used")


def config(tmp_path, *, stub=False, prices=None, exa_key="test-exa-key"):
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


def build_service(tmp_path, *, stub=False, provider=None, exa=None, exa_key="test-exa-key", prices=None):
    return ResearchPackService(
        tmp_path / "ideas", config(tmp_path, stub=stub, prices=prices, exa_key=exa_key),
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
    assert pack["evidence"] == [{"fact": "F", "why_it_matters": "W", "source": "seed"}]
    assert pack["layers"] == [{"question": "LQ", "evidence": ["F"]}]
    assert pack["uncertainties"] == ["C"]
    assert pack["forbidden"] == ["X"]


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
    assert outline["mid_turn"] == "M"
    assert outline["ending_takeaway"] == "E"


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


def test_live_pack_prompt_uses_pages_and_forbids_invented_facts(tmp_path):
    provider = FakeProvider([json.dumps({"questions": QUESTIONS}), pack_response(), outline_response()])
    service = build_service(tmp_path, provider=provider, exa=FakeExa(pages()))
    service.run()
    assert "Use ONLY facts present in the seed records" in provider.calls[1]["prompt"]
    assert "https://example.org/q1-a" in provider.calls[1]["prompt"]
    assert "Never introduce facts absent from the pack" in provider.calls[2]["prompt"]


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


def test_no_champion_returns_plain_message_and_no_run(tmp_path):
    service = ResearchPackService(tmp_path / "ideas", config(tmp_path), champion_service=None,
                                  seed_bank=FakeSeedBank(SEEDS), provider=FakeProvider([]))
    view = service.view()
    assert view["chosen"] is None
    assert view["can_run"] is False
    assert "Champion မရွေးရသေးပါ" in view["progress"]["message_my"]
    with pytest.raises(ResearchPackError):
        service.begin()
