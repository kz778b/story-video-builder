"""Focused tests for the single unified stickman prompt system."""
import json

import pytest

from app.flow_prompts import _finalize_prompt, _style_header, _validate_visibility
from app.story_bible import (
    CHARACTER_STYLE_TEXT,
    LOCKED_FLOW_HEADER,
    SCENE_STYLE_TEXT,
    STYLE_ID,
    STYLE_VERSION,
    canonical_style_block,
    stickman_prompt_header,
)
from app.story_bible import _validate as validate_story_bible

LEGACY_BIBLE_STYLE = {"id": "A5", "palette": "warm period colours",
                      "lighting": "soft light", "background": "period street"}


def _bible():
    return {
        "story_summary": "A visual story.",
        "style": dict(LEGACY_BIBLE_STYLE),
        "characters": [{"id": "char-001", "appearance_en": "A round-headed explorer with a hat.",
                        "script_facts": "An explorer appears.", "design_choices": "A hat."}],
        "locations": [{"id": "loc-room", "name": "room", "features_en": ["a plain table"],
                       "script_facts": "A room.", "design_choices": "Plain."}],
        "scenes": [{"id": "scene-001", "order": 1, "location": "room", "location_id": "loc-room",
                    "character_ids": ["char-001"], "visual_event": "The explorer observes the room."}],
        "props": [{"id": "prop-key", "name": "key", "appearance_en": "A small brass key.",
                   "script_facts": "A key.", "design_choices": "Brass."}],
    }


# ---------------------------------------------------------------- headers

def test_character_header_uses_canonical_stickman_text():
    # Locked storybook header is identical for every shot type.
    assert stickman_prompt_header(True) == LOCKED_FLOW_HEADER
    assert stickman_prompt_header(True).startswith("Clean digital storybook illustration")
    assert "16:9:" in stickman_prompt_header(True)


def test_scene_header_omits_all_character_phrasing():
    # Superseded by the locked header: even no-character shots carry the
    # exact same header (the subject line, not the header, excludes people).
    assert stickman_prompt_header(False) == LOCKED_FLOW_HEADER


def test_headers_are_deterministic_and_keep_legacy_palette_wording():
    first = stickman_prompt_header(True, LEGACY_BIBLE_STYLE)
    second = stickman_prompt_header(True, LEGACY_BIBLE_STYLE)
    assert first == second == LOCKED_FLOW_HEADER
    assert stickman_prompt_header(False, LEGACY_BIBLE_STYLE) == first


def test_flow_style_header_is_scene_aware():
    bible = _bible()
    assert _style_header(bible, True) == LOCKED_FLOW_HEADER
    assert _style_header(bible, False) == LOCKED_FLOW_HEADER
    assert _style_header(bible) == LOCKED_FLOW_HEADER


# ------------------------------------------------------------- finalization

def _decision(shot_type, **overrides):
    decision = {"beat": 1, "scene_id": "scene-001", "shot_type": shot_type,
                "visible_character_ids": [], "visible_prop_ids": [],
                "visible_location_feature_ids": [], "prop_state_changes": [],
                "content": "A quiet moment in the room."}
    decision.update(overrides)
    return decision


def test_character_prompt_stickman_environment_and_object_prompts_not():
    bible = _bible()
    beat = {"beat": 1, "text": "The explorer observes the room."}
    char = _validate_visibility(_decision("character", visible_character_ids=["char-001"]), beat, bible)
    obj = _validate_visibility(_decision("object", visible_prop_ids=["prop-key"]), beat, bible)
    env = _validate_visibility(_decision("environment"), beat, bible)

    char_prompt = _finalize_prompt(char, bible, {})
    obj_prompt = _finalize_prompt(obj, bible, {})
    env_prompt = _finalize_prompt(env, bible, {})

    for prompt in (char_prompt, obj_prompt, env_prompt):
        assert prompt.startswith(LOCKED_FLOW_HEADER)
    assert "Seen from a distance" in char_prompt
    assert "round-headed explorer" in char_prompt
    assert "No people, no hands." in obj_prompt and "brass key" in obj_prompt
    assert "mitten" not in obj_prompt.lower()
    assert "No people." in env_prompt and "At a room" in env_prompt
    # No character details leak into the non-character prompts.
    assert "round-headed explorer" not in obj_prompt
    assert "round-headed explorer" not in env_prompt


# -------------------------------------------------------- backwards safety

def test_legacy_style_block_normalizes_to_one_canonical_block():
    block = canonical_style_block(LEGACY_BIBLE_STYLE)
    assert block["id"] == STYLE_ID
    assert block["palette"] == "warm period colours"  # kept wording
    assert canonical_style_block(None)["id"] == STYLE_ID
    assert canonical_style_block("A1")["id"] == STYLE_ID
    assert canonical_style_block({"id": 123})["id"] == STYLE_ID


def test_validate_accepts_legacy_bible_and_normalizes_style():
    bible = _bible()
    validate_story_bible(bible)  # must not raise on the legacy A5 block
    assert bible["style"]["id"] == STYLE_ID
    assert bible["style"]["palette"] == "warm period colours"


def test_validate_rejects_non_string_style_id():
    bible = _bible()
    bible["style"]["id"] = 42
    with pytest.raises(ValueError, match="must be a string"):
        validate_story_bible(bible)


def test_canonical_constants():
    assert STYLE_ID == "stickman"
    assert STYLE_VERSION == "locked-storybook-v1"
    bible = _bible()
    validate_story_bible(bible)
    assert json.loads(json.dumps(bible["style"]))["id"] == "stickman"
