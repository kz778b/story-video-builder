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


def test_candidate_validation_enforces_bucket_rules():
    for bucket in (1, 2, 3, 5, 6):
        validate_candidate(candidate(bucket), bucket)
    invalid_bucket_3 = candidate(3)
    invalid_bucket_3.pop('named_place_event', None)
    with pytest.raises(ValueError):
        validate_candidate(invalid_bucket_3, 3)


def test_judge_gate_and_fewer_champions():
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


def test_no_auto_regeneration_and_estimate(tmp_path: Path):
    service = ChampionService(tmp_path, {'stub_mode': True})
    assert service.estimate()['generation_calls'] == 5
    assert service.state()['rounds'] == []
