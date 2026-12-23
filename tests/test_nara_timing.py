"""Offline tests for design A: Nara corrects beat times only.

No model, audio, network, or paid calls: alignment is tested with synthetic
character timestamps, and fallback with a job folder that has no model.
"""
import json

from app.nara_timing import align_boundaries, correct_beat_items

BEATS = [
    "နေ့ခင်းဘက် လက်ဖက်ရည်ဆိုင်မှာ ထိုင်နေတုန်းက တည်ငြိမ်နေတဲ့သင်ဟာ",
    "ည ၁၁ နာရီ အိပ်ရာထဲရောက်တဲ့အခါကျမှ ဘာဖြစ်လို့ ဖြစ်သွားရတာလဲ။",
    "ညဉ့်နက်လာတာနဲ့အမျှ အစီအစဉ်ကြီးတွေကို ချမှတ်မိကြတယ် နော်။",
]


def _recognised(slow_first_beat=False):
    # Recognised text with typical mistakes: ၁၁ heard as words, ညဉ့် misheard.
    heard = ("နေ့ခင်းဘက်လက်ဖက်ရည်ဆိုင်မှာထိုင်နေတုန်းကတည်ငြိမ်နေတဲ့သင်ဟာ"
             "ညဆယ့်တစ်နာရီအိပ်ရာထဲရောက်တဲ့အခါကျမှဘာဖြစ်လို့ဖြစ်သွားရတာလဲ"
             "ငြင်းနက်လာတာနဲ့အမျှအစီအစဉ်ကြီးတွေကိုချမှတ်မိကြတယ်နော်")
    first_len = len("နေ့ခင်းဘက်လက်ဖက်ရည်ဆိုင်မှာထိုင်နေတုန်းကတည်ငြိမ်နေတဲ့သင်ဟာ")
    chars = []
    for index, char in enumerate(heard):
        if slow_first_beat and index < first_len:
            when = 7.0 * index / first_len
        elif slow_first_beat:
            when = 7.0 + 13.0 * (index - first_len) / (len(heard) - first_len)
        else:
            when = 20.0 * index / len(heard)
        chars.append((char, when))
    return chars


def test_boundaries_move_to_real_speech_and_stay_monotonic():
    boundaries, ratio = align_boundaries(BEATS, _recognised(slow_first_beat=True), 20.0)
    assert ratio > 0.8
    assert boundaries[0] == 0.0
    assert boundaries[-1] == 20.0
    assert boundaries == sorted(boundaries)
    # Beat 2 starts when it is actually spoken (~7s), not at the estimate.
    assert 6.5 < boundaries[1] < 7.5
    assert len(boundaries) == len(BEATS) + 1


def test_low_match_raises_for_fallback():
    heard = [(char, index * 0.1) for index, char in enumerate("abcdefghij" * 5)]
    try:
        align_boundaries(BEATS, heard, 10.0)
    except ValueError:
        return
    raise AssertionError("expected alignment failure")


def test_missing_model_keeps_estimated_times_with_warning(tmp_path, monkeypatch):
    monkeypatch.setenv("NARA_MODEL_DIR", str(tmp_path / "no-model"))
    voice = tmp_path / "voice_job"
    voice.mkdir()
    (voice / "narration.wav").write_bytes(b"not real audio")
    items = [{"beat_text": text, "start": float(i * 4), "end": float(i * 4 + 4),
              "seconds": 4.0, "prompt": f"prompt {i}"}
             for i, text in enumerate(BEATS)]
    # Point the repo-root model lookup at an empty tree too.
    import app.nara_timing as nara_timing
    monkeypatch.setattr(nara_timing, "_model_dir", lambda folder: None)
    result, info = correct_beat_items(tmp_path, [dict(it) for it in items])
    assert info["source"] == "estimated"
    assert info["warning"]
    assert [(it["start"], it["end"]) for it in result] == \
        [(it["start"], it["end"]) for it in items]
    assert [it["prompt"] for it in result] == [it["prompt"] for it in items]


def test_cached_boundaries_apply_without_rerunning(tmp_path):
    voice = tmp_path / "voice_job"
    voice.mkdir()
    (voice / "narration.wav").write_bytes(b"x" * 100)
    items = [{"beat_text": text, "start": float(i * 4), "end": float(i * 4 + 4),
              "seconds": 4.0} for i, text in enumerate(BEATS)]
    from app.nara_timing import _cache_key
    key = _cache_key(tmp_path, BEATS)
    (voice / "nara_timing.json").write_text(json.dumps({
        "key": key, "source": "nara", "boundaries": [0.0, 7.0, 13.5, 20.0],
        "duration_seconds": 20.0, "elapsed_seconds": 1.2,
        "matched_ratio": 0.9, "warning": None}), encoding="utf-8")
    result, info = correct_beat_items(tmp_path, items)
    assert info["source"] == "nara"
    assert [(it["start"], it["end"], it["seconds"]) for it in result] == [
        (0.0, 7.0, 7.0), (7.0, 13.5, 6.5), (13.5, 20.0, 6.5)]
    assert [it["beat_text"] for it in result] == BEATS
