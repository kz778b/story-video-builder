"""Standalone, resumable Google Flow still-image prompt batches.

H1b remains the owner of beat text/order/timing and H2 remains the owner of the
visual story bible. This module only turns validated inputs into still-image
prompt artifacts; it does not create images or animation plans.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from .beats import TOLERANCE
from .jobs import read_json, write_json
from .llm import LLM
from .story_bible import LOCKED_FLOW_HEADER
from .story_bible import PROMPT_VERSION as STORY_BIBLE_PROMPT_VERSION
from .story_bible import COSTUME_COLOUR_WORDS, STYLE_ID, STYLE_VERSION, canonical_style_block, get_visual_bible_for_job
from .story_bible import build_story_bible_for_job
from .story_bible import _validate as validate_story_bible
from .settings import settings

PROMPT_VERSION = "h3-flow-prompts-v8"

# Locked shot grammar (owner-approved 2026-12-15). Legacy decision values
# from older artifacts map onto the new types instead of failing.
SHOT_TYPES = frozenset({"wide", "glimpse_pov", "object_closeup", "hand_closeup", "environment", "metaphor"})
LEGACY_SHOT_TYPES = {"character": "wide", "object": "object_closeup"}
MAX_PROPS_PER_SHOT = 3
MITTEN_HAND_RULE = "White mitten hand on a thin black stick arm; no skin tone, no realistic hands."

# Pre-Task-004 long header, stripped from Gemini content if it echoes the
# old wording back (backwards-safe impostor cleanup).
_LEGACY_LOCKED_HEADER = (
    "Clean digital storybook illustration with smooth shading and crisp edges, no visible brush "
    "strokes, no watercolor texture, no paper texture, no hatching, no sketch lines, 16:9: "
    "simple stickman characters with very large white round heads, dot eyes, expressive mouths, "
    "thin black stick arms and legs and small torsos wearing detailed era-accurate costumes, "
    "inside a richly detailed world with detailed architecture, landscape and dramatic sky. "
    "Saturated earthy gold, green and blue colours, warm cinematic light, clean black outlines. "
    "One clear focal action, clear space at the top for subtitles. "
    "No text, no letters, no numbers, no watermark. Scene: "
)
BATCH_SIZE = 20
OUTPUT_NAME = "flow_prompts.json"

FLOW_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["prompts"],
    "properties": {
        "prompts": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["beat", "scene_id", "shot_type", "visible_character_ids", "visible_prop_ids", "visible_location_feature_ids", "prop_state_changes", "content"],
                "properties": {
                    "beat": {"type": "integer"},
                    "scene_id": {"type": "string"},
                    "shot_type": {"type": "string", "enum": ["wide", "glimpse_pov", "object_closeup", "hand_closeup", "environment", "metaphor"]},
                    "visible_character_ids": {"type": "array", "items": {"type": "string"}},
                    "visible_prop_ids": {"type": "array", "items": {"type": "string"}},
                    "visible_location_feature_ids": {"type": "array", "items": {"type": "string"}},
                    "prop_state_changes": {"type": "array", "items": {"type": "object", "required": ["prop_id", "properties"], "properties": {"prop_id": {"type": "string"}, "properties": {"type": "array", "items": {"type": "object", "required": ["name", "value"], "properties": {"name": {"type": "string"}, "value": {"type": "string"}}}}}}},
                    "content": {"type": "string"},
                },
            },
        },
    },
}


def _read(path: Path, label: str) -> Any:
    try:
        return read_json(path)
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"{label} is missing or invalid") from exc


def _compact(value: str) -> str:
    return "".join(value.split())


def _input(folder: Path) -> tuple[str, list[str], dict[str, Any], dict[str, Any], dict[str, Any]]:
    job = _read(folder / "job.json", "job.json")
    if not isinstance(job, dict) or not isinstance(job.get("id"), str):
        raise ValueError("job.json has no valid job id")
    inputs = job.get("input")
    if not isinstance(inputs, dict):
        raise ValueError("job.json input is missing")
    script = inputs.get("script")
    genres = inputs.get("genres")
    if not isinstance(script, str) or not script.strip():
        raise ValueError("job script must not be blank")
    if genres is None or genres == []:
        genres = []  # script-only jobs: genre is inferred in H2, never blocking H3
    elif isinstance(genres, list) and genres and all(isinstance(item, str) and item.strip() for item in genres):
        genres = [item.strip() for item in genres]
    else:
        raise ValueError("job genres must be a list of non-blank strings when supplied")

    beats = _read(folder / "voice_job" / "beats.json", "voice_job/beats.json")
    bible = _read(folder / "voice_job" / "story_bible.json", "voice_job/story_bible.json")
    if not isinstance(beats, dict) or not isinstance(bible, dict):
        raise ValueError("beats.json and story_bible.json must be JSON objects")
    if "locations" not in bible:
        raise ValueError("story_bible.json uses an old H2 contract; regenerate it with H2 v2")
    beat_job_id = beats.get("job_id")
    if beat_job_id and beat_job_id != job["id"]:
        raise ValueError("beats.json belongs to a different job")
    validate_story_bible(bible)
    beat_items = beats.get("beats")
    if not isinstance(beat_items, list) or not beat_items:
        raise ValueError("beats.json has no beats")
    expected_numbers = list(range(1, len(beat_items) + 1))
    actual_numbers = [item.get("beat") if isinstance(item, dict) else None for item in beat_items]
    if actual_numbers != expected_numbers:
        raise ValueError("beats.json beat IDs or order are invalid")
    if any(not isinstance(item.get("text"), str) or not item["text"].strip() for item in beat_items):
        raise ValueError("beats.json contains a beat with missing text")
    if _compact("".join(item["text"] for item in beat_items)) != _compact(script):
        raise ValueError("beats.json beat text does not match the job script")
    return script, [item.strip() for item in genres], job, beats, bible


def _parse_json(text: str) -> Any:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()[1:]
        if lines and lines[-1].strip() == "```":
            lines.pop()
        cleaned = "\n".join(lines).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ValueError("Flow prompt response is not valid JSON") from exc


def _scene_for_beat(beat: dict[str, Any], bible: dict[str, Any]) -> dict[str, Any] | None:
    """Use only a reliable lexical match; otherwise leave scene association unknown."""
    beat_words = set(re.findall(r"\w+", beat["text"].lower(), flags=re.UNICODE))
    best: tuple[int, dict[str, Any]] | None = None
    for scene in bible["scenes"]:
        event_words = set(re.findall(r"\w+", scene["visual_event"].lower(), flags=re.UNICODE))
        score = len(beat_words & event_words)
        if score and (best is None or score > best[0]):
            best = (score, scene)
    return best[1] if best else None


def _style_header(bible: dict[str, Any] | None = None, has_character: bool = True) -> str:
    """The exact locked header every Flow prompt starts with (all shot types)."""
    return LOCKED_FLOW_HEADER


def _entity_terms(value: str) -> set[str]:
    stopwords = {"the", "old", "small", "little", "a", "an", "with", "and", "on", "at", "in", "of", "to"}
    return {term.casefold() for term in re.findall(r"[A-Za-z0-9_]+", value) if len(term) >= 3 and term.casefold() not in stopwords}


# Generic visual vocabulary (medium, anatomy, pose) shared across character
# descriptions: mentioning "eyes" or a "stick figure" does not identify an
# unselected character, distinctive identity words (e.g. "brain worker",
# "rolled sleeves") still do.
_GENERIC_ENTITY_TERMS = frozenset({
    "stick", "stickman", "stickfigure", "figure", "figures", "line", "lines", "drawn", "drawing",
    "eyes", "eye", "eyelids", "head", "face", "facial", "body", "character", "characters",
    "person", "people", "human", "black", "white", "circular", "round", "smooth", "expressive",
    "expression", "simple", "minimal", "standing", "stands", "lying", "lies", "sitting", "sits",
    "horizontal", "profile", "calmly", "gently", "classic",
    # Topic/common-noun words that must never identify an entity on their
    # own ("memory", "light", "viewer"...): seeing one such word in a
    # beat's content does not mean the entity is depicted.
    "memory", "light", "golden", "glow", "glowing", "young", "man", "woman",
    "viewer", "scene", "world", "protagonist", "someone", "anyone",
    # Mood/atmosphere adjectives describe tone, never identity (Task 004
    # beat-5 root cause: "peaceful" in a sleeping character's appearance
    # flagged a character-free metaphor beat).
    "peaceful", "calm", "gentle", "gently", "soft", "warm", "deep", "quiet", "serene", "still",
})


class _AmbiguousMentionError(ValueError):
    """Weak (single distinctive term) unselected-entity match: the code
    validator is unsure, so live generation collects these beats and asks
    the LLM checker (Task 003) instead of flagging or failing outright."""

    def __init__(self, message: str, *, beat: int, kind: str, entity_id: str):
        super().__init__(message)
        self.beat = beat
        self.kind = kind
        self.entity_id = entity_id


def _unselected_entity_match(content: str, selected: set[str], entities: list[dict[str, Any]], name_key: str) -> tuple[str | None, dict[str, Any] | None]:
    """Decide whether content actually describes an unselected entity.

    Strong: the entity's multi-word name appears in the content, or at
    least two distinctive (non-generic, owned by only this entity) terms
    from its description/name/id match. Weak: exactly one distinctive
    term matches. Generic words alone never match at all. Returns
    ("strong" | "weak" | None, entity)."""
    content_terms = _entity_terms(content)
    content_lower = content.lower()
    term_sets = []
    for entity in entities:
        terms = _entity_terms(f"{entity.get(name_key, '')} {entity.get('appearance_en', '')}")
        # ID parts (e.g. char_brain_worker -> brain, worker) are distinctive
        # paraphrase cues even when a character has no display name.
        terms |= _entity_terms(str(entity["id"]).replace("_", " ").replace("-", " "))
        term_sets.append(terms)
    weak: dict[str, Any] | None = None
    for entity, terms in zip(entities, term_sets):
        if entity["id"] in selected:
            continue
        # Only distinctive terms count: generic visual vocabulary shared by
        # several entities' descriptions ("stick", "figure", "line", "eyes")
        # must not flag a beat whose selected character legitimately uses it.
        distinctive = {term for term in terms
                       if term not in _GENERIC_ENTITY_TERMS and sum(term in owned for owned in term_sets) == 1}
        matched = content_terms & distinctive
        name = str(entity.get(name_key, "") or "").strip()
        phrase_match = bool(name_key == "name" and (" " in name or "-" in name)
                            and name.casefold() in content_lower)
        if phrase_match or len(matched) >= 2:
            return "strong", entity
        if matched and weak is None:
            weak = entity
    return ("weak", weak) if weak is not None else (None, None)


def _mentions_unselected(content: str, selected: set[str], entities: list[dict[str, Any]], name_key: str) -> str | None:
    """Entity id only on a strong match (backwards-compatible helper)."""
    strength, entity = _unselected_entity_match(content, selected, entities, name_key)
    return entity["id"] if strength == "strong" and entity else None


# Banned style wording for metaphor-shot content (Task 003): cosmic/neural/
# neon language pulls Flow out of the approved storybook style. One list,
# easy to extend; magenta/cyan are excused when the episode palette itself
# specifies them.
METAPHOR_BANNED_TERMS = (
    "cosmic", "nebula", "photorealistic", "photo-realistic", "intricate neural",
    "neural pathway", "neural pathways", "brain anatomy", "magenta", "cyan",
    "galaxy", "universe", "interstellar", "starfield",
)
METAPHOR_BANNED_MESSAGE = (
    "metaphor content uses banned style wording {term!r}; describe metaphor shots simply inside the "
    "approved storybook style (simple glowing orbs, a thought bubble or soft emotion marks on a deep "
    "calm background, few uncluttered elements in the episode palette colours)"
)


def _metaphor_banned_term(content: str, bible: dict[str, Any], scene: dict[str, Any]) -> str | None:
    lowered = content.lower()
    palette_text = " ".join(str(value or "").lower() for value in (
        bible.get("style", {}).get("palette"), bible.get("style", {}).get("palette_mood"),
        scene.get("palette_mood")))
    for term in METAPHOR_BANNED_TERMS:
        if term in ("magenta", "cyan") and term in palette_text:
            continue  # the episode palette itself specifies this colour
        if term in lowered:
            return term
    return None


def _scene_feature_ids(scene: dict[str, Any], location: dict[str, Any]) -> list[str]:
    return [f"{scene['id']}:{index}" for index, _feature in enumerate(location["features_en"])]


def _feature_error(beat: int, scene_id: str, location_id: str, rejected: list[str], allowed: list[str]) -> ValueError:
    return ValueError(
        f"beat {beat} scene {scene_id} location {location_id} references an unknown location feature; "
        f"rejected feature IDs: {rejected}; allowed feature IDs: {allowed}"
    )


def _validate_visibility(item: dict[str, Any], beat: dict[str, Any], bible: dict[str, Any], *, ambiguous_mode: str = "error") -> dict[str, Any]:
    """Validate one beat decision.

    ambiguous_mode governs weak (single distinctive term) unselected-entity
    matches: "error" raises _AmbiguousMentionError, "collect" attaches
    them as decision["_ambiguous_mentions"] for the batched LLM check,
    "ignore" accepts them silently (LLM already denied them). Strong
    matches and metaphor banned wording always raise ValueError."""
    if not isinstance(item, dict):
        raise ValueError(f"beat {beat['beat']} visibility decision is missing")
    scene_id = item.get("scene_id")
    shot_type = item.get("shot_type")
    character_ids = item.get("visible_character_ids")
    prop_ids = item.get("visible_prop_ids")
    feature_ids = item.get("visible_location_feature_ids")
    content = item.get("content")
    if not isinstance(scene_id, str) or not scene_id.strip():
        raise ValueError(f"beat {beat['beat']} scene_id is missing")
    # Legacy shot values (character/object) normalize onto the locked
    # grammar; anything else unknown is invalid.
    shot_type = LEGACY_SHOT_TYPES.get(shot_type, shot_type)
    if shot_type not in SHOT_TYPES:
        raise ValueError(f"beat {beat['beat']} has an invalid shot_type")
    item["shot_type"] = shot_type  # artifacts carry the locked grammar
    if not isinstance(character_ids, list) or any(not isinstance(value, str) for value in character_ids):
        raise ValueError(f"beat {beat['beat']} visible_character_ids are missing")
    if not isinstance(prop_ids, list) or any(not isinstance(value, str) for value in prop_ids):
        raise ValueError(f"beat {beat['beat']} visible_prop_ids are missing")
    if not isinstance(content, str) or not content.strip():
        raise ValueError(f"beat {beat['beat']} scene content is missing")
    scenes = {item["id"]: item for item in bible["scenes"]}
    locations = {item["id"]: item for item in bible["locations"]}
    if scene_id not in scenes:
        raise ValueError(f"beat {beat['beat']} references an unknown scene")
    scene = scenes[scene_id]
    location = locations.get(scene["location_id"])
    if location is None:
        raise ValueError(f"scene {scene_id} references an unknown location")
    if not isinstance(feature_ids, list) or any(not isinstance(value, str) for value in feature_ids):
        raise ValueError(f"beat {beat['beat']} visible_location_feature_ids are missing")
    features = _scene_feature_ids(scene, location)
    if len(set(feature_ids)) != len(feature_ids) or any(value not in features for value in feature_ids):
        rejected = [value for value in feature_ids if value not in features]
        raise _feature_error(beat["beat"], scene_id, scene["location_id"], rejected, features)
    characters = {item["id"]: item for item in bible["characters"]}
    props = {item["id"]: item for item in bible["props"]}
    if len(set(character_ids)) != len(character_ids) or any(value not in characters for value in character_ids):
        raise ValueError(f"beat {beat['beat']} references an unknown visible character")
    if len(set(prop_ids)) != len(prop_ids) or any(value not in props for value in prop_ids):
        raise ValueError(f"beat {beat['beat']} references an unknown visible prop")
    if len(prop_ids) > MAX_PROPS_PER_SHOT:
        raise ValueError(f"beat {beat['beat']} shows more than {MAX_PROPS_PER_SHOT} important props")
    if shot_type in {"wide", "glimpse_pov"} and not character_ids:
        raise ValueError(f"beat {beat['beat']} {shot_type} shot has no visible character")
    if shot_type == "object_closeup" and (not prop_ids or character_ids):
        raise ValueError(f"beat {beat['beat']} object_closeup shot has conflicting visibility")
    if shot_type == "hand_closeup" and (not character_ids or not prop_ids):
        raise ValueError(f"beat {beat['beat']} hand_closeup shot needs a visible character and prop")
    if shot_type == "environment" and (character_ids or prop_ids):
        raise ValueError(f"beat {beat['beat']} environment shot has conflicting visibility")
    if shot_type == "metaphor" and (character_ids or prop_ids):
        raise ValueError(f"beat {beat['beat']} metaphor shot has conflicting visibility")
    if shot_type == "metaphor":
        banned = _metaphor_banned_term(content, bible, scene)
        if banned:
            raise ValueError(f"beat {beat['beat']} " + METAPHOR_BANNED_MESSAGE.format(term=banned))
    ambiguous_mentions: list[dict[str, Any]] = []
    for kind, selected, entities, name_key in (
            ("character", set(character_ids), bible["characters"], "id"),
            ("prop", set(prop_ids), bible["props"], "name")):
        strength, entity = _unselected_entity_match(content, selected, entities, name_key)
        if strength is None or entity is None:
            continue
        message = f"beat {beat['beat']} content mentions unselected {kind} {entity['id']}"
        if strength == "strong":
            raise ValueError(message)
        # Weak match: one distinctive term only — the code validator is unsure.
        if ambiguous_mode == "error":
            raise _AmbiguousMentionError(message, beat=beat["beat"], kind=kind, entity_id=entity["id"])
        if ambiguous_mode == "collect":
            if kind == "prop":
                description = f"{entity.get('name', entity['id'])}: {entity.get('appearance_en', '')}".strip()
            else:
                description = str(entity.get("appearance_en", "")).strip()
            ambiguous_mentions.append({"beat": beat["beat"], "kind": kind, "entity_id": entity["id"],
                                       "entity_description": description, "message": message,
                                       "content": content.strip()})
    decision = {"scene_id": scene_id, "location_id": scene["location_id"], "visible_location_feature_ids": feature_ids, "shot_type": shot_type, "visible_character_ids": character_ids, "visible_prop_ids": prop_ids, "prop_state_changes": _validate_prop_changes(item.get("prop_state_changes"), bible, beat["beat"]), "content": content.strip()}
    if ambiguous_mentions:
        decision["_ambiguous_mentions"] = ambiguous_mentions
    return decision


def _validate_prop_changes(changes: Any, bible: dict[str, Any], beat: int) -> list[dict[str, Any]]:
    if not isinstance(changes, list):
        raise ValueError(f"beat {beat} prop_state_changes must be a list")
    known = {item["id"] for item in bible["props"]}
    result = []
    for change in changes:
        if not isinstance(change, dict) or not isinstance(change.get("prop_id"), str) or change["prop_id"] not in known:
            raise ValueError(f"beat {beat} references an unknown prop state ID")
        properties = change.get("properties")
        if not isinstance(properties, list) or not properties:
            raise ValueError(f"beat {beat} prop state properties are missing")
        names = set()
        values = []
        for item in properties:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip() or not isinstance(item.get("value"), str) or not item["value"].strip():
                raise ValueError(f"beat {beat} has malformed prop state")
            if item["name"] in names:
                raise ValueError(f"beat {beat} has conflicting prop state updates")
            names.add(item["name"]); values.append({"name": item["name"], "value": item["value"]})
        result.append({"prop_id": change["prop_id"], "properties": values})
    return result


def _apply_prop_changes(state: dict[str, list[dict[str, str]]], changes: list[dict[str, Any]]) -> dict[str, list[dict[str, str]]]:
    updated = {key: [dict(item) for item in value] for key, value in state.items()}
    for change in changes:
        current = {item["name"]: item["value"] for item in updated.get(change["prop_id"], [])}
        current.update({item["name"]: item["value"] for item in change["properties"]})
        updated[change["prop_id"]] = [{"name": name, "value": current[name]} for name in sorted(current)]
    return updated


_HEADER_IMPOSTOR_PHRASES = (
    "same style as before", "same style as above", "same as before",
    "previous prompt", "earlier prompt", "style as before",
)


def _clean_content(content: str) -> str:
    """Gemini supplies scene content only; it must never smuggle its own
    header/style wording into the slot after the locked "Scene: "."""
    text = content.strip()
    if text.startswith(LOCKED_FLOW_HEADER.strip()):
        text = text[len(LOCKED_FLOW_HEADER.strip()):].strip()
    text = text.replace(LOCKED_FLOW_HEADER.strip(), " ")
    if text.startswith(_LEGACY_LOCKED_HEADER.strip()):
        text = text[len(_LEGACY_LOCKED_HEADER.strip()):].strip()
    text = text.replace(_LEGACY_LOCKED_HEADER.strip(), " ")
    while text.lower().startswith("scene:"):
        text = text[len("scene:"):].strip()
    lowered = text.lower()
    for phrase in _HEADER_IMPOSTOR_PHRASES:
        if phrase in lowered:
            text = re.sub(re.escape(phrase), "", text, flags=re.IGNORECASE)
            lowered = text.lower()
    return " ".join(text.split()).strip()


def _ensure_period(text: str) -> str:
    cleaned = text.strip().rstrip()
    return cleaned if cleaned.endswith((".", "!", "?")) else cleaned + "."


def _sentence(text: str) -> str:
    return _ensure_period(text.strip().rstrip(" ."))


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:] if text else text


_AGE_STAGE_PHRASES = {
    "child": "A child stickman", "young adult": "A young adult stickman",
    "adult": "An adult stickman", "elderly": "An elderly stickman",
}

_GARMENT_WORDS = frozenset({
    "shirt", "blouse", "jacket", "coat", "sweater", "jumper", "uniform", "tunic", "robe",
    "vest", "dress", "gown", "pajamas", "pajama", "pyjamas", "sleepwear", "kurta",
    "suit", "blazer", "cardigan", "hoodie", "trousers", "pants", "skirt", "sari", "kimono",
    "overalls", "apron", "frock", "nightgown",
})
_FABRIC_WORDS = frozenset({"cotton", "silk", "linen", "woollen", "woolen", "velvet", "satin"})


def _costume_phrase(character: dict[str, Any]) -> tuple[str, bool]:
    """Exact colour+garment phrase from the Visual Bible costume text
    (appearance_en, then identifying_marker), e.g. 'navy blue pajama shirt'
    from 'navy blue cotton pajama shirt'. Returns (phrase, found_garment).
    Fabric words are dropped to keep the phrase short; colours and garment
    nouns are carried verbatim so close-ups never guess a colour."""
    for source in (character.get("appearance_en", ""), character.get("identifying_marker", "")):
        tokens = re.findall(r"[a-z]+", str(source).lower())
        for index, token in enumerate(tokens):
            if token not in _GARMENT_WORDS:
                continue
            start = index
            while start > 0 and tokens[start - 1] in COSTUME_COLOUR_WORDS | _FABRIC_WORDS | _GARMENT_WORDS:
                start -= 1
            end = index
            while end + 1 < len(tokens) and tokens[end + 1] in _GARMENT_WORDS | _FABRIC_WORDS:
                end += 1
            phrase = " ".join(t for t in tokens[start:end + 1] if t not in _FABRIC_WORDS)
            if phrase:
                return phrase, True
    return "", False


def _accessory_phrase(character: dict[str, Any]) -> str:
    """Fallback costume cue when no garment noun exists: a coloured
    accessory in the appearance text, e.g. 'red scarf'."""
    tokens = re.findall(r"[a-z]+", str(character.get("appearance_en", "")).lower())
    stop = {"and", "with", "on", "in", "at", "the", "a", "an", "of"}
    for index, token in enumerate(tokens):
        if token in COSTUME_COLOUR_WORDS:
            phrase = [token]
            for following in tokens[index + 1:index + 3]:
                if following in stop or following in COSTUME_COLOUR_WORDS:
                    break
                phrase.append(following)
            if len(phrase) > 1:
                return " ".join(phrase)
    return ""


def _character_sentences(bible: dict[str, Any], character_ids: list[str]) -> list[str]:
    """Short stickman form with the exact costume (Task 004 slimming): the
    full appearance prose is no longer injected into every prompt."""
    characters = {item["id"]: item for item in bible["characters"]}
    sentences = []
    for identifier in character_ids:
        character = characters[identifier]
        age_stage = (character.get("age_stage") or "").strip().lower()
        prefix = _AGE_STAGE_PHRASES.get(age_stage, "A stickman" if not age_stage else f"A {age_stage} stickman")
        costume, has_garment = _costume_phrase(character)
        marker = (character.get("identifying_marker") or "").strip().rstrip(" .")
        if has_garment:
            torso = f"small torso in {costume}"
            # Marker contributes only a coloured detail the costume phrase
            # lacks (e.g. 'white trim'), never a restatement of the costume.
            marker_tokens = re.findall(r"[a-z]+", marker.lower())
            missing_colours = (COSTUME_COLOUR_WORDS & set(marker_tokens)) - set(costume.split())
            for index, token in enumerate(marker_tokens):
                if token in missing_colours and index + 1 < len(marker_tokens) and marker_tokens[index + 1] not in COSTUME_COLOUR_WORDS:
                    torso += f" with {token} {marker_tokens[index + 1]}"
                    break
        elif marker:
            torso = f"small torso with {_lower_first(marker)}"
        elif _accessory_phrase(character):
            torso = f"small torso with {_accessory_phrase(character)}"
        else:
            torso = "small torso in a simple costume"
        sentences.append(f"{prefix}: large white round head, dot eyes, thin black stick limbs, a {torso}.")
    return sentences


def _prop_phrases(bible: dict[str, Any], decision: dict[str, Any]) -> list[str]:
    """Fixed prop designs as noun phrases (appearance text verbatim)."""
    props = {item["id"]: item for item in bible["props"]}
    return [props[identifier]["appearance_en"].strip().rstrip(" .") for identifier in decision["visible_prop_ids"]]


def _prop_state_sentences(decision: dict[str, Any], prop_state: dict[str, list[dict[str, str]]]) -> list[str]:
    sentences = []
    for identifier in decision["visible_prop_ids"]:
        for state in prop_state.get(identifier, []):
            name = state.get("name", "").strip().lower()
            value = state.get("value", "").strip().rstrip(" .")
            if name and value:
                sentences.append(f"Its {name} is {value}.")
    return sentences


def _prop_sentences(bible: dict[str, Any], decision: dict[str, Any], prop_state: dict[str, list[dict[str, str]]]) -> list[str]:
    return [_sentence(phrase) for phrase in _prop_phrases(bible, decision)] + _prop_state_sentences(decision, prop_state)


def _short_mood(mood: str) -> str:
    """Palette mood trimmed to a short hint (Task 004 slimming): stop at a
    conjunction/preposition after a few words, hard cap 6 words."""
    words = mood.strip().rstrip(" .").split()
    kept = []
    for word in words:
        if len(kept) >= 3 and word.strip(",;").lower() in {"with", "and", "under", "over", "while", "inside"}:
            break
        kept.append(word)
        if len(kept) >= 6:
            break
    return " ".join(kept).rstrip(",;")


def _location_sentences(location: dict[str, Any], features: list[str], *, include_layout: bool, include_features: bool, content: str = "") -> list[str]:
    name = location["name"].strip()
    layout = (location.get("layout") or "").strip().rstrip(" .")
    if include_layout and len(layout.split()) > 16:
        # Long multi-clause layouts bury the subject; keep the first clause
        # as the setting hint (exact layout matching is owner-accepted).
        layout = layout.split(";")[0].strip()
        if len(layout.split()) > 16:
            layout = " ".join(layout.split()[:16]).rstrip(",;:")
    article = "An" if name[:1].lower() in "aeiou" else "A"
    opener = f"At {article.lower()} {name}"
    if include_layout and layout:
        opener += f", {_lower_first(layout)}"
    sentences = [opener + "."]
    if include_features:
        layout_tokens = set(re.findall(r"[a-z]+", layout.lower())) if layout else set()
        for feature in features:
            text = feature.strip().rstrip(" .")
            feature_tokens = {token for token in re.findall(r"[a-z]+", text.lower()) if len(token) > 3}
            if layout_tokens and feature_tokens and len(feature_tokens & layout_tokens) >= len(feature_tokens) / 2:
                continue  # same fact already stated by the layout: keep it once
            overlap = feature_tokens & _sig_tokens(content)
            if content and feature_tokens and len(overlap) >= 3 and len(overlap) >= len(feature_tokens) * 0.34:
                continue  # already said by the scene content: keep it once
            sentences.append(_sentence(text))
    return sentences


def _mood_sentence(mood: str, *, metaphor: bool = False) -> str | None:
    mood = _short_mood(mood)
    if not mood:
        return None
    capitalized = mood[:1].upper() + mood[1:]
    if metaphor:
        return f"{capitalized} colours glow softly around the orbs."
    return f"{capitalized} light fills the scene."


def _anachronism_sentence(bible: dict[str, Any]) -> str | None:
    items = [item.strip().rstrip(" .") for item in bible.get("forbidden_anachronisms", [])
             if isinstance(item, str) and item.strip()]
    if not items:
        return None
    return "No " + ", no ".join(items) + "."


_UPPER_GARMENTS = frozenset({
    "shirt", "blouse", "jacket", "coat", "sweater", "jumper", "uniform", "tunic", "robe", "vest", "dress", "gown",
})
_COLOR_WORDS = frozenset({
    "white", "black", "red", "blue", "green", "gold", "golden", "brown", "grey", "gray", "dark", "light", "plain", "woven",
})
_WRIST_MARKER_WORDS = ("bracelet", "watch", "bangle", "wristband")


_DEDUPE_STOPWORDS = frozenset({
    "with", "and", "the", "touches", "touch", "reaching", "reaches", "small", "large",
    "old", "new", "for", "its", "his", "her", "him", "she", "over", "into", "from", "upon",
})


def _sig_tokens(text: str) -> set[str]:
    """Content-coverage tokens for dedupe: significant words, lightly
    stemmed (trailing plural s) so 'orbs' matches 'orb'."""
    tokens = set()
    for token in re.findall(r"[a-z]+", text.lower()):
        if len(token) >= 3 and token not in _DEDUPE_STOPWORDS:
            tokens.add(token[:-1] if token.endswith("s") and len(token) > 4 else token)
    return tokens


def _prop_described(content: str, phrase: str, name: str) -> bool:
    """True when the scene content already describes this prop's design
    (several design tokens plus its name), so assembly must not inject a
    second description of the same prop."""
    overlap = _sig_tokens(content) & _sig_tokens(phrase)
    if len(overlap) >= 4:
        return True
    return len(overlap) >= 3 and bool(overlap & _sig_tokens(name))


def _sleeve_sentences(bible: dict[str, Any], character_ids: list[str], content: str = "") -> list[str]:
    """Exact Visual Bible sleeve for a hand close-up (Task 004): colour +
    garment carried verbatim (e.g. 'navy blue pajama shirt sleeve'), never
    a guessed 'a shirt sleeve'. Skipped only when the content already
    states that exact costume."""
    characters = {item["id"]: item for item in bible["characters"]}
    character = characters[character_ids[0]] if character_ids else {}
    costume, has_garment = _costume_phrase(character) if character else ("", False)
    sentences: list[str] = []
    if has_garment and costume:
        appearance = (character.get("appearance_en") or "").lower()
        if not _sig_tokens(costume) <= _sig_tokens(content):
            sleeve = f"A {costume} sleeve"
            if "rolled" in re.findall(r"[a-z]+", appearance):
                sleeve += " with rolled cuff"
            sentences.append(f"{sleeve} reaches into the frame.")
    else:
        sentences.append("A costume sleeve reaches into the frame.")
    marker = (character.get("identifying_marker") or "").strip().rstrip(" .")
    if character and marker and any(word in marker.lower() for word in _WRIST_MARKER_WORDS):
        sentences.append(f"A {marker} sits on the wrist.")
    return sentences


def _finalize_prompt(decision: dict[str, Any], bible: dict[str, Any], prop_state: dict[str, list[dict[str, str]]]) -> str:
    """Assemble one standalone prompt in natural scene language: the exact
    locked header first, then flowing prose sentences (shot-specific
    injections per the Task 002 matrix, no field labels) around the
    Gemini scene content."""
    shot_type = LEGACY_SHOT_TYPES.get(decision["shot_type"], decision["shot_type"])
    locations = {item["id"]: item for item in bible["locations"]}
    location = locations[decision["location_id"]]
    visible_features = [location["features_en"][int(identifier.rsplit(":", 1)[1])] for identifier in decision["visible_location_feature_ids"]]
    scenes = {item["id"]: item for item in bible.get("scenes", [])}
    scene = scenes.get(decision.get("scene_id"), {})
    mood = (scene.get("palette_mood") or bible.get("style", {}).get("palette_mood") or "").strip()
    mood_sentence = _mood_sentence(mood)
    character_ids = decision.get("visible_character_ids", [])
    prop_ids = decision.get("visible_prop_ids", [])
    anachronisms = _anachronism_sentence(bible)
    content = _clean_content(decision["content"])
    if not content:
        raise ValueError("beat content is empty after removing style wording")
    content_sentence = _ensure_period(content)

    props_by_id = {item["id"]: item for item in bible["props"]}

    def undescribed_props() -> list[str]:
        """Prop design sentences not already described by the content."""
        result = []
        for identifier in decision["visible_prop_ids"]:
            prop = props_by_id[identifier]
            phrase = prop["appearance_en"].strip().rstrip(" .")
            if _prop_described(content, phrase, prop.get("name", identifier)):
                continue  # content already describes it: state it once
            result.append(_sentence(phrase))
        return result + _prop_state_sentences(decision, prop_state)

    sentences: list[str] = []
    if shot_type == "wide":
        sentences += _character_sentences(bible, character_ids)
        sentences += _location_sentences(location, visible_features, include_layout=True, include_features=True, content=content)
        sentences += undescribed_props()
        sentences.append(content_sentence)
        if mood_sentence:
            sentences.append(mood_sentence)
        if anachronisms:
            sentences.append(anachronisms)
        sentences.append("Clear space at the top for subtitles.")
    elif shot_type == "glimpse_pov":
        glimpse_char = {item["id"]: item for item in bible["characters"]}[character_ids[0]] if character_ids else {}
        costume, has_garment = _costume_phrase(glimpse_char) if glimpse_char else ("", False)
        if has_garment:
            torso = f"small torso in {costume}"
        elif glimpse_char.get("identifying_marker"):
            torso = f"small torso with {_lower_first(glimpse_char['identifying_marker'].strip().rstrip(' .'))}"
        else:
            torso = "small torso"
        sentences.append(f"Over one shoulder, a large white round head with dot eyes side by side and a small mouth; thin black stick limbs and a {torso}.")
        sentences += _location_sentences(location, visible_features, include_layout=False, include_features=True, content=content)
        sentences += undescribed_props()
        sentences.append(content_sentence)
        if anachronisms:
            sentences.append(anachronisms)
        sentences.append("Clear space at the top for subtitles.")
    elif shot_type == "hand_closeup":
        sentences += _sleeve_sentences(bible, character_ids, content)
        sentences.append(MITTEN_HAND_RULE)
        for identifier in decision["visible_prop_ids"]:
            prop = props_by_id[identifier]
            phrase = prop["appearance_en"].strip().rstrip(" .")
            if _prop_described(content, phrase, prop.get("name", identifier)):
                continue  # content already describes the hand/prop action
            sentences.append(f"The mitten hand touches {_lower_first(phrase)}.")
        sentences += _prop_state_sentences(decision, prop_state)
        place = location["name"].strip()
        if place and not _sig_tokens(place) <= _sig_tokens(content):
            hint = place if place.lower().startswith("the ") else f"{'An' if place[:1].lower() in 'aeiou' else 'A'} {place}"
            sentences.append(f"{hint}, softly blurred behind.")
        sentences.append(content_sentence)
    elif shot_type == "object_closeup":
        sentences += undescribed_props()
        subject = "It rests" if len(prop_ids) == 1 else "They rest"
        sentences.append(f"{subject} large in the frame on a plain surface, with the {location['name'].strip()} softly blurred behind.")
        if mood_sentence:
            sentences.append(mood_sentence)
        sentences.append(content_sentence)
        sentences.append("No people, no hands.")
    elif shot_type == "metaphor":
        metaphor_mood = _mood_sentence(mood, metaphor=True)
        if metaphor_mood:
            sentences.append(metaphor_mood)
        sentences.append("Glowing memory orbs and a thought bubble in the darkness.")
        sentences.append("Simple and uncluttered, only a few glowing elements on a deep calm background.")
        sentences.append(content_sentence)
        sentences.append("No real-world scene, no characters.")
    else:  # environment
        sentences += _location_sentences(location, visible_features, include_layout=True, include_features=True, content=content)
        if mood_sentence:
            sentences.append(mood_sentence)
        sentences.append(content_sentence)
        if anachronisms:
            sentences.append(anachronisms)
        sentences.append("No people.")
    return LOCKED_FLOW_HEADER + " ".join(sentences)


def _validate_shot_sequence(items: list[dict[str, Any]]) -> None:
    """No shot type may repeat more than twice in a row over consecutive beats."""
    ordered = sorted((item for item in items if isinstance(item.get("beat"), int) and not isinstance(item.get("beat"), bool)), key=lambda item: item["beat"])
    normalized = [(item["beat"], LEGACY_SHOT_TYPES.get(item.get("shot_type"), item.get("shot_type"))) for item in ordered]
    for index in range(len(normalized) - 2):
        (b1, t1), (b2, t2), (b3, t3) = normalized[index:index + 3]
        if t1 == t2 == t3 and b2 == b1 + 1 and b3 == b2 + 1:
            raise ValueError(f"shot type '{t1}' repeats more than twice in a row (beats {b1}-{b3}); vary the shots")


def _shot_key(prompt: str) -> str:
    return " ".join(prompt.lower().split())


def _continuity_context(batches: list[dict[str, Any]], beat_by_number: dict[int, dict[str, Any]]) -> list[dict[str, str | int]]:
    accepted = [item for batch in batches for item in batch.get("prompts", [])]
    return [
        {"beat": item["beat"], "shot_type": item.get("shot_type"), "summary": item["prompt"]}
        for item in accepted[-3:]
        if item["beat"] in beat_by_number
    ]


def _validate_repeated_shots(prompts: list[dict[str, Any]], prior: list[dict[str, Any]]) -> None:
    keys = [_shot_key(item["prompt"]) for item in prior[-3:]]
    for item in prompts:
        key = _shot_key(item["prompt"])
        keys.append(key)
        if len(keys) >= 4 and len(set(keys[-4:])) == 1:
            raise ValueError("four consecutive identical shots are not allowed")
        keys = keys[-3:]


def _content_direction() -> str:
    """Shot-grammar direction for every beat (locked header is added by code)."""
    return ("Content direction: one clear focal action per beat; explain the actual idea or event in "
            "this beat with a clear concrete example, comparison or visual metaphor when appropriate; "
            "depict narrated settings and periods coherently using only details supported by the script "
            "and the approved Visual Bible (scenario, costumes as visual features, locked setting "
            "layout, fixed prop designs/colours); avoid forbidden anachronisms and unsupported "
            "specificity; do not invent mechanisms, evidence, conclusions or story events, and do not "
            "require written labels for the visual to make sense. Content is only the scene action "
            "sentence(s) after the locked header — never write style wording, framing, aspect ratio "
            "or any header text yourself, and never refer to other prompts (\"same style as before\" "
            "is forbidden; every prompt is standalone). Keep each content description short "
            "(under 25 words): say only what is seen and the action; assembly adds the exact "
            "costume, setting hints and negatives, so do not repeat a prop's full design or the "
            "character's costume if you mention them briefly. " 
            "Metaphor shots must stay inside the approved storybook style: describe them as simple "
            "glowing orbs, a thought bubble or soft emotion marks on a deep calm background, only a "
            "few uncluttered elements, in storybook colours from this episode's palette. Never describe "
            "a metaphor with cosmic, nebula or outer-space imagery, photorealistic detail, intricate "
            "neural pathways or brain anatomy, magenta/cyan neon colour (unless this episode's palette "
            "itself specifies those colours), dense detail or many small objects.\n")


def _batch_prompt(beats: list[dict[str, Any]], bible: dict[str, Any], genres: list[str], continuity: list[dict[str, Any]] | None = None, prop_state: dict[str, list[dict[str, str]]] | None = None, feedback: str | None = None) -> str:
    context = {
        "scenario": bible.get("scenario", {}),
        "style": canonical_style_block(bible.get("style")),
        "characters": bible["characters"],
        "props": bible["props"],
        "locations": bible["locations"],
        "scenes": [],
        "forbidden_anachronisms": bible.get("forbidden_anachronisms", []),
        "genres": genres,
    }
    locations = {location["id"]: location for location in bible["locations"]}
    for scene in bible["scenes"]:
        location = locations[scene["location_id"]]
        context["scenes"].append({**scene, "allowed_location_feature_ids": _scene_feature_ids(scene, location)})
    rows = [{"beat": item["beat"], "text": item["text"]} for item in beats]
    continuity = continuity or []
    prop_state = prop_state or {}
    retry = f"\nValidation feedback to correct only this batch: {feedback}" if feedback else ""
    return f"""Choose a coherent visibility decision and scene-specific content for each supplied narration beat.
