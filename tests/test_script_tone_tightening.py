from app.idea_engine.script_writer import SCRIPT_PROMPT, _counts, validate_script


def test_tone_prompt_contains_tightened_rules():
    lowered = SCRIPT_PROMPT.lower()
    for phrase in ("spoken register", "နော်", "5-12", "18 words", "science/history layer is required", "do not recycle scenes", "quiet question", "korean", "no citations"):
        assert phrase.lower() in lowered


def test_foreign_script_glitch_is_removed_without_model_call():
    cleaned, counts, warnings = validate_script("ခင်ဗျားက ဒီမြင်ကွင်းကို သိလား။ 안녕 ဒါပေမဲ့ ဆက်ကြည့်ပါ။")
    assert "안녕" not in cleaned
    assert any("ဖယ်ရှား" in warning for warning in warnings)
    assert counts["sentence_count"] == 2


def test_foreign_script_substantial_is_rejected():
    try:
        validate_script("안녕 안녕 안녕 안녕 안녕 안녕 ခင်ဗျား")
    except Exception as exc:
        assert "မြန်မာစာမဟုတ်" in str(exc)
    else:
        raise AssertionError("foreign script should be rejected")


def test_english_concept_name_is_allowed_and_stats_are_computed():
    counts = _counts("ခင်ဗျားက tea shop မှာ ထိုင်တယ်။ ဒါပေမဲ့ spotlight effect ကို သိလား။")
    assert counts["sentence_count"] == 2
    assert counts["average_words_per_sentence"] == 5.0
