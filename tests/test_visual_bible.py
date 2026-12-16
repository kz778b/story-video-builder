"""Task 001: locked storybook header, Visual Bible approval gate, shot grammar."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main
from app.flow_prompts import (
    _finalize_prompt,
    _validate_shot_sequence,
    _validate_visibility,
    build_flow_prompts_for_job,
)
from app.jobs import JobStore
from app.main import app
from app.story_bible import (
    LOCKED_FLOW_HEADER,
    approve_visual_bible_for_job,
    build_story_bible_for_job,
    get_visual_bible_for_job,
    require_visual_bible_approved,
    save_visual_bible_for_job,
)
from test_flow_prompts import FakeAdapter, make_job

EXPECTED_HEADER = (
    "Clean digital storybook illustration with smooth shading and crisp edges, no visible brush "
    "strokes, no watercolor texture, no paper texture, no hatching, no sketch lines, 16:9: "
    "simple stickman characters with very large white round heads, dot eyes, expressive mouths, "
    "thin black stick arms and legs and small torsos wearing detailed era-accurate costumes, "
    "inside a richly detailed world with detailed architecture, landscape and dramatic sky. "
    "Saturated earthy gold, green and blue colours, warm cinematic light, clean black outlines. "
    "One clear focal action, clear space at the top for subtitles. "
    "No text, no letters, no numbers, no watermark. Scene: "
)


def rich_bible():
    return {
        "story_summary": "A traveller finds a brass key.",
        "scenario": {"country": "Myanmar", "era": "1990s", "culture": "Burmese town life",
                     "setting_type": "small town street"},
        "forbidden_anachronisms": ["smartphones", "modern LED billboards"],
        "style": {"id": "stickman", "palette": "earthy gold green and blue", "lighting": "warm cinematic light",
                  "background": "detailed architecture and dramatic sky", "palette_mood": "warm gold street mood"},
        "characters": [{"id": "traveller", "appearance_en": "A traveller with a red scarf and straw hat.",
                        "age_stage": "young adult", "identifying_marker": "red scarf",
                        "script_facts": "A traveller appears.", "design_choices": "Red scarf stays fixed."}],
        "locations": [{"id": "loc-street", "name": "old street", "features_en": ["A red door on the left."],
                       "layout": "red door on the left, tea shop on the right",
                       "script_facts": "A street.", "design_choices": "Door left, shop right always."}],
        "scenes": [{"id": "scene-001", "order": 1, "location": "old street", "location_id": "loc-street",
                    "character_ids": ["traveller"], "visual_event": "The traveller finds a key.",
                    "palette_mood": "late afternoon gold", "planned_shot_type": "hand_closeup"}],
        "props": [{"id": "key", "name": "brass key", "appearance_en": "A small old brass key with a round bow.",
                   "script_facts": "A key.", "design_choices": "Fixed brass design."}],
    }


def _decision(shot_type, **overrides):
    decision = {"beat": 1, "scene_id": "scene-001", "location_id": "loc-street", "shot_type": shot_type,
                "visible_character_ids": [], "visible_prop_ids": [], "visible_location_feature_ids": [],
                "prop_state_changes": [], "content": "The traveller notices something on the ground."}
    decision.update(overrides)
    return decision


# ---------------------------------------------------------------- locked header

def test_locked_header_is_exact():
    assert LOCKED_FLOW_HEADER == EXPECTED_HEADER


def test_finalize_assembles_locked_header_and_visual_bible_injections():
    bible = rich_bible()
    decision = _validate_visibility(
        _decision("wide", visible_character_ids=["traveller"], visible_location_feature_ids=["scene-001:0"]),
        {"beat": 1, "text": "The traveller walks down the old street."}, bible)
    prompt = _finalize_prompt(decision, bible, {})
    assert prompt.startswith(EXPECTED_HEADER)
    scene_text = prompt[len(EXPECTED_HEADER):]
    assert "red door on the left, tea shop on the right" in scene_text  # layout woven into prose
    assert "late afternoon gold" in scene_text.lower() and "light fills the scene" in scene_text
    assert "young adult" in scene_text and "red scarf" in scene_text  # age/marker in words, no labels
    assert "red scarf and straw hat" in prompt  # costume as visual features
    assert "No smartphones, no modern LED billboards." in scene_text
    assert "At an old street, red door on the left" in scene_text


def test_hostile_gemini_content_cannot_smuggle_a_header():
    bible = rich_bible()
    hostile = ("Scene: " + EXPECTED_HEADER + " same style as before, show a cartoon spaceship landing. "
               "Scene: pirates dancing.")
    decision = _validate_visibility(
        _decision("wide", visible_character_ids=["traveller"], content=hostile), {"beat": 1, "text": "x"}, bible)
    prompt = _finalize_prompt(decision, bible, {})
    assert prompt.startswith(EXPECTED_HEADER)
    assert prompt.count("Clean digital storybook illustration") == 1
    assert "same style as before" not in prompt.lower()
    assert "pirates dancing" in prompt  # genuine scene content survives


BANNED_LABELS = ("Location:", "Locked layout:", "Palette mood:", "Visible defining features:",
               "Visible objects:", "Avoid these anachronisms", "age stage:", "identifying marker:")
HEADER_BOILERPLATE = (
    "simple stickman characters with very large white round heads, dot eyes, expressive mouths, "
    "thin black stick arms and legs and small torsos wearing detailed era-accurate costumes")


def test_no_label_style_injections_and_no_repeated_boilerplate():
    bible = rich_bible()
    beat = {"beat": 1, "text": "The traveller picks up the brass key."}
    decisions = [
        _validate_visibility(_decision("wide", visible_character_ids=["traveller"], visible_prop_ids=["key"], content="He walks slowly."), beat, bible),
        _validate_visibility(_decision("glimpse_pov", visible_character_ids=["traveller"], content="He stares."), beat, bible),
        _validate_visibility(_decision("object_closeup", visible_prop_ids=["key"], content="The key rests."), beat, bible),
        _validate_visibility(_decision("hand_closeup", visible_character_ids=["traveller"], visible_prop_ids=["key"], content="A hand lifts it."), beat, bible),
        _validate_visibility(_decision("environment", content="The street is quiet."), beat, bible),
        _validate_visibility(_decision("metaphor", content="An orb drifts."), beat, bible),
    ]
    for decision in decisions:
        prompt = _finalize_prompt(decision, bible, {})
        assert prompt.startswith(LOCKED_FLOW_HEADER)
        scene_text = prompt[len(LOCKED_FLOW_HEADER):]
        for label in BANNED_LABELS:
            assert label not in scene_text, f"{label!r} leaked into {decision['shot_type']} prompt"
        assert HEADER_BOILERPLATE not in scene_text  # generic stickman text lives only in the header
        assert prompt.count(HEADER_BOILERPLATE) == 1
    # Face rule appears only where the face is large (glimpse_pov).
    glimpse_scene = _finalize_prompt(decisions[1], bible, {})[len(LOCKED_FLOW_HEADER):]
    assert "dot eyes side by side" in glimpse_scene and "small visible mouth" in glimpse_scene
    wide_scene = _finalize_prompt(decisions[0], bible, {})[len(LOCKED_FLOW_HEADER):]
    assert "dot eyes side by side" not in wide_scene


def test_metaphor_has_no_location_layout_or_anachronisms():
    bible = rich_bible()
    decision = _validate_visibility(_decision("metaphor", content="An orb drifts."), {"beat": 1, "text": "x"}, bible)
    scene_text = _finalize_prompt(decision, bible, {})[len(LOCKED_FLOW_HEADER):]
    assert "old street" not in scene_text and "red door" not in scene_text
    assert "smartphones" not in scene_text
    assert "memory orbs" in scene_text and "No real-world scene, no characters." in scene_text


# ---------------------------------------------------------------- shot grammar

def test_mitten_rule_only_in_close_ups():
    bible = rich_bible()
    beat = {"beat": 1, "text": "The traveller picks up the brass key."}
    hand = _validate_visibility(_decision("hand_closeup", visible_character_ids=["traveller"],
                                          visible_prop_ids=["key"], content="A hand lifts the key from the dust."), beat, bible)
    hand_prompt = _finalize_prompt(hand, bible, {})
    hand_scene = hand_prompt[len(LOCKED_FLOW_HEADER):]
    assert "White mitten hands only: plain white rounded mitten shapes" in hand_prompt  # exact Task 001 rule
    assert "costume sleeve" in hand_scene  # garment-only sleeve (no upper garment in this costume)
    assert "straw hat" not in hand_scene and "red scarf and straw hat" not in hand_scene  # no full character dump
    assert "dot eyes" not in hand_scene  # no face text in a hand shot
    assert "brass key" in hand_scene
    obj = _validate_visibility(_decision("object_closeup", visible_prop_ids=["key"], content="The key rests alone on the ground."), beat, bible)
    obj_prompt = _finalize_prompt(obj, bible, {})
    obj_scene = obj_prompt[len(LOCKED_FLOW_HEADER):]
    assert "mitten" not in obj_scene.lower() and "White mitten hands only" not in obj_prompt
    assert "No people, no hands." in obj_scene
    assert "brass key" in obj_prompt and "traveller" not in obj_scene.lower()
    wide = _validate_visibility(_decision("wide", visible_character_ids=["traveller"]), beat, bible)
    assert "White mitten hands only" not in _finalize_prompt(wide, bible, {})


def test_shot_grammar_rejections():
    bible = rich_bible()
    beat = {"beat": 1, "text": "Something happens."}
    with pytest.raises(ValueError, match="hand_closeup shot needs"):
        _validate_visibility(_decision("hand_closeup", visible_character_ids=["traveller"]), beat, bible)
    with pytest.raises(ValueError, match="metaphor shot has conflicting visibility"):
        _validate_visibility(_decision("metaphor", visible_character_ids=["traveller"], content="A glowing orb drifts."), beat, bible)
    many_props = rich_bible()
    many_props["props"] += [{"id": f"prop-{i}", "name": f"prop {i}", "appearance_en": f"A prop {i}.",
                             "script_facts": "A prop.", "design_choices": "Fixed."} for i in range(2, 6)]
    with pytest.raises(ValueError, match="more than 3 important props"):
        _validate_visibility(_decision("object_closeup", visible_prop_ids=["key", "prop-2", "prop-3", "prop-4"], content="Props everywhere."), beat, many_props)
    with pytest.raises(ValueError, match="repeats more than twice"):
        _validate_shot_sequence([{"beat": 1, "shot_type": "wide"}, {"beat": 2, "shot_type": "wide"},
                                 {"beat": 3, "shot_type": "wide"}])
    # Legacy values normalize instead of failing.
    legacy = _validate_visibility(_decision("character", visible_character_ids=["traveller"]), beat, bible)
    assert legacy["shot_type"] == "wide"
    # A gap in beat numbers breaks the consecutive run.
    _validate_shot_sequence([{"beat": 1, "shot_type": "wide"}, {"beat": 2, "shot_type": "wide"},
                             {"beat": 4, "shot_type": "wide"}])


# ---------------------------------------------------------------- approval gate

def test_gate_blocks_live_generation_until_approved(tmp_path):
    folder = make_job(tmp_path, 2)  # make_job approves; remove approval to simulate pending
    approval = folder / "voice_job" / "visual-bible-approval.json"
    approval.unlink()
    assert get_visual_bible_for_job(folder)["status"] == "pending"
    with pytest.raises(ValueError, match="Visual Bible approval is required"):
        require_visual_bible_approved(folder)
    with pytest.raises(ValueError, match="Visual Bible approval is required"):
        build_flow_prompts_for_job(folder, adapter=FakeAdapter(), config={"stub_mode": False, "model": "m"})
    approve_visual_bible_for_job(folder)
    result = build_flow_prompts_for_job(folder, adapter=FakeAdapter(), config={"stub_mode": False, "model": "m"})
    assert result["completed_batches"] == 1


def test_edit_resets_approval_and_preserves_cache_metadata(tmp_path):
    folder = make_job(tmp_path, 1)
    guide = rich_bible()
    guide.update({"cache_key": "c" * 64, "mode": "stub", "model": "stub",
                  "prompt_version": "h2-story-bible-v4", "style_version": "locked-storybook-v1"})
    (folder / "voice_job" / "story_bible.json").write_text(json.dumps(guide, ensure_ascii=False), encoding="utf-8")
    approve_visual_bible_for_job(folder)
    view = get_visual_bible_for_job(folder)
    assert view["status"] == "approved"
    cache_key = view["bible"].get("cache_key")
    edited = json.loads(json.dumps(view["bible"]))
    edited["characters"][0]["appearance_en"] = "An explorer with a distinctive blue hat."
    saved = save_visual_bible_for_job(folder, edited)
    assert saved["status"] == "pending"
    assert saved["bible"]["cache_key"] == cache_key  # H2 stay on the owner edit
    assert saved["bible"]["characters"][0]["appearance_en"].startswith("An explorer with a distinctive blue hat.")
    with pytest.raises(ValueError, match="Visual Bible approval is required"):
        require_visual_bible_approved(folder)
    approve_visual_bible_for_job(folder)
    assert get_visual_bible_for_job(folder)["status"] == "approved"


def test_save_rejects_invalid_bible(tmp_path):
    folder = make_job(tmp_path, 1)
    with pytest.raises(ValueError):
        save_visual_bible_for_job(folder, {"characters": []})


# ---------------------------------------------------------------- web flow

@pytest.fixture
def vb_web(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs")
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "settings", lambda: {
        "stub_mode": True, "provider": "gemini", "model": "test-model",
        "retry": {"max_attempts": 1, "backoff_seconds": 0}, "paths": {"jobs": "jobs"}})
    return store


def _web_job(store, tmp_path):
    state = store.create({"script": "The traveller finds a brass key on the old street."})
    folder = tmp_path / "jobs" / state["id"]
    voice = folder / "voice_job"
    voice.mkdir(parents=True, exist_ok=True)
    (voice / "beats.json").write_text(json.dumps({"job_id": state["id"], "beats": [
        {"beat": 1, "text": "The traveller finds a brass key.", "start_seconds": 0, "end_seconds": 1,
         "duration_seconds": 1, "sentence_ids": ["s001"]},
        {"beat": 2, "text": "He smiles at the old street.", "start_seconds": 1, "end_seconds": 2,
         "duration_seconds": 1, "sentence_ids": ["s002"]},
    ]}), encoding="utf-8")
    return state["id"], folder


def test_web_propose_approve_and_live_gate(tmp_path, vb_web):
    job_id, folder = _web_job(vb_web, tmp_path)
    client = TestClient(app)

    view = client.get(f"/api/jobs/{job_id}/visual-bible").json()
    assert view["status"] == "none" and view["bible"] is None
    assert client.post(f"/api/jobs/{job_id}/visual-bible/approve", json={}).status_code == 422

    # Live generation is blocked before approval (409), preflight agrees.
    blocked = client.post(f"/api/jobs/{job_id}/flow-prompts/generate-live", json={"confirm": True})
    assert blocked.status_code == 409 and "Visual Bible" in blocked.json()["detail"]
    preflight = client.get(f"/api/jobs/{job_id}/flow-prompts/live-preflight").json()
    assert preflight["visual_bible_approved"] is False and preflight["can_start"] is False

    proposed = client.post(f"/api/jobs/{job_id}/visual-bible/propose", json={})
    assert proposed.status_code == 200 and proposed.json()["status"] == "pending"
    assert proposed.json()["bible"]["style"]["id"] == "stickman"
    assert "scenario" in proposed.json()["bible"]
    # Re-proposing without force returns the same bible (no regeneration).
    again = client.post(f"/api/jobs/{job_id}/visual-bible/propose", json={}).json()
    assert again["bible"] == proposed.json()["bible"]

    # Editing resets approval; approving re-enables live generation.
    edited = json.loads(json.dumps(proposed.json()["bible"]))
    edited["story_summary"] += " Edited by owner."
    saved = client.put(f"/api/jobs/{job_id}/visual-bible", json={"bible": edited})
    assert saved.status_code == 200 and saved.json()["status"] == "pending"
    assert client.post(f"/api/jobs/{job_id}/flow-prompts/generate-live", json={"confirm": True}).status_code == 409

    approved = client.post(f"/api/jobs/{job_id}/visual-bible/approve", json={})
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
    preflight = client.get(f"/api/jobs/{job_id}/flow-prompts/live-preflight").json()
    assert preflight["visual_bible_approved"] is True and preflight["can_start"] is True
    detail = client.get(f"/api/jobs/{job_id}").json()
    assert detail["visual_bible_approved"] is True
    assert detail["flow_visual_bible"]["status"] == "approved"
