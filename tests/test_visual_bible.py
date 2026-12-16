"""Task 001/005: locked header, automatic Visual Bible (no approval gate), shot grammar."""
import json
import time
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
    "Clean digital storybook illustration, smooth shading, crisp edges, no brush strokes, "
    "no watercolor texture, 16:9. No text, no letters, no numbers, no watermark. Scene: "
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
    assert "straw hat" not in scene_text  # slim short form: accessory colour kept, hat detail dropped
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
        assert HEADER_BOILERPLATE not in prompt  # old long header boilerplate is gone entirely (Task 004)
    # Face rule appears only where the face is large (glimpse_pov).
    glimpse_scene = _finalize_prompt(decisions[1], bible, {})[len(LOCKED_FLOW_HEADER):]
    assert "dot eyes side by side" in glimpse_scene and "small mouth" in glimpse_scene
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
    assert "White mitten hand on a thin black stick arm; no skin tone, no realistic hands." in hand_prompt  # short Task 004 clause
    assert "costume sleeve" in hand_scene  # garment-only sleeve (no upper garment in this costume)
    assert "straw hat" not in hand_scene and "red scarf and straw hat" not in hand_scene  # no full character dump
    assert "dot eyes" not in hand_scene  # no face text in a hand shot
    assert "brass key" in hand_scene
    obj = _validate_visibility(_decision("object_closeup", visible_prop_ids=["key"], content="The key rests alone on the ground."), beat, bible)
    obj_prompt = _finalize_prompt(obj, bible, {})
    obj_scene = obj_prompt[len(LOCKED_FLOW_HEADER):]
    assert "mitten" not in obj_scene.lower() and "no realistic hands" not in obj_prompt
    assert "No people, no hands." in obj_scene
    assert "brass key" in obj_prompt and "traveller" not in obj_scene.lower()
    wide = _validate_visibility(_decision("wide", visible_character_ids=["traveller"]), beat, bible)
    assert "no realistic hands" not in _finalize_prompt(wide, bible, {})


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

def test_generation_not_blocked_by_unapproved_bible(tmp_path):
    # Task 005: the approval gate is gone — an unapproved (pending) bible
    # generates exactly like an approved one.
    folder = make_job(tmp_path, 2)  # make_job approves; remove approval to simulate pending
    approval = folder / "voice_job" / "visual-bible-approval.json"
    approval.unlink()
    assert get_visual_bible_for_job(folder)["status"] == "pending"
    result = build_flow_prompts_for_job(folder, adapter=FakeAdapter(), config={"stub_mode": False, "model": "m"})
    assert result["completed_batches"] == 1
    # Generation does not need (or create) an approval sidecar.
    assert get_visual_bible_for_job(folder)["status"] == "pending"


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
    state = store.create({"script": "The traveller finds a brass key. He smiles at the old street."})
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


class _AutoBibleFake:
    """Live fake: H2 bible JSON when asked for the bible, beat prompts otherwise."""

    def generate(self, *args, **kwargs):
        prompt = kwargs.get("prompt") or next(a for a in reversed(args) if isinstance(a, str))
        if "story_summary" in prompt:
            return {"text": json.dumps(rich_bible())}
        rows = json.loads(prompt.split("BEATS = ", 1)[1].splitlines()[0])
        prompts = [{"beat": row["beat"], "scene_id": "scene-001",
                    "shot_type": "wide" if row["beat"] % 2 else "glimpse_pov",
                    "visible_character_ids": ["traveller"], "visible_prop_ids": [],
                    "visible_location_feature_ids": ["scene-001:0"], "prop_state_changes": [],
                    "content": f"Scene {row['beat']} unfolds."} for row in rows]
        return {"text": json.dumps({"prompts": prompts})}


def test_web_generate_live_auto_bible_no_gate(tmp_path, vb_web, monkeypatch):
    # Task 005: no bible + no approval must not block live generation; the
    # bible is generated automatically inside the same confirmed run.
    monkeypatch.setattr(main, "_make_live_adapter", lambda folder, config: _AutoBibleFake())
    job_id, folder = _web_job(vb_web, tmp_path)
    assert not (folder / "voice_job" / "story_bible.json").exists()
    client = TestClient(app)

    view = client.get(f"/api/jobs/{job_id}/visual-bible").json()
    assert view["status"] == "none" and view["bible"] is None
    assert client.post(f"/api/jobs/{job_id}/visual-bible/approve", json={}).status_code == 422

    preflight = client.get(f"/api/jobs/{job_id}/flow-prompts/live-preflight").json()
    assert preflight["visual_bible_approved"] is False and preflight["can_start"] is True

    started = client.post(f"/api/jobs/{job_id}/flow-prompts/generate-live", json={"confirm": True})
    assert started.status_code == 202  # never 409 for a missing/unapproved bible

    deadline = time.time() + 10
    detail = {}
    while time.time() < deadline:
        detail = client.get(f"/api/jobs/{job_id}").json()
        if (detail.get("flow_prompts") or {}).get("draft_ready"):
            break
        time.sleep(0.05)
    assert (detail.get("flow_prompts") or {}).get("draft_ready") is True
    assert len(detail["flow_prompts"]["entries"]) == 2
    # The bible was auto-generated in the same run and stays unapproved —
    # yet prompts were still produced.
    assert (folder / "voice_job" / "story_bible.json").is_file()
    view = client.get(f"/api/jobs/{job_id}/visual-bible").json()
    assert view["status"] == "pending" and view["bible"]["style"]["id"] == "stickman"
    # Backend propose/approve endpoints remain for debugging (UI removed).
    approved = client.post(f"/api/jobs/{job_id}/visual-bible/approve", json={})
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
