"""Task 003: validator false-positive fixes, batched ambiguous check,
metaphor guardrails."""
import json
from pathlib import Path

import pytest

from app.flow_prompts import (_content_direction, _finalize_prompt,
                              _validate_visibility, build_flow_prompts_for_job)
from app.story_bible import approve_visual_bible_for_job
from tests.test_flow_prompts import _rows_from_request, _write_bible, make_job
from tests.test_visual_bible import rich_bible


def _sleep_bible():
    return {
        "style": {"palette": "deep blue and warm amber", "palette_mood": "calm night"},
        "characters": [
            {"id": "char_viewer", "appearance_en": "A curious traveller wrapped in a woven blanket, watching over a sleeping town below."},
            {"id": "char_sister", "appearance_en": "A cheerful girl with twin braids and a yellow ribbon in her hair."},
        ],
        "props": [
            {"id": "prop_memory_orb", "name": "memory orb",
             "appearance_en": "A swirling crystal sphere that stores a frozen moment inside it."},
        ],
        "locations": [
            {"id": "loc_hill", "name": "Hill",
             "setting_en": "A grassy hill above a quiet town at night.",
             "layout_en": "Open grass with the town roofs far below.",
             "features_en": [{"id": "loc_hill:0", "label": "town roofs below"}]},
        ],
        "scenes": [
            {"id": "scene-001", "location_id": "loc_hill", "features": ["loc_hill:0"],
             "palette_mood": "deep blue night"},
        ],
    }


def _history_bible(palette="warm gold and deep red"):
    return {
        "style": {"palette": palette, "palette_mood": "sunlit palace"},
        "characters": [
            {"id": "char_queen", "appearance_en": "A poised queen with a pearl comb and a violet sash."},
            {"id": "char_king", "appearance_en": "A stern king with a grey beard and an embroidered robe."},
        ],
        "props": [
            {"id": "prop_crown", "name": "golden crown",
             "appearance_en": "A heavy crown set with nine rubies and a tall gold band."},
        ],
        "locations": [
            {"id": "loc_palace", "name": "Palace",
             "setting_en": "A marble palace hall in warm daylight.",
             "layout_en": "Long hall with columns and a raised throne dais.",
             "features_en": [{"id": "loc_palace:0", "label": "marble columns"}]},
        ],
        "scenes": [
            {"id": "scene-001", "location_id": "loc_palace", "features": ["loc_palace:0"],
             "palette_mood": "warm gold daylight"},
        ],
    }


def _decision(shot_type, character_ids, prop_ids, content):
    return {"scene_id": "scene-001", "shot_type": shot_type,
            "visible_character_ids": character_ids, "visible_prop_ids": prop_ids,
            "visible_location_feature_ids": [], "prop_state_changes": [], "content": content}


# --- criterion 1: generic words alone never flag -------------------------

def test_sleep_topic_generic_memory_light_words_do_not_flag():
    bible = _sleep_bible()
    item = _decision("metaphor", [], [],
                     "A gentle light of memory drifts through deep calm darkness.")
    decision = _validate_visibility(item, {"beat": 1}, bible, ambiguous_mode="collect")
    assert "_ambiguous_mentions" not in decision
    # also clean under the strict default mode
    _validate_visibility(dict(item), {"beat": 1}, bible)


def test_sleep_topic_viewer_light_words_do_not_flag_unselected_character():
    bible = _sleep_bible()
    item = _decision("wide", ["char_sister"], [],
                     "The viewer watches the soft light and remembers the day.")
    decision = _validate_visibility(item, {"beat": 2}, bible, ambiguous_mode="collect")
    assert "_ambiguous_mentions" not in decision


def test_history_topic_golden_light_without_crown_does_not_flag():
    bible = _history_bible()
    item = _decision("wide", ["char_queen"], [],
                     "Golden light spills over the palace hall beneath the old hanging banners.")
    decision = _validate_visibility(item, {"beat": 1}, bible, ambiguous_mode="collect")
    assert "_ambiguous_mentions" not in decision


# --- criterion 2: genuine descriptions still rejected --------------------

def test_genuinely_described_unselected_prop_is_rejected():
    bible = _sleep_bible()
    item = _decision("wide", ["char_viewer"], [],
                     "A swirling crystal sphere glows before him.")
    with pytest.raises(ValueError, match="mentions unselected prop prop_memory_orb"):
        _validate_visibility(item, {"beat": 1}, bible)


def test_genuinely_described_unselected_character_is_rejected():
    bible = _sleep_bible()
    item = _decision("wide", ["char_sister"], [],
                     "A curious traveller wrapped in a woven blanket watches below.")
    with pytest.raises(ValueError, match="mentions unselected character char_viewer"):
        _validate_visibility(item, {"beat": 1}, bible)


def test_history_genuinely_described_crown_and_king_are_rejected():
    bible = _history_bible()
    with pytest.raises(ValueError, match="mentions unselected prop prop_crown"):
        _validate_visibility(
            _decision("wide", ["char_queen"], [],
                      "She passes the heavy crown set with nine rubies on the cushion."),
            {"beat": 1}, bible)
    with pytest.raises(ValueError, match="mentions unselected character char_king"):
        _validate_visibility(
            _decision("wide", ["char_queen"], [],
                      "A stern king in an embroidered robe watches from the doorway."),
            {"beat": 2}, bible)


# --- criterion 3: ambiguous beats go to one batched Gemini check ----------

