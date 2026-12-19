import json
from pathlib import Path

import pytest

from app.champions import ChampionService, judge_candidates, select_champions, validate_candidate


def candidate(bucket=1, candidate_id='c1', passes=None, rejects=0):
    value = {
        'bucket': bucket, 'candidate_id': candidate_id, 'title_my': 'ခေါင်းစဉ်', 'hook_my': 'ဟွတ်',
        'assumed_answer': 'ယူဆချက်', 'mechanism': 'mechanism',
        'layers': ['အလွှာ ၁', 'အလွှာ ၂', 'အလွှာ ၃', 'အလွှာ ၄'],
        'concrete_example': 'စမ်းသပ်ချက်', 'changed_view': 'အရင် → အခု', 'source_seed_ids': ['s1'],
    }
    if bucket == 3: value.update(named_place_event='ပုဂံဖြစ်ရပ်', when='၁၉၄၂ ခုနှစ်')
    if bucket == 5: value.update(life_course_milestones=['မွေး', 'လူငယ်', 'အို'], viewer_life_comparisons='ဘဝနှိုင်းယှဉ်', past_or_controlled_society='အတိတ်လူ့အဖွဲ့')
    if bucket == 6: value.update(room_scale_scenes=['အခန်း', 'စမ်းသပ်ခန်း', 'ဘူတာ'], real_anchor='တိုင်းတာချက်', unknown_place_or_world='မသိကမ္ဘာ')
    if passes is not None:
        value['judge_votes'] = {f'j{i}': {'decision': 'pass' if i < passes else 'reject', 'weakest_point': ''} for i in range(3)}
        value.update(passes=passes, rejects=rejects, status='champion' if passes >= 2 else 'waiting' if passes == 1 else 'rejected')
    return value


def test_candidate_validation_warns_on_bucket_rules_without_rejecting():
    invalid = candidate(3)
    invalid.pop('named_place_event', None)
    invalid.pop('when', None)
    result = validate_candidate(invalid, 3)
    assert result['bucket_warnings'] == ['bucket 3 missing named_place_event', 'bucket 3 missing when']

    invalid = candidate(5)
    invalid.pop('life_course_milestones', None)
    result = validate_candidate(invalid, 5)
    assert 'bucket 5 missing life_course_milestones' in result['bucket_warnings']

    invalid = candidate(6)
    invalid.pop('room_scale_scenes', None)
    result = validate_candidate(invalid, 6)
    assert 'bucket 6 missing room_scale_scenes' in result['bucket_warnings']


def test_structurally_broken_candidate_still_rejects():
    invalid = candidate(1)
    invalid.pop('title_my')
    with pytest.raises(ValueError, match='missing candidate field: title_my'):
        validate_candidate(invalid, 1)


def test_judge_prompt_receives_validation_warnings(tmp_path: Path):
    class FakeProvider:
        def __init__(self):
            self.prompt = ''
        def generate(self, prompt, **kwargs):
            self.prompt = prompt
            return {'text': json.dumps({'judgments': []}), 'input_tokens': 1, 'output_tokens': 1, 'finish_reason': 'STOP'}
    provider = FakeProvider()
    service = ChampionService(tmp_path, {'stub_mode': False, 'provider': 'fake', 'model': 'fake', 'roles': {'viewer_judge': 'viewer'}, 'retry': {'max_attempts': 1}}, llm_factory=lambda: provider)
    card = validate_candidate(candidate(3), 3)
    card['bucket_warnings'] = ['bucket 3 missing named_place_event']
    service._judge('viewer_judge', [card])
    assert 'Treat validation_warnings and bucket_warnings as evidence' in provider.prompt
    assert 'bucket 3 missing named_place_event' in provider.prompt


def test_two_of_three_passes_is_selectable_champion():
    cards = [candidate(1, 'a')]
    decisions = {
        'viewer_judge': [{'candidate_id': 'a', 'decision': 'pass', 'weakest_point': 'viewer point'}],
        'editor_judge': [{'candidate_id': 'a', 'decision': 'pass', 'weakest_point': 'editor point'}],
        'skeptic_judge': [{'candidate_id': 'a', 'decision': 'waiting', 'weakest_point': 'skeptic point'}],
    }
    judged = judge_candidates(cards, decisions)
    assert judged[0]['status'] == 'champion'
    assert [card['candidate_id'] for card in select_champions(judged)] == ['a']
    assert judged[0]['dissent'] == ['skeptic point']