Return JSON only as {{"prompts":[{{"beat": number, "scene_id": string, "shot_type": "wide|glimpse_pov|object_closeup|hand_closeup|environment|metaphor", "visible_character_ids": [string], "visible_prop_ids": [string], "visible_location_feature_ids": [string], "content": string}}]}}.
Select an existing scene_id using the beat and narration context; never infer identity from location-name equality or beat number.
For the selected scene, select only visible location feature IDs; a close-up may select none. Do not copy all location features into every shot.
Locked shot grammar — the stickman does not need to appear in every shot; vary shots cinematically and NEVER use the same shot_type more than twice in a row (check CONTINUITY_LAST_THREE_ACCEPTED shot types and vary within this batch): wide = character in the world, full body, setting readable (one or more visible_character_ids, may include interacting props); glimpse_pov = over-the-shoulder, POV or face reaction close-up, face upright with both dot eyes side by side and a small visible mouth (one or more visible_character_ids); object_closeup = the important prop alone, large, no people (one to three visible_prop_ids, no visible_character_ids); hand_closeup = white mitten hand on a thin black stick arm interacting with the prop, sleeve matching the costume (one or more visible_character_ids AND one to three visible_prop_ids); environment = place only, no characters and no props; metaphor = inner state only, visualized with glowing memory orbs, a thought bubble or emotion marks (no visible characters or props). Maximum three important props per shot. Follow each scene's planned_shot_type when it fits the beat.
Content must describe only the current scene event and must not include style, framing, aspect ratio, ending restrictions, or complete prompt boilerplate.
Do not mention unselected characters or props in content. Preserve each beat's event and do not invent or reveal later events.
{_content_direction()}
VISUAL_GUIDE = {json.dumps(context, ensure_ascii=False)}
CONTINUITY_LAST_THREE_ACCEPTED = {json.dumps(continuity, ensure_ascii=False)}
ACCEPTED_PROP_STATE = {json.dumps(prop_state, ensure_ascii=False)}
BEATS = {json.dumps(rows, ensure_ascii=False)}{retry}"""


def _atomic_text_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def _save_review_response(draft_dir: Path, *, batch: int, attempt: int, raw: str) -> None:
    draft_dir.mkdir(parents=True, exist_ok=True)
    raw_path = draft_dir / f"H3-batch-{batch:02d}-RESPONSE-attempt-{attempt:02d}.txt"
    _atomic_text_write(raw_path, raw)


def _write_review_draft(draft_dir: Path, *, batch: int, attempt: int, raw: str,
                        bible: dict[str, Any], error: str | None = None,
                        job_id: str | None = None,
                        requested_beats: list[int] | None = None,
                        cache_key: str | None = None,
                        beat_positions: dict[int, int] | None = None,
                        model: str | None = None,
                        ambiguous_beats: set[int] | None = None) -> Path:
    """Write one readable REVIEW-DRAFT.txt section for a batch attempt.

    Entries are emitted in requested (narration) beat order, numbered by
    their narration position, and only for beats in the requested batch:
    out-of-batch/wrong-job records stay only in the raw RESPONSE file and
    are never assigned a place in the draft by guesswork. Rewriting the
    same batch/attempt (e.g. with the batch error) replaces that section
    instead of appending a duplicate copy.
    """
    draft_dir.mkdir(parents=True, exist_ok=True)
    raw_path = draft_dir / f"H3-batch-{batch:02d}-RESPONSE-attempt-{attempt:02d}.txt"
    _atomic_text_write(raw_path, raw)
    batch_line = f"Batch: {batch:02d}; attempt: {attempt:02d}"
    if job_id:
        batch_line += f"; job: {job_id}"
    if cache_key:
        batch_line += f"; cache: {cache_key[:12]}"
    lines = [
        "REVIEW-ONLY H3 DRAFT — NOT COMPLETE, NOT PUBLISHED",
        batch_line,
        "Returned model descriptions are preserved below. Only entries explicitly marked composed were independently validated.",
    ]
    if error:
        lines.append(f"Batch validation: rejected — {error}")
    try:
        parsed = _parse_json(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        parsed = None
    prompts = parsed.get("prompts", []) if isinstance(parsed, dict) else []
    parsed_ok = isinstance(parsed, dict) and isinstance(prompts, list)
    if not parsed_ok:
        lines.extend(("", "The response could not be parsed into beat records; the original returned text is preserved in the adjacent RESPONSE file."))
    by_beat: dict[int, dict[str, Any]] = {}
    duplicate_beats: set[int] = set()
    for item in prompts:
        if not isinstance(item, dict):
            continue
        beat = item.get("beat")
        if isinstance(beat, bool) or not isinstance(beat, int):
            continue
        if beat in by_beat:
            duplicate_beats.add(beat)
            continue
        by_beat[beat] = item
    ordered = list(requested_beats) if requested_beats is not None else sorted(by_beat)
    records: list[dict[str, Any]] = []
    prop_state: dict[str, list[dict[str, str]]] = {}
    for batch_position, beat in enumerate(ordered, 1):
        position = beat_positions.get(beat, batch_position) if beat_positions else batch_position
        item = by_beat.get(beat)
        if item is None:
            if parsed_ok:
                lines.extend(("", f"{position}. Beat {beat} — NEEDS REVIEW / NOT FULLY VALIDATED", "No record was returned for this beat; no description was invented.", "Record validation: missing beat record"))
                records.append({"beat": beat, "position": position, "status": "needs_review", "prompt": "", "content": "", "reason": "missing beat record", "batch": batch, "attempt": attempt})
            continue
        content = item.get("content")
        if not isinstance(content, str) or not content.strip():
            lines.extend(("", f"{position}. Beat {beat} — NEEDS REVIEW / NOT FULLY VALIDATED", "No readable English visual description was returned."))
            records.append({"beat": beat, "position": position, "status": "needs_review", "prompt": "", "content": "", "reason": "No readable English visual description was returned.", "batch": batch, "attempt": attempt})
            continue
        try:
            if beat in duplicate_beats:
                raise ValueError(f"beat {beat} has duplicate records in the response; ambiguous")
            decision = _validate_visibility(item, {"beat": beat}, bible,
                                            ambiguous_mode="ignore" if ambiguous_beats and beat in ambiguous_beats else "error")
            composed = _finalize_prompt(decision, bible, prop_state)
            prop_state = _apply_prop_changes(prop_state, decision["prop_state_changes"])
            lines.extend(("", f"{position}. Beat {beat} — COMPOSED FROM INDEPENDENTLY VALIDATED RECORD", composed))
            records.append({"beat": beat, "position": position, "status": "composed", "prompt": composed, "content": content.strip(), "reason": "", "batch": batch, "attempt": attempt})
        except ValueError as exc:
            lines.extend(("", f"{position}. Beat {beat} — NEEDS REVIEW / NOT FULLY VALIDATED", content.strip(), f"Record validation: {exc}"))
            records.append({"beat": beat, "position": position, "status": "needs_review", "prompt": content.strip(), "content": content.strip(), "reason": str(exc), "batch": batch, "attempt": attempt})
    section = "\n".join(lines)
    review_path = draft_dir / "REVIEW-DRAFT.txt"
    previous = review_path.read_text(encoding="utf-8") if review_path.is_file() else ""
    kept: list[str] = []
    for part in re.split(r"(?m)^(?=REVIEW-ONLY H3 DRAFT)", previous):
        if not part.strip():
            continue
        head = "\n".join(part.splitlines()[:4])
        if f"Batch: {batch:02d}; attempt: {attempt:02d}" in head:
            continue  # replaced by the fresh section below, never duplicated
        if job_id is not None and f"; job: {job_id}" not in head:
            continue  # belongs to another job (or predates job labelling): keep it out
        if cache_key and f"; cache: {cache_key[:12]}" not in head:
            continue  # stale fingerprint (e.g. different style): never mix into the new draft text
        kept.append(part.rstrip("\n"))
    kept.append(section)
    _atomic_text_write(review_path, "\n\n".join(kept) + "\n")
    if job_id and cache_key:
        _update_review_draft_sidecar(draft_dir, job_id=job_id, cache_key=cache_key, model=model,
                                     requested_beats=requested_beats, records=records, parsed_ok=parsed_ok,
                                     style_id=_bible_style_id(bible))
    return review_path


REVIEW_DRAFT_SIDECAR_NAME = "REVIEW-DRAFT.json"


def _update_review_draft_sidecar(draft_dir: Path, *, job_id: str, cache_key: str, model: str | None,
                                 requested_beats: list[int] | None, records: list[dict[str, Any]], parsed_ok: bool,
                                 style_id: str | None = None) -> None:
    """Keep REVIEW-DRAFT.json in sync with the latest attempt for its beats.

    The text draft stays human-readable; this structured sidecar is what the
    webpage reads, so the UI never has to parse prose. Records for replaced
    attempts are overwritten, and an unreadable response clears that batch."""
    path = draft_dir / REVIEW_DRAFT_SIDECAR_NAME
    by_beat: dict[int, dict[str, Any]] = {}
    if path.is_file():
        try:
            previous = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            previous = None
        if isinstance(previous, dict) and previous.get("job_id") == job_id and previous.get("cache_key") == cache_key:
            for record in previous.get("entries", []) if isinstance(previous.get("entries"), list) else []:
                if isinstance(record, dict) and isinstance(record.get("beat"), int) and not isinstance(record.get("beat"), bool):
                    by_beat[record["beat"]] = record
    replaced = list(requested_beats) if requested_beats is not None else [record["beat"] for record in records]
    for beat in replaced:
        by_beat.pop(beat, None)
    if parsed_ok:
        for record in records:
            by_beat[record["beat"]] = record
    entries = sorted(by_beat.values(), key=lambda record: (record.get("position", 0), record["beat"]))
    _atomic_text_write(path, json.dumps(
        {"job_id": job_id, "cache_key": cache_key, "prompt_version": PROMPT_VERSION,
         "mode": "live", "model": model, "style_id": style_id, "entries": entries}, ensure_ascii=False, indent=2) + "\n")


REVIEW_CONTINUE_NAME = "REVIEW-CONTINUE.json"


def _review_draft_batches(draft_dir: Path, *, job_id: str, cache_key: str,
                          requested_by_batch: dict[int, list[int]]) -> set[int]:
    """Batches already present, complete and current, in REVIEW-DRAFT.txt."""
    path = draft_dir / "REVIEW-DRAFT.txt"
    if not path.is_file():
        return set()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return set()
    found: set[int] = set()
    for section in re.split(r"(?m)^(?=REVIEW-ONLY H3 DRAFT)", text):
        head = "\n".join(section.splitlines()[:4])
        match = re.search(r"(?m)^Batch: (\d+); attempt: \d+; job: (\S+); cache: ([0-9a-f]+)$", head)
        if not match or match.group(2) != job_id or match.group(3) != cache_key[:12]:
            continue
        batch = int(match.group(1))
        requested = requested_by_batch.get(batch)
        entries = [int(beat) for beat in re.findall(r"(?m)^\d+\. Beat (\d+) —", section)]
        if requested is not None and entries == requested:
            found.add(batch)
    return found


def _load_review_continue(draft_dir: Path, *, job_id: str, cache_key: str) -> set[int]:
    path = draft_dir / REVIEW_CONTINUE_NAME
    if not path.is_file():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return set()
    if not isinstance(data, dict) or data.get("job_id") != job_id or data.get("cache_key") != cache_key or data.get("prompt_version") != PROMPT_VERSION:
        return set()
    reviewed = data.get("reviewed_batches")
    if not isinstance(reviewed, list) or any(isinstance(item, bool) or not isinstance(item, int) for item in reviewed):
        return set()
    return set(reviewed)


def _save_review_continue(draft_dir: Path, *, job_id: str, cache_key: str, reviewed_batches: set[int]) -> None:
    _atomic_text_write(draft_dir / REVIEW_CONTINUE_NAME, json.dumps(
        {"job_id": job_id, "cache_key": cache_key, "prompt_version": PROMPT_VERSION,
         "reviewed_batches": sorted(reviewed_batches)}, ensure_ascii=False, indent=2) + "\n")


AMBIGUITY_CHECK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["results"],
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["beat", "entity_id", "depicts"],
                "properties": {
                    "beat": {"type": "integer"},
                    "entity_id": {"type": "string"},
                    "depicts": {"type": "boolean"},
                },
            },
        },
    },
}


def _call(adapter: Any, job_id: str, prompt: str, *, response_schema: Any = None,
          max_output_tokens: int = 8000) -> str:
    schema = FLOW_RESPONSE_SCHEMA if response_schema is None else response_schema
    if isinstance(adapter, LLM):
        return adapter.generate(job_id, "flow_prompts", prompt, json_mode=True,
                                response_schema=schema, max_output_tokens=max_output_tokens, thinking_budget=0).text
    generate = getattr(adapter, "generate", None)
    if not callable(generate):
        raise TypeError("Flow prompt adapter must provide generate")
    try:
        params = inspect.signature(generate).parameters
        positional = [p for p in params.values() if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    except (TypeError, ValueError):
        positional = []
    if len(positional) >= 3:
        response = generate(job_id, "flow_prompts", prompt, json_mode=True, response_schema=schema)
    else:
        response = generate(prompt, json_mode=True, response_schema=schema)
    if isinstance(response, str):
        return response
    if isinstance(response, dict):
        return str(response.get("text", ""))
    text = getattr(response, "text", None)
    if isinstance(text, str):
        return text
    raise ValueError("Flow prompt adapter returned no text")


def _check_ambiguous_mentions(adapter: Any, job_id: str, items: list[dict[str, Any]]) -> dict[tuple[int, str], bool]:
    """One batched LLM second check for weak unselected-entity matches.

    Items are collector dicts from _validate_visibility (beat, kind,
    entity_id, entity_description, content). Returns {(beat, entity_id):
    depicts} — keyed per mention, not per beat, so two mentions on the
    same beat cannot overwrite each other's verdict (Task 004 beat-5
    root cause). Raises on any transport/parse failure — callers then
    flag mentions as unverified (distinctly), never crash. Kept behind
    this small function so the model/provider for checks can be changed
    without touching callers; calls go through the same adapter plumbing
    (and accounting) as batch generation. Cost: at most one extra call
    per episode, only when at least one beat is ambiguous."""
    if not items:
        return {}
    payload = [{"beat": item["beat"], "entity_id": item["entity_id"], "entity_kind": item["kind"],
                "entity_description": item["entity_description"], "scene_description": item["content"]}
               for item in items]
    prompt = (
        "For each item below, answer yes or no: does this scene description actually depict "
        "the entity described? A shared generic word (for example a colour, a mood or a common "
        "noun) is not enough — answer yes only if the description actually shows that entity. "
        "Mood, atmosphere or abstract theme words alone (calm, peaceful, organized, hopeful...) "
        "never count as depicting a character; answer no unless a figure matching the entity "
        "description is visibly present. Judge each item's entity independently, even when "
        "several items share the same beat.\n"
        f"ITEMS = {json.dumps(payload, ensure_ascii=False)}\n"
        'Return JSON only as {"results": [{"beat": number, "entity_id": string, "depicts": true|false}]} '
        "with one result per item, echoing its beat and entity_id."
    )
    raw = _call(adapter, job_id, prompt, response_schema=AMBIGUITY_CHECK_SCHEMA, max_output_tokens=1000)
    parsed = _parse_json(raw)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("results"), list):
        raise ValueError("ambiguity check response must contain a results list")
    verdicts: dict[tuple[int, str], bool] = {}
    for result in parsed["results"]:
        if not isinstance(result, dict):
            continue
        beat = result.get("beat")
        depicts = result.get("depicts")
        entity_id = result.get("entity_id")
        if isinstance(beat, bool) or not isinstance(beat, int) or not isinstance(depicts, bool):
            continue
        verdicts[(beat, entity_id if isinstance(entity_id, str) else "")] = depicts
    if not verdicts:
        raise ValueError("ambiguity check returned no usable verdicts")
    return verdicts


def _validate_batch(raw: Any, requested: list[int], bible: dict[str, Any], *, ambiguous_mode: str = "error") -> list[dict[str, Any]]:
    if not isinstance(raw, dict) or not isinstance(raw.get("prompts"), list):
        raise ValueError("Flow prompt response must contain a prompts list")
    prompts = raw["prompts"]
    if len(prompts) != len(requested):
        raise ValueError("Flow prompt response count does not match the requested batch")
    by_beat: dict[int, dict[str, Any]] = {}
    for item in prompts:
        if not isinstance(item, dict) or isinstance(item.get("beat"), bool) or not isinstance(item.get("beat"), int):
            raise ValueError("Flow prompt response has an invalid beat ID")
        if item["beat"] in by_beat:
            raise ValueError("Flow prompt response has duplicate beat IDs")
        by_beat[item["beat"]] = item
    if set(by_beat) != set(requested):
        raise ValueError("Flow prompt response beat IDs do not match the requested batch")
    validated: dict[int, dict[str, Any]] = {}
    for number, item in by_beat.items():
        validated[number] = _validate_visibility(item, {"beat": number}, bible, ambiguous_mode=ambiguous_mode)
    return [{"beat": number, **validated[number]} for number in requested]


def _bible_style_id(bible: Any) -> str:
    """The one unified style ID; legacy preset IDs are ignored, never fatal."""
    return STYLE_ID


def _style_fields(bible: Any = None) -> dict[str, Any]:
    return {"style_id": STYLE_ID, "style_version": STYLE_VERSION}


def _cache_key(script: str, genres: list[str], beats: dict[str, Any], bible: dict[str, Any], model: str, mode: str) -> str:
    payload = {"script": script, "genres": genres, "beats": beats, "story_bible": bible,
               "model": model, "mode": mode, "prompt_version": PROMPT_VERSION,
               "style_id": STYLE_ID, "style_version": STYLE_VERSION}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def read_flow_prompts_for_job(job_folder: Path, *, config: dict[str, Any] | None = None, mode: str | None = None) -> dict[str, Any]:
    """Return a complete, current prompt view joined to validated beat timings."""
    folder = Path(job_folder)
    script, genres, job, beats, bible = _input(folder)
    config = dict(config or settings())
    output = folder / "voice_job" / OUTPUT_NAME
    try:
        artifact = read_json(output)
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        return {"ready": False, "error": "Flow prompt output is missing or invalid."}
    if not isinstance(artifact, dict):
        return {"ready": False, "error": "Flow prompt output is missing or invalid."}
    artifact_mode = artifact.get("mode")
    if artifact_mode not in {"live", "stub"}:
        return {"ready": False, "error": "Flow prompt output has no valid generation mode."}
    artifact_model = artifact.get("model")
    if not isinstance(artifact_model, str) or not artifact_model.strip():
        return {"ready": False, "error": "Flow prompt output has no valid model metadata."}
    # Read the mode/model from the published artifact, not the global default.
    # This keeps a valid job-scoped live result visible without making reads
    # trigger generation or relabeling an existing stub result.
    mode_name = artifact_mode
    model = artifact_model
    key = _cache_key(script, genres, beats, bible, model, mode_name)
    # Strict unified fingerprint: legacy preset artifacts (old prompt/style
    # versions, old cache keys) read back as stale instead of crashing or
    # being exposed as fresh results.
    if artifact.get("cache_key") != key:
        return {"ready": False, "error": "Flow prompt output is stale for the current inputs or mode."}
    expected = [item["beat"] for item in beats["beats"]]
    batches = artifact.get("batches")
    if not isinstance(batches, list) or (artifact.get("completed_batches") != len(batches) or len(batches) != (len(expected) + BATCH_SIZE - 1) // BATCH_SIZE
            or any(not isinstance(batch, dict) or batch.get("status") != "completed" for batch in batches)):
        return {"ready": False, "error": "Flow prompt output is incomplete."}
    prompts = [item for batch in batches for item in batch.get("prompts", []) if isinstance(batch.get("prompts"), list)]
    if [item.get("beat") for item in prompts] != expected or any(not isinstance(item, dict) or not isinstance(item.get("prompt"), str) or not item["prompt"].strip() for item in prompts):
        return {"ready": False, "error": "Flow prompt output does not match the current beats."}
    entries = []
    for beat, item in zip(beats["beats"], prompts):
        entries.append({"beat": beat["beat"], "start_seconds": beat["start_seconds"], "end_seconds": beat["end_seconds"], "text": beat["text"], "prompt": item["prompt"]})
    return {"ready": True, "mode": mode_name, "model": model, "total_beats": len(entries), "entries": entries,
            "style_id": STYLE_ID, "style_version": STYLE_VERSION}


def read_review_draft_for_job(job_folder: Path, *, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return the structured live review draft for the current exact inputs.

    Wrong-job, stale or partly-written sidecars are rejected wholesale:
    job id, live mode, model and the full inputs cache key must all match,
    and every entry beat/position must match the current beats order.
    """
    folder = Path(job_folder)
    empty: dict[str, Any] = {"ready": False, "draft_ready": False, "source": "review_draft", "entries": [], "available_beats": 0, "reviewed_batches": []}
    try:
        script, genres, job, beats, bible = _input(folder)
    except (ValueError, FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        return {**empty, "error": "beats/story bible not available"}
    total_beats = len(beats["beats"])
    total_batches = (total_beats + BATCH_SIZE - 1) // BATCH_SIZE if total_beats else 0
    base = {**empty, "mode": "live", "total_beats": total_beats, "total_batches": total_batches}
    draft_dir = folder / "voice_job" / "h3_review"
    sidecar_path = draft_dir / REVIEW_DRAFT_SIDECAR_NAME
    if not sidecar_path.is_file() or not (draft_dir / "REVIEW-DRAFT.txt").is_file():
        return base
    if bible.get("mode") not in (None, "live"):
        return {**base, "error": "story bible is not live"}
    try:
        sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return base
    if not isinstance(sidecar, dict) or sidecar.get("job_id") != job["id"] or sidecar.get("mode") != "live":
        return base
    model = sidecar.get("model")
    if not isinstance(model, str) or not model.strip():
        return base
    key = _cache_key(script, genres, beats, bible, model, "live")
    if sidecar.get("cache_key") != key or sidecar.get("prompt_version") != PROMPT_VERSION:
        return {**base, "error": "review draft is stale for the current inputs"}
    records = sidecar.get("entries")
    if not isinstance(records, list) or not records:
        return base
    beats_by_number = {item["beat"]: item for item in beats["beats"]}
    expected_position = {item["beat"]: index + 1 for index, item in enumerate(beats["beats"])}
    entries: list[dict[str, Any]] = []
    seen: set[int] = set()
    for record in records:
        if not isinstance(record, dict):
            return base
        beat = record.get("beat")
        if isinstance(beat, bool) or not isinstance(beat, int) or beat in seen or beat not in beats_by_number:
            return base
        if record.get("position") != expected_position[beat]:
            return base
        status = record.get("status")
        prompt = record.get("prompt")
        if status not in {"composed", "needs_review"} or not isinstance(prompt, str):
            return base
        seen.add(beat)
        timing = beats_by_number[beat]
        entries.append({"beat": beat, "start_seconds": timing["start_seconds"], "end_seconds": timing["end_seconds"],
                        "text": timing["text"], "prompt": prompt, "status": status,
                        "reason": str(record.get("reason") or ""), "batch": record.get("batch")})
    entries.sort(key=lambda entry: entry["beat"])
    requested_by_batch = {start // BATCH_SIZE + 1: [item["beat"] for item in beats["beats"][start:start + BATCH_SIZE]] for start in range(0, total_beats, BATCH_SIZE)}
    reviewed = _review_draft_batches(draft_dir, job_id=job["id"], cache_key=key, requested_by_batch=requested_by_batch)
    return {**base, "draft_ready": True, "model": model, "style_id": STYLE_ID, "style_version": STYLE_VERSION, "entries": entries, "available_beats": len(entries),
            "reviewed_batches": sorted(reviewed), "draft_complete_batches": len(reviewed),
            "draft_complete": reviewed >= set(range(1, total_batches + 1))}


def _live_bible_valid(script: str, genres: list[str], bible: Any, model: str,
                      **_ignored: Any) -> bool:
    """True only for a live bible from this unified H2 system.

    Legacy preset bibles simply report False (H2 needed) instead of
    failing; any legacy style argument is ignored.
    """
    if not isinstance(bible, dict) or bible.get("mode") != "live":
        return False
    base = {"script": script, "genres": genres, "model": model, "mode": "live",
            "prompt_version": STORY_BIBLE_PROMPT_VERSION, "style_version": STYLE_VERSION,
            "style_id": STYLE_ID}
    candidates = {hashlib.sha256(json.dumps(base, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()}
    if not genres:  # script-only H2 caches carry genre_mode=auto
        candidates.add(hashlib.sha256(json.dumps({**base, "genre_mode": "auto"}, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest())
    if (bible.get("cache_key") not in candidates
            or bible.get("prompt_version") != STORY_BIBLE_PROMPT_VERSION
            or bible.get("style_version") != STYLE_VERSION):
        return False
    try:
        validate_story_bible(bible)
    except Exception:
        return False
    return True


def live_flow_status(job_folder: Path, *, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Cheap, call-free summary for the webpage live-generation action.

    Reads only local files. ``remaining_batches`` counts batches not yet in
    a valid live review draft; if a live H2 bible must be (re)generated,
    every batch remains because the H3 cache fingerprint will change.
    """
    folder = Path(job_folder)
    config = dict(config or settings())
    model = str(config.get("model", "gemini-2.5-flash"))
    status: dict[str, Any] = {"model": model, "beats_available": False, "total_beats": 0, "total_batches": 0,
                              "available_beats": 0, "reviewed_batches": [], "remaining_batches": 0,
                              "h2_needed": True, "h2_live_valid": False, "official_ready": False,
                              "official_mode": None, "draft_ready": False, "draft": None, "error": None,
                              "style_id": STYLE_ID, "style_version": STYLE_VERSION,
                              "visual_bible_status": "none", "visual_bible_approved": False,
                              "visual_bible_needed": True}
    try:
        job = read_json(folder / "job.json")
        beats = read_json(folder / "voice_job" / "beats.json")
    except (OSError, ValueError, json.JSONDecodeError, UnicodeDecodeError):
        return {**status, "error": "job/beats not available"}
    beat_rows = beats.get("beats") if isinstance(beats, dict) else None
    if not isinstance(beat_rows, list) or not beat_rows:
        return {**status, "error": "beats not available"}
    total = len(beat_rows)
    total_batches = (total + BATCH_SIZE - 1) // BATCH_SIZE
    status.update({"beats_available": True, "total_beats": total, "total_batches": total_batches, "remaining_batches": total_batches})
    try:
        bible = read_json(folder / "voice_job" / "story_bible.json")
    except (OSError, ValueError, json.JSONDecodeError, UnicodeDecodeError):
        bible = None
    inputs = job.get("input") if isinstance(job, dict) else None
    script = inputs.get("script") if isinstance(inputs, dict) else None
    genres = [item.strip() for item in inputs.get("genres", []) if isinstance(item, str) and item.strip()] if isinstance(inputs, dict) else []
    # Legacy saved flow_style selections in job.json are ignored entirely.
    bible_valid = bool(script and _live_bible_valid(script, genres, bible, model))
    status.update({"h2_live_valid": bible_valid, "h2_needed": not bible_valid})
    try:
        vb = get_visual_bible_for_job(folder)
        status.update(visual_bible_status=vb.get("status", "none"),
                      visual_bible_approved=vb.get("status") == "approved",
                      visual_bible_needed=vb.get("status") != "approved")
    except Exception:
        pass  # status reporting must never break the UI
    try:
        official = read_flow_prompts_for_job(folder, config=config)
    except Exception:
        official = {"ready": False}  # e.g. Visual Bible not proposed yet
    status.update({"official_ready": bool(official.get("ready")), "official_mode": official.get("mode")})
    if official.get("ready") and official.get("mode") == "live":
        status.update({"remaining_batches": 0, "available_beats": total, "reviewed_batches": list(range(1, total_batches + 1))})
        return status
    # A readable draft stays visible when its cache still matches the
    # bible on disk. If H2 must be regenerated first, every batch remains.
    draft = read_review_draft_for_job(folder, config=config)
    if draft.get("draft_ready"):
        status.update({"draft_ready": True, "draft": draft, "available_beats": len(draft.get("entries", [])),
                       "reviewed_batches": draft.get("reviewed_batches", [])})
        if bible_valid:
            status["remaining_batches"] = total_batches - len(draft.get("reviewed_batches", []))
    return status


def export_flow_prompts(view: dict[str, Any]) -> str:
    """One plain-text file with every prompt in beat order, its timing and
    (when available) the Burmese narration line above the prompt text."""
    if not view.get("ready"):
        raise ValueError(view.get("error") or "Flow prompt output is not ready.")
    blocks = []
    for entry in view["entries"]:
        lines = []
        try:
            lines.append(f"Beat {entry['beat']} ({float(entry['start_seconds']):.2f}-{float(entry['end_seconds']):.2f}s)")
        except (KeyError, TypeError, ValueError):
            lines.append(f"Beat {entry['beat']}")
        narration = str(entry.get("text") or "").strip()
        if narration:
            lines.append(f"Narration: {narration}")
        lines.append(str(entry["prompt"]))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n"


def build_flow_prompts_for_job(job_folder: Path, *, adapter: Any = None,
                               config: dict[str, Any] | None = None,
                               mode: str | None = None,
                               max_batches: int | None = None,
                               checkpoint_path: Path | None = None,
                               review_draft_dir: Path | None = None,
                               continue_from_review_draft: bool = False) -> dict[str, Any]:
    """Write or resume sequential batches in ``voice_job/flow_prompts.json``.

    ``max_batches`` is an absolute batch boundary for preview checkpoints. When
    set, partial output is written to ``checkpoint_path`` (or a separate default
    preview path) and never replaces the complete job artifact.

    ``continue_from_review_draft`` is the explicit "user has read the draft"
    path: batches already present (complete, current, same job) in the
    cumulative REVIEW-DRAFT.txt are not regenerated. It only appends the
    next unread batches to that draft, never writes the official artifact,
    and never relabels a flagged entry as validated.
    """
    if max_batches is not None and (isinstance(max_batches, bool) or max_batches < 1):
        raise ValueError("max_batches must be a positive integer")
    if continue_from_review_draft and max_batches is not None:
        raise ValueError("continue_from_review_draft cannot be combined with max_batches")
    folder = Path(job_folder)
    config = dict(config or settings())
    validation_retries = max(0, int(config.get("flow_validation_retries", 1)))
    live = (mode or ("live" if not config.get("stub_mode", True) else "stub")) == "live"
    # Visual Bible is automatic (Task 005): when the job has none yet,
    # generate it first as part of this same confirmed run, then continue
    # to beat prompts. An existing bible file is reused exactly as-is —
    # never regenerated here, and its approval state never blocks.
    if not (folder / "voice_job" / "story_bible.json").is_file():
        try:
            build_story_bible_for_job(folder, adapter=adapter, config=config,
                                     mode="live" if live else "stub")
        except Exception as exc:
            raise ValueError(
                "ပုံဖော်ရန် လိုအပ်သော အချက်အလက်ဖိုင် (Visual Bible) ကို အလိုအလျောက် မဖန်တီးနိုင်ပါ။ "
                f"အင်တာနက်ချိတ်ဆက်မှု (သို့မဟုတ်) Gemini အခြေအနေကို စစ်ဆေးပြီး ထပ်ကြိုးစားပါ။ ({exc})") from exc
    script, genres, job, beats, bible = _input(folder)
    mode_name = "live" if live else "stub"
    model = str(config.get("model", "gemini-2.5-flash" if live else "stub"))
    key = _cache_key(script, genres, beats, bible, model, mode_name)
    style_fields = _style_fields(bible)
    output = folder / "voice_job" / OUTPUT_NAME
    preview = max_batches is not None
    checkpoint = Path(checkpoint_path) if checkpoint_path is not None else folder / "voice_job" / "flow_prompts.preview.json"
    review_dir = Path(review_draft_dir) if review_draft_dir is not None else folder / "voice_job" / "h3_review"
    artifact_path = checkpoint if preview else output
    if continue_from_review_draft and not live:
        raise ValueError("continue_from_review_draft requires live mode")
    total = len(beats["beats"])
    total_batches = (total + BATCH_SIZE - 1) // BATCH_SIZE
    requested_by_batch = {start // BATCH_SIZE + 1: [item["beat"] for item in beats["beats"][start:start + BATCH_SIZE]]
                          for start in range(0, total, BATCH_SIZE)}
    reviewed_batches: set[int] = set()
    if continue_from_review_draft:
        reviewed_batches = _load_review_continue(review_dir, job_id=job["id"], cache_key=key) | _review_draft_batches(
            review_dir, job_id=job["id"], cache_key=key, requested_by_batch=requested_by_batch)
        if reviewed_batches >= set(range(1, total_batches + 1)) and (review_dir / "REVIEW-DRAFT.txt").is_file():
            return {"job_id": job["id"], "cache_key": key, "prompt_version": PROMPT_VERSION,
                    "mode": mode_name, "model": model, "total_beats": total, **style_fields,
                    "completed_batches": 0, "batches": [], "official_output_written": False,
                    "review_draft_path": str(review_dir / "REVIEW-DRAFT.txt"),
                    "review_draft_complete": True, "reviewed_batches": sorted(reviewed_batches)}
    batch_limit = min(total_batches, max_batches) if max_batches is not None else total_batches
    existing: dict[str, Any] | None = None
    if artifact_path.is_file():
        try:
            candidate = read_json(artifact_path)
            if isinstance(candidate, dict) and candidate.get("cache_key") == key and candidate.get("mode") == mode_name and candidate.get("model") == model:
                existing = candidate
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            existing = None
    completed: dict[int, dict[str, Any]] = {}
    if existing:
        for batch in existing.get("batches", []):
            if isinstance(batch, dict) and batch.get("status") == "completed":
                completed[int(batch["batch"])] = batch
        if preview and 1 in completed and [p.get("beat") for p in completed[1].get("prompts", [])] == [item["beat"] for item in beats["beats"][:BATCH_SIZE]]:
            return existing
    prop_state: dict[str, list[dict[str, str]]] = {}
    batches: list[dict[str, Any]] = []
    # Weak unselected-entity matches collected across the whole episode and
    # resolved with ONE batched LLM check after generation (Task 003).
    ambiguous_mentions: list[dict[str, Any]] = []
    raw_by_batch: dict[int, tuple[int, str]] = {}
    for start in range(0, total, BATCH_SIZE):
        batch_number = start // BATCH_SIZE + 1
        if batch_number > batch_limit:
            break
        selected = beats["beats"][start:start + BATCH_SIZE]
        requested = [item["beat"] for item in selected]
        if continue_from_review_draft and batch_number in reviewed_batches:
            continue  # already read in the cumulative draft: do not pay to regenerate it
        if batch_number in completed and [p.get("beat") for p in completed[batch_number].get("prompts", [])] == requested:
            batches.append(completed[batch_number])
            prop_state = {key: [dict(item) for item in value] for key, value in completed[batch_number].get("state_after", {}).items()}
            continue
        state = {"job_id": job["id"], "cache_key": key, "prompt_version": PROMPT_VERSION,
                 "mode": mode_name, "model": model, "total_beats": total, **style_fields,
                 "completed_batches": len(batches), "batches": batches}
        if not continue_from_review_draft and not (live and validation_retries == 0 and artifact_path.is_file()):
            write_json(artifact_path, state)
        if live:
            if adapter is None:
                raise RuntimeError("live Flow prompt generation requires an adapter")
            continuity = _continuity_context(batches, {item["beat"]: item for item in beats["beats"]})
            request_prompt = _batch_prompt(selected, bible, genres, continuity, prop_state)
            prompts = None
            feedback = None
            for attempt in range(validation_retries + 1):
                raw = ""
                try:
                    raw = _call(adapter, job["id"], request_prompt)
                    _write_review_draft(review_dir, batch=batch_number, attempt=attempt + 1, raw=raw, bible=bible, job_id=job["id"], requested_beats=requested, cache_key=key, model=model, beat_positions={item["beat"]: index + 1 for index, item in enumerate(beats["beats"])})
                    supplied = _validate_batch(_parse_json(raw), requested, bible, ambiguous_mode="collect")
                    finalized = []
                    batch_state = {key: [dict(item) for item in value] for key, value in prop_state.items()}
                    for beat, item in zip(selected, supplied):
                        item["prop_state_changes"] = _validate_prop_changes(item["prop_state_changes"], bible, beat["beat"])
                        batch_state = _apply_prop_changes(batch_state, item["prop_state_changes"])
                        decision = _validate_visibility(item, beat, bible, ambiguous_mode="collect")
                        for mention in decision.pop("_ambiguous_mentions", []):
                            ambiguous_mentions.append({**mention, "batch": batch_number})
                        prompt = _finalize_prompt(decision, bible, batch_state)
                        finalized.append({"beat": item["beat"], "prompt": prompt, "shot_type": decision["shot_type"], "prop_state_changes": item["prop_state_changes"]})
                    prior = [item for batch in batches for item in batch.get("prompts", [])]
                    _validate_repeated_shots(finalized, prior)
                    _validate_shot_sequence([*prior[-2:], *finalized])
                    prompts = finalized
                    next_state = batch_state
                    raw_by_batch[batch_number] = (attempt + 1, raw)
                    break
                except ValueError as exc:
                    if raw:
                        _write_review_draft(review_dir, batch=batch_number, attempt=attempt + 1, raw=raw, bible=bible, error=str(exc), job_id=job["id"], requested_beats=requested, cache_key=key, model=model, beat_positions={item["beat"]: index + 1 for index, item in enumerate(beats["beats"])})
                    if attempt >= validation_retries:
                        if continue_from_review_draft:
                            try:
                                parseable = isinstance(_parse_json(raw), dict) and isinstance(_parse_json(raw).get("prompts"), list)
                            except (TypeError, ValueError):
                                parseable = False
                            if parseable:  # unreadable responses stay retryable, never silently reviewed
                                reviewed_batches.add(batch_number)
                                _save_review_continue(review_dir, job_id=job["id"], cache_key=key, reviewed_batches=reviewed_batches)
                        raise
                    feedback = str(exc)
                    request_prompt = _batch_prompt(selected, bible, genres, continuity, prop_state, feedback)
            if prompts is None:
                raise ValueError("Flow prompt batch was not accepted")
            if continue_from_review_draft:
                reviewed_batches.add(batch_number)
                _save_review_continue(review_dir, job_id=job["id"], cache_key=key, reviewed_batches=reviewed_batches)
        else:
            prompts = []
            for beat in selected:
                # Offline stub: alternate environment/metaphor so the locked
                # shot grammar (never the same type twice in a row) holds
                # without inventing characters or props the bible lacks.
                stub_shot = "environment" if beat["beat"] % 2 else "metaphor"
                decision = {
                    "scene_id": bible["scenes"][0]["id"],
                    "location_id": bible["scenes"][0]["location_id"],
                    "visible_location_feature_ids": [],
                    "shot_type": stub_shot,
                    "visible_character_ids": [],
                    "visible_prop_ids": [],
                    "prop_state_changes": [],
                    "content": (f"Offline sample: the story setting for beat {beat['beat']} in clean detail." if stub_shot == "environment"
                                else f"Offline sample: a glowing memory orb drifting for beat {beat['beat']} as a quiet inner-state metaphor."),
                }
                prompt = _finalize_prompt(decision, bible, prop_state)
                prompts.append({"beat": beat["beat"], "prompt": prompt, "shot_type": decision["shot_type"]})
            prior = [item for batch in batches for item in batch.get("prompts", [])]
            _validate_repeated_shots(prompts, prior)
            _validate_shot_sequence([*prior[-2:], *prompts])
        if live:
            prop_state = next_state
        batches.append({"batch": batch_number, "start_beat": requested[0], "end_beat": requested[-1],
                        "status": "completed", "prompts": prompts, "state_after": prop_state})
        if not continue_from_review_draft:
            write_json(artifact_path, {"job_id": job["id"], "cache_key": key, "prompt_version": PROMPT_VERSION,
                                "mode": mode_name, "model": model, "total_beats": total, **style_fields,
                                "completed_batches": len(batches), "batches": batches})
    if live and ambiguous_mentions and adapter is not None:
        # One batched LLM second check for every ambiguous beat in this run.
        # Confirmed (or check failed/missing verdict) -> flag with the
        # existing review message; denied -> clear the draft flag. This
        # must never block or crash generation.
        try:
            verdicts = _check_ambiguous_mentions(adapter, job["id"], ambiguous_mentions)
        except Exception:
            verdicts = {}
        denied_by_batch: dict[int, set[int]] = {}
        for mention in ambiguous_mentions:
            verdict = verdicts.get((mention["beat"], mention["entity_id"]), verdicts.get((mention["beat"], "")))
            if verdict is True:
                reason = mention["message"]  # checker confirmed the mention
            elif verdict is False:
                denied_by_batch.setdefault(mention["batch"], set()).add(mention["beat"])
                continue
            else:  # checker failed or gave no verdict for this mention
                reason = mention["message"] + " (ambiguous mention — checker could not verify; review manually)"
            for batch in batches:
                for entry in batch.get("prompts", []):
                    if entry.get("beat") == mention["beat"]:
                        entry["status"] = "needs_review"
                        entry["reason"] = reason
        for denied_batch, denied_beats in denied_by_batch.items():
            if denied_batch in raw_by_batch:
                attempt_no, raw_text = raw_by_batch[denied_batch]
                _write_review_draft(review_dir, batch=denied_batch, attempt=attempt_no, raw=raw_text,
                                    bible=bible, job_id=job["id"],
                                    requested_beats=requested_by_batch[denied_batch], cache_key=key,
                                    model=model,
                                    beat_positions={item["beat"]: index + 1 for index, item in enumerate(beats["beats"])},
                                    ambiguous_beats=denied_beats)
    if continue_from_review_draft:
        return {"job_id": job["id"], "cache_key": key, "prompt_version": PROMPT_VERSION,
                "mode": mode_name, "model": model, "total_beats": total, **style_fields,
                "completed_batches": len(batches), "batches": batches, "official_output_written": False,
                "review_draft_path": str(review_dir / "REVIEW-DRAFT.txt"),
                "review_draft_complete": reviewed_batches >= set(range(1, total_batches + 1)),
                "reviewed_batches": sorted(reviewed_batches)}
    result = {"job_id": job["id"], "cache_key": key, "prompt_version": PROMPT_VERSION,
              "mode": mode_name, "model": model, "total_beats": total, **style_fields,
              "completed_batches": len(batches), "batches": batches}
    write_json(artifact_path, result)
    return result