_PLAN = {
    1: ("wide", ["traveller"], [], "Brass hinges gleam on the arched doorway."),
    2: ("glimpse_pov", ["traveller"], ["key"], "The traveller raises the key toward the lock."),
    3: ("wide", ["traveller"], [], "The traveller crosses the market square at noon."),
    4: ("metaphor", [], [], "A soft glow of recollection drifts in deep calm darkness."),
}


class AmbiguousAdapter:
    """Fake batch adapter + checker. `depicts=False` = checker denies."""

    def __init__(self, depicts=True, checker_text=None, plan=None):
        self.depicts = depicts
        self.checker_text = checker_text
        self.plan = plan or _PLAN
        self.flow_calls = 0
        self.checker_calls = 0
        self.checker_items = 0

    def generate(self, prompt, **kwargs):
        if "actually depict" in prompt:
            self.checker_calls += 1
            items = json.loads(prompt.split("ITEMS = ", 1)[1].split("\nReturn JSON", 1)[0])
            self.checker_items += len(items)
            if self.checker_text is not None:
                return {"text": self.checker_text}
            return {"text": json.dumps({"results": [
                {"beat": item["beat"], "depicts": self.depicts} for item in items]})}
        self.flow_calls += 1
        rows = _rows_from_request(prompt)
        prompts = []
        for row in rows:
            shot_type, character_ids, prop_ids, content = self.plan[row["beat"]]
            prompts.append({"beat": row["beat"], "scene_id": "scene-001",
                            "shot_type": shot_type, "visible_character_ids": character_ids,
                            "visible_prop_ids": prop_ids, "visible_location_feature_ids": [],
                            "prop_state_changes": [], "content": content})
        return {"text": json.dumps({"prompts": prompts})}


def _build(tmp_path, adapter):
    folder = make_job(tmp_path, 4)
    _write_bible(folder, rich_bible())
    approve_visual_bible_for_job(folder)
    return build_flow_prompts_for_job(folder, adapter=adapter, mode="live")


def _entry(result, beat):
    entries = [entry for batch in result["batches"] for entry in batch["prompts"]]
    return next(entry for entry in entries if entry["beat"] == beat)


def test_ambiguous_beat_denied_by_checker_passes_with_one_checker_call(tmp_path: Path):
    adapter = AmbiguousAdapter(depicts=False)
    result = _build(tmp_path, adapter)
    assert adapter.checker_calls == 1
    assert adapter.checker_items == 1
    assert _entry(result, 1).get("status") != "needs_review"


def test_ambiguous_beat_confirmed_by_checker_is_flagged_not_fatal(tmp_path: Path):
    adapter = AmbiguousAdapter(depicts=True)
    result = _build(tmp_path, adapter)  # generation completes
    assert adapter.checker_calls == 1
    entry = _entry(result, 1)
    assert entry["status"] == "needs_review"
    assert entry["reason"] == "beat 1 content mentions unselected prop key"


def test_checker_failure_falls_back_to_flagging_and_completes(tmp_path: Path):
    adapter = AmbiguousAdapter(checker_text="this is not json")
    result = _build(tmp_path, adapter)
    assert adapter.checker_calls == 1
    entry = _entry(result, 1)
    assert entry["status"] == "needs_review"
    # Unverified fallback is worded distinctly from a confirmed mention.
    assert entry["reason"].startswith("beat 1 content mentions unselected prop key")
    assert "checker could not verify" in entry["reason"]


def test_two_ambiguous_beats_share_one_checker_call(tmp_path: Path):
    plan = dict(_PLAN)
    plan[3] = ("wide", ["traveller"], [], "Brass dust sparkles in the sunlight.")
    adapter = AmbiguousAdapter(depicts=False, plan=plan)
    result = _build(tmp_path, adapter)
    assert adapter.checker_calls == 1
    assert adapter.checker_items == 2
    assert _entry(result, 3).get("status") != "needs_review"


# --- criterion 4: metaphor guardrails -------------------------------------

def test_metaphor_banned_cosmic_neon_wording_is_rejected():
    bible = _history_bible()
    item = _decision("metaphor", [], [],
                     "A vast cosmic nebula blooms, magenta and cyan, intricate neural pathways like a galaxy.")
    with pytest.raises(ValueError, match="banned style wording"):
        _validate_visibility(item, {"beat": 1}, bible)


def test_clean_metaphor_passes_and_gets_simplicity_sentence():
    bible = _sleep_bible()
    item = _decision("metaphor", [], [],
                     "A gentle light of memory drifts through deep calm darkness.")
    decision = _validate_visibility(item, {"beat": 1}, bible)
    prompt = _finalize_prompt(decision, bible, {})
    assert "Simple and uncluttered, only a few glowing elements on a deep calm background." in prompt
    for banned in ("cosmic", "nebula", "photorealistic", "neural", "magenta", "cyan"):
        assert banned not in prompt.lower()


def test_metaphor_palette_exception_allows_palette_colours():
    bible = _history_bible(palette="magenta festival ribbons and warm gold")
    item = _decision("metaphor", [], [],
                     "Magenta ribbons drift like soft petals over the square.")
    _validate_visibility(item, {"beat": 1}, bible)  # no raise


def test_content_direction_includes_metaphor_guardrail():
    text = _content_direction()
    assert "nebula" in text
    assert "thought bubble" in text
    assert "photorealistic" in text