def test_judge_prompts_are_role_specific(tmp_path: Path):
    class FakeProvider:
        def __init__(self):
            self.prompts = []
        def generate(self, prompt, **kwargs):
            self.prompts.append(prompt)
            return {'text': json.dumps({'judgments': []}), 'input_tokens': 1, 'output_tokens': 1, 'finish_reason': 'STOP'}
    provider = FakeProvider()
    service = ChampionService(tmp_path, {'stub_mode': False, 'provider': 'fake', 'model': 'fake', 'roles': {'viewer_judge': 'viewer', 'editor_judge': 'editor', 'skeptic_judge': 'skeptic'}, 'retry': {'max_attempts': 1}}, llm_factory=lambda: provider)
    for role in ('viewer_judge', 'editor_judge', 'skeptic_judge'):
        service._judge(role, [candidate(1)])
    assert "Will the viewer's view change" in provider.prompts[0]
    assert 'sustain a 10-minute script without repetition' in provider.prompts[1]
    assert 'already done/seen, predictable from the title' in provider.prompts[2]
    for prompt in provider.prompts:
        assert 'NOT fact-checking' in prompt
        assert 'validation_warnings and bucket_warnings' in prompt
        assert 'weakest point must be within your own role' in prompt
        assert 'Anchor potential' in prompt
        assert 'named people, years, places, numbers, and concrete scenes' in prompt
        assert 'no anchor potential is weak even if curious' in prompt
        assert 'Do not score numerically' in prompt


def test_generation_prompt_contains_explicit_bucket_rules(tmp_path: Path):
    class FakeProvider:
        def __init__(self):
            self.prompt = ''
        def generate(self, prompt, **kwargs):
            self.prompt = prompt
            return {'text': json.dumps({'candidates': [candidate(1, f'c{i}') for i in range(4)]}, ensure_ascii=False), 'input_tokens': 1, 'output_tokens': 1, 'finish_reason': 'STOP'}
    provider = FakeProvider()
    service = ChampionService(tmp_path, {'stub_mode': False, 'provider': 'fake', 'model': 'fake', 'roles': {'candidate': 'candidate'}, 'retry': {'max_attempts': 1}}, llm_factory=lambda: provider)
    service._generate_bucket(1, [])
    assert 'Bucket 1: body, mind, or death' in provider.prompt
    assert 'title_my, hook_my, assumed_answer, mechanism, layers' in provider.prompt
    for text in ('Bucket 2: people controlling or manipulating each other', 'Bucket 3: the past determining the present', 'Bucket 5: other lives', 'Bucket 6: an unknown world or one rule changes'):
        assert text not in provider.prompt



    cards = [candidate(1, 'a'), candidate(2, 'b')]
    decisions = {role: [{'candidate_id': 'a', 'decision': 'pass', 'weakest_point': ''}, {'candidate_id': 'b', 'decision': 'reject', 'weakest_point': 'weak'}] for role in ('viewer_judge', 'editor_judge', 'skeptic_judge')}
    judged = judge_candidates(cards, decisions)
    assert [card['candidate_id'] for card in select_champions(judged)] == ['a']
    assert next(card for card in judged if card['candidate_id'] == 'b')['status'] == 'rejected'


def test_tie_break_prefers_editor_pass_and_fewer_rejects():
    cards = [candidate(1, 'a', 2, 1), candidate(1, 'b', 2, 0)]
    cards[0]['judge_votes'] = {'editor_judge': {'decision': 'pass'}}
    cards[1]['judge_votes'] = {'editor_judge': {'decision': 'reject'}}
    assert select_champions(cards)[0]['candidate_id'] == 'b'  # fewer rejects is the first tie-break


def test_stub_round_and_manual_choice(tmp_path: Path):
    service = ChampionService(tmp_path, {'stub_mode': True})
    result = service.run_round()
    assert result['shown']
    assert len(result['cards']) == 20
    chosen = service.choose(result['shown'][0]['candidate_id'])
    assert chosen['chosen_at']
    assert service.state()['last_choice']['candidate_id'] == chosen['candidate_id']


def test_stale_running_state_recovers(tmp_path: Path):
    from datetime import datetime, timedelta, timezone
    service = ChampionService(tmp_path, {'stub_mode': True})
    old = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
    service._save({'rounds': [], 'reserve': [], 'waiting': [], 'rejected': [], 'progress': {'state': 'generating', 'running': True, 'updated_at': old}})
    assert service.is_running() is False
    assert service.recover_stale() is True
    assert service.state()['progress']['running'] is False



    service = ChampionService(tmp_path, {'stub_mode': True})
    assert service.estimate()['generation_calls'] == 5
    assert service.state()['rounds'] == []


