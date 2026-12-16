"""Task 004: slim prompts (<=~90 words), exact costume/sleeve carry-over,
dedupe, beat-5 validator regression, per-entity checker verdicts."""
import json
import re
from pathlib import Path

import pytest

from app.flow_prompts import (
    _finalize_prompt,
    _validate_visibility,
    build_flow_prompts_for_job,
    validate_story_bible,
)
from app.story_bible import LOCKED_FLOW_HEADER, approve_visual_bible_for_job
from test_flow_prompts import _rows_from_request, _write_bible, make_job
from test_visual_bible import _decision, rich_bible

BEAT5_CONTENT = ("On a calm deep midnight navy expanse, three warm golden and soft mint green "
                 "glowing orbs arrange themselves neatly along a single sweeping curve of gentle "
                 "light, illustrating peaceful mental organization.")


def _real_bible():
    """The owner job's characters/props (sleep episode) for costume checks."""
    return {
        "style": {"palette": "deep blue and warm amber", "palette_mood": "deep blue night"},
        "characters": [
            {"id": "char_protagonist_sleeping",
             "appearance_en": "Simple stickman character with a very large round white head, thin curved closed sleeping eye lines, tiny peaceful resting mouth, three short black hair tufts on top, thin black stick arms, legs, and a small torso dressed in simple navy blue cotton sleepwear pajamas with muted white piping trim, white rounded mitten-shaped hands."},
            {"id": "char_protagonist_mind",
             "appearance_en": "Simple stickman character with a very large round white head, wide curious dot eyes side by side, small slightly smiling mouth, three short black hair tufts on top, thin black stick limbs and small torso wearing the same navy blue cotton pajama shirt, holding up plain white rounded mitten hands."},
        ],
        "props": [
            {"id": "prop_memory_orb", "name": "Glowing Memory Orb",
             "appearance_en": "A translucent crystalline spherical orb glowing with an inner core of warm golden light, containing miniature shifting abstract silhouettes of daytime memories."},
        ],
        "locations": [
            {"id": "loc_mindscape", "name": "Abstract Dream Mindscape",
             "setting_en": "A surreal mental landscape.", "layout_en": "Endless floating shelves in quiet indigo space.",
             "features_en": []},
        ],
        "scenes": [
            {"id": "scene_02", "location_id": "loc_mindscape", "features": [],
             "palette_mood": "Enchanting twilight purple and luminous golden amber"},
        ],
    }


def _prompt(bible, shot_type, content, **kw):
    decision = _validate_visibility(_decision(shot_type, content=content, **kw), {"beat": 1}, bible)
    return _finalize_prompt(decision, bible, {})


# --- criterion 1: six shot types are slim, complete, non-duplicated -------

def test_all_six_shot_samples_within_word_budget():
    bible = rich_bible()
    samples = {
        "wide": _prompt(bible, "wide", "He walks slowly.",
                        visible_character_ids=["traveller"], visible_prop_ids=["key"],
                        visible_location_feature_ids=["scene-001:0"]),
        "glimpse_pov": _prompt(bible, "glimpse_pov", "He stares.",
                               visible_character_ids=["traveller"]),
        "object_closeup": _prompt(bible, "object_closeup", "The key rests.",
                                  visible_prop_ids=["key"]),
        "hand_closeup": _prompt(bible, "hand_closeup", "A hand lifts it.",
                                visible_character_ids=["traveller"], visible_prop_ids=["key"]),
        "environment": _prompt(bible, "environment", "The street is quiet."),
        "metaphor": _prompt(bible, "metaphor", "An orb drifts."),
    }
    for shot_type, prompt in samples.items():
        assert len(prompt.split()) <= 90, f"{shot_type} is {len(prompt.split())} words: {prompt}"
        assert prompt.startswith(LOCKED_FLOW_HEADER)
    # Nothing stated twice.
    assert samples["wide"].count("small old brass key") == 1
    assert samples["wide"].count("red scarf") == 1
    assert samples["object_closeup"].count("small old brass key") == 1
    assert samples["hand_closeup"].count("small old brass key") == 1
    # Needed elements per shot.
    assert "red scarf" in samples["wide"] and "old street" in samples["wide"]
    assert "No text" in samples["wide"]
    assert "dot eyes side by side" in samples["glimpse_pov"]
    assert "No people, no hands." in samples["object_closeup"]
    assert "no realistic hands" in samples["hand_closeup"]
    assert "No people." in samples["environment"]
    assert "No real-world scene, no characters." in samples["metaphor"]
    assert "Simple and uncluttered" in samples["metaphor"]


def test_slim_locked_header():
    assert LOCKED_FLOW_HEADER == ("Clean digital storybook illustration, smooth shading, crisp edges, "
                                  "no brush strokes, no watercolor texture, 16:9. "
                                  "No text, no letters, no numbers, no watermark. Scene: ")
    assert len(LOCKED_FLOW_HEADER.split()) <= 24


# --- criterion 2: exact sleeve costume from the Visual Bible --------------

def test_hand_closeup_states_exact_sleeve_colour_and_garment():
    bible = _real_bible()
    prompt = _prompt(bible, "hand_closeup", "The hand hovers over the orb.",
                     scene_id="scene_02", location_id="loc_mindscape",
                     visible_character_ids=["char_protagonist_mind"], visible_prop_ids=["prop_memory_orb"])
    assert "navy blue pajama shirt sleeve" in prompt
    assert not re.search(r"\ba shirt sleeve\b", prompt)  # never the guessed bare sleeve
    assert len(prompt.split()) <= 90


def test_sleeve_skipped_when_content_already_states_exact_costume():
    bible = _real_bible()
    prompt = _prompt(bible, "hand_closeup",
                     "The navy blue pajama shirt sleeve reaches toward the orb.",
                     scene_id="scene_02", location_id="loc_mindscape",
                     visible_character_ids=["char_protagonist_mind"], visible_prop_ids=["prop_memory_orb"])
    assert prompt.count("navy blue pajama shirt sleeve") == 1


def test_hand_closeup_dedupes_prop_already_described_by_content():
    bible = _real_bible()
    prompt = _prompt(bible, "hand_closeup",
                     "A white mitten hand reaches to touch a translucent glowing memory orb that shimmers softly.",
                     scene_id="scene_02", location_id="loc_mindscape",
                     visible_character_ids=["char_protagonist_mind"], visible_prop_ids=["prop_memory_orb"])
    assert "crystalline spherical" not in prompt  # full design not injected a second time
    assert prompt.count("translucent") == 1


# --- criterion 3: beat 5 regression ----------------------------------------

def test_beat5_content_no_longer_flags_sleeping_character():
    bible = _real_bible()
    item = {"scene_id": "scene_02", "shot_type": "metaphor", "visible_character_ids": [],
            "visible_prop_ids": [], "visible_location_feature_ids": [],
            "prop_state_changes": [], "content": BEAT5_CONTENT}
    decision = _validate_visibility(dict(item), {"beat": 5}, bible, ambiguous_mode="collect")
    assert "_ambiguous_mentions" not in decision  # mood words (peaceful/calm/warm...) never match
    _validate_visibility(dict(item), {"beat": 5}, bible)  # strict mode: no raise either


class PerEntityCheckerAdapter:
    """Checker verdicts keyed by (beat, entity_id): character denied, prop confirmed."""

    def __init__(self):
        self.checker_calls = 0

    def generate(self, prompt, **kwargs):
        if "actually depict" in prompt:
            self.checker_calls += 1
            items = json.loads(prompt.split("ITEMS = ", 1)[1].split("\nReturn JSON", 1)[0])
            results = [{"beat": i["beat"], "entity_id": i["entity_id"],
                        "depicts": i["entity_id"] == "key"} for i in items]
            return {"text": json.dumps({"results": results})}
        plan = {
            1: ("environment", [], [], "A red glow surrounds the brass rails."),
            2: ("glimpse_pov", ["traveller"], [], "He pauses at the doorway."),
            3: ("wide", ["traveller"], [], "He crosses the square at noon."),
            4: ("metaphor", [], [], "A soft glow of recollection drifts in deep calm darkness."),
        }
        rows = _rows_from_request(prompt)
        prompts = []
        for row in rows:
            shot_type, chars, props, content = plan[row["beat"]]
            prompts.append({"beat": row["beat"], "scene_id": "scene-001", "shot_type": shot_type,
                            "visible_character_ids": chars, "visible_prop_ids": props,
                            "visible_location_feature_ids": [], "prop_state_changes": [], "content": content})
        return {"text": json.dumps({"prompts": prompts})}


def test_checker_verdicts_are_per_entity_on_same_beat(tmp_path: Path):
    folder = make_job(tmp_path, 4)
    _write_bible(folder, rich_bible())
    approve_visual_bible_for_job(folder)
    adapter = PerEntityCheckerAdapter()
    result = build_flow_prompts_for_job(folder, adapter=adapter, mode="live")
    assert adapter.checker_calls == 1
    entries = [e for b in result["batches"] for e in b["prompts"]]
    entry1 = next(e for e in entries if e["beat"] == 1)
    # Only the confirmed prop mention flags the beat — the denied character
    # mention from the same beat/content must not leak into the reason.
    assert entry1["status"] == "needs_review"
    assert entry1["reason"] == "beat 1 content mentions unselected prop key"
    assert "traveller" not in entry1["reason"]


# --- costume colour validation (Task 004 part B) ----------------------------

def test_visual_bible_validation_requires_costume_colour():
    bible = rich_bible()
    bible["characters"][0]["appearance_en"] = "A traveller with a scarf and straw hat."
    bible["characters"][0]["identifying_marker"] = ""
    with pytest.raises(ValueError, match="must state a colour"):
        validate_story_bible(bible)


def test_visual_bible_validation_accepts_coloured_costume():
    validate_story_bible(rich_bible())  # red scarf: no raise