def test_live_response_shape_with_empty_source_ids_is_normalized(tmp_path: Path):
    raw = json.loads((Path(__file__).parents[1] / "diagnostics" / "bucket1_raw_response_before_fix.json").read_text(encoding="utf-8"))
    class FakeProvider:
        def generate(self, prompt, **kwargs):
            return {"text": json.dumps(raw, ensure_ascii=False), "input_tokens": 1, "output_tokens": 1, "finish_reason": "STOP"}
    config = {"stub_mode": False, "provider": "fake", "model": "fake", "roles": {"candidate": "candidate"}, "retry": {"max_attempts": 1}}
    service = ChampionService(tmp_path, config, llm_factory=lambda: FakeProvider())
    generated = service._generate_bucket(1, [{"source_video_id": "seed-1"}])
    assert len(generated) == 4
    assert generated[0]["source_seed_ids"] == ["seed-1"]
    assert generated[0]["hook_my"]
    assert 4 <= len(generated[0]["layers"]) <= 5


def test_live_path_wires_candidate_and_judge_calls(tmp_path: Path):
    class FakeProvider:
        def __init__(self):
            self.calls = []
        def generate(self, prompt, **kwargs):
            self.calls.append(kwargs)
            if kwargs.get('model') == 'candidate':
                bucket = int(prompt.split('bucket ', 1)[1].split('.', 1)[0])
                return {'text': json.dumps({'candidates': [candidate(bucket, f'generated-{bucket}-{i}') for i in range(4)]}, ensure_ascii=False), 'input_tokens': 1, 'output_tokens': 1, 'finish_reason': 'STOP'}
            cards = json.loads(prompt.split('Do not score numerically.\n', 1)[-1])
            return {'text': json.dumps({'judgments': [{'candidate_id': card['candidate_id'], 'decision': 'pass', 'weakest_point': ''} for card in cards]}, ensure_ascii=False), 'input_tokens': 1, 'output_tokens': 1, 'finish_reason': 'STOP'}
        def generate_vision(self, prompt, images, **kwargs):
            raise AssertionError('vision is not used')
    provider = FakeProvider()
    config = {'stub_mode': False, 'provider': 'fake', 'model': 'fake', 'roles': {'candidate': 'candidate', 'viewer_judge': 'viewer', 'editor_judge': 'editor', 'skeptic_judge': 'skeptic'}, 'retry': {'max_attempts': 1}}
    service = ChampionService(tmp_path, config, llm_factory=lambda: provider)
    generated = service._generate_bucket(1, [])
    judged = service._judge('viewer_judge', generated)
    assert len(generated) == 4
    assert len(judged) == 4
    assert any(call.get('model') == 'candidate' for call in provider.calls)
    assert any(call.get('model') == 'viewer' for call in provider.calls)


def test_reserve_keeps_original_votes_without_rejudging(tmp_path: Path, monkeypatch):
    service = ChampionService(tmp_path, {'stub_mode': True})
    original = candidate(1, 'reserved', 2, 0)
    original['judge_votes'] = {'viewer_judge': {'decision': 'pass', 'weakest_point': ''}, 'editor_judge': {'decision': 'pass', 'weakest_point': ''}}
    original['status'] = 'champion'
    service._save({'rounds': [], 'reserve': [{**original, 'non_selection_count': 0}], 'waiting': [], 'rejected': [], 'progress': {'state': 'idle', 'running': False}})
    calls = []
    monkeypatch.setattr(service, '_judge', lambda role, cards: calls.append(role) or [])
    result = service.run_round()
    reserved = next(card for card in result['cards'] if card['candidate_id'] == 'reserved')
    assert reserved['judge_votes'] == original['judge_votes']
    assert calls == ['viewer_judge', 'editor_judge', 'skeptic_judge']


def test_judge_route_failure_requires_two_of_two(tmp_path: Path, monkeypatch):
    service = ChampionService(tmp_path, {'stub_mode': True})
    calls = []
    def fail_skeptic(role, cards):
        calls.append(role)
        if role == 'skeptic_judge':
            raise RuntimeError('endpoint unavailable')
        return [{'candidate_id': card['candidate_id'], 'decision': 'pass', 'weakest_point': ''} for card in cards]
    monkeypatch.setattr(service, '_judge', fail_skeptic)
    result = service.run_round()
    assert result['judge_failures'][0]['role'] == 'skeptic_judge'
    assert result['shown']
    assert all(card['passes'] == 2 for card in result['shown'])
