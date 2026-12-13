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
from .story_bible import STYLE_PRESETS, _validate as validate_story_bible
from .settings import settings

PROMPT_VERSION = "h3-flow-prompts-v5"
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
                    "shot_type": {"type": "string", "enum": ["character", "object", "environment"]},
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
    if not isinstance(genres, list) or not genres or any(not isinstance(item, str) or not item.strip() for item in genres):
        raise ValueError("job genres must not be blank")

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


def _style_header(bible: dict[str, Any]) -> str:
    style = bible["style"]
    preset = STYLE_PRESETS[style["id"]]
    return " ".join((
        preset.rstrip(" ."),
        "16:9 landscape still image.",
        f"Palette: {style['palette'].rstrip(' .')}.",
        f"Lighting: {style['lighting'].rstrip(' .')}.",
        f"Background guidance: {style['background'].rstrip(' .')}.",
    ))


def _monochrome_details(text: str, style_id: str) -> str:
    if style_id != "A1":
        return text
    text = re.sub(r"\b(?:red|blue|green|yellow|orange|purple|pink|brown)\s+", "", text, flags=re.IGNORECASE)
    return text.rstrip(" .") + "; preserve identity through shape, silhouette, pattern, or tonal contrast, not colour accents"


def _entity_terms(value: str) -> set[str]:
    stopwords = {"the", "old", "small", "a", "an", "with", "and", "on", "at", "in", "of", "to"}
    return {term.casefold() for term in re.findall(r"[A-Za-z0-9_]+", value) if len(term) >= 3 and term.casefold() not in stopwords}


def _mentions_unselected(content: str, selected: set[str], entities: list[dict[str, Any]], name_key: str) -> str | None:
    content_terms = _entity_terms(content)
    for entity in entities:
        if entity["id"] in selected:
            continue
        terms = _entity_terms(f"{entity.get(name_key, '')} {entity.get('appearance_en', '')}")
        if content_terms & terms:
            return entity["id"]
    return None


def _scene_feature_ids(scene: dict[str, Any], location: dict[str, Any]) -> list[str]:
    return [f"{scene['id']}:{index}" for index, _feature in enumerate(location["features_en"])]


def _feature_error(beat: int, scene_id: str, location_id: str, rejected: list[str], allowed: list[str]) -> ValueError:
    return ValueError(
        f"beat {beat} scene {scene_id} location {location_id} references an unknown location feature; "
        f"rejected feature IDs: {rejected}; allowed feature IDs: {allowed}"
    )


def _validate_visibility(item: dict[str, Any], beat: dict[str, Any], bible: dict[str, Any]) -> dict[str, Any]:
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
    if shot_type not in {"character", "object", "environment"}:
        raise ValueError(f"beat {beat['beat']} has an invalid shot_type")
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
    if shot_type == "character" and not character_ids:
        raise ValueError(f"beat {beat['beat']} character shot has no visible character")
    if shot_type == "object" and (not prop_ids or character_ids):
        raise ValueError(f"beat {beat['beat']} object shot has conflicting visibility")
    if shot_type == "environment" and (character_ids or prop_ids):
        raise ValueError(f"beat {beat['beat']} environment shot has conflicting visibility")
    unselected_character = _mentions_unselected(content, set(character_ids), bible["characters"], "id")
    if unselected_character:
        raise ValueError(f"beat {beat['beat']} content mentions unselected character {unselected_character}")
    unselected_prop = _mentions_unselected(content, set(prop_ids), bible["props"], "name")
    if unselected_prop:
        raise ValueError(f"beat {beat['beat']} content mentions unselected prop {unselected_prop}")
    return {"scene_id": scene_id, "location_id": scene["location_id"], "visible_location_feature_ids": feature_ids, "shot_type": shot_type, "visible_character_ids": character_ids, "visible_prop_ids": prop_ids, "prop_state_changes": _validate_prop_changes(item.get("prop_state_changes"), bible, beat["beat"]), "content": content.strip()}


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


def _finalize_prompt(decision: dict[str, Any], bible: dict[str, Any], prop_state: dict[str, list[dict[str, str]]]) -> str:
    characters = {item["id"]: item for item in bible["characters"]}
    props = {item["id"]: item for item in bible["props"]}
    locations = {item["id"]: item for item in bible["locations"]}
    location = locations[decision["location_id"]]
    visible_features = [location["features_en"][int(identifier.rsplit(":", 1)[1])] for identifier in decision["visible_location_feature_ids"]]
    location_text = f"Location: {location['name']}. Visible defining features: {'; '.join(visible_features)}." if visible_features else f"Location: {location['name']}."
    if decision["shot_type"] == "character":
        details = " ".join(_monochrome_details(characters[identifier]["appearance_en"], bible["style"]["id"]) for identifier in decision["visible_character_ids"])
        subject = f"Visible stick figure character details: {details}."
    elif decision["shot_type"] == "object":
        details = "; ".join(f"{props[identifier]['name']}: {props[identifier]['appearance_en'].rstrip(' .')}" for identifier in decision["visible_prop_ids"])
        states = "; ".join(f"{item['name']}: {item['value']}" for identifier in decision["visible_prop_ids"] for item in prop_state.get(identifier, []))
        state_text = f" Established state: {states}." if states else ""
        subject = f"Object-only shot. Show only these visible objects: {details}.{state_text} Nobody visible, no hands, and no other person."
    else:
        subject = "Environment-only shot. Show the setting with no visible characters, props, hands, or people."
    content = decision["content"].strip().rstrip(" .")
    return f"{_style_header(bible)} {location_text} {subject} {content}. no text, no letters, no numbers, no watermark"

    props = {item["id"]: item for item in bible["props"]}
    locations = {item["id"]: item for item in bible["locations"]}
    location = locations[decision["location_id"]]
    visible_features = [location["features_en"][int(identifier.rsplit(":", 1)[1])] for identifier in decision["visible_location_feature_ids"]]
    location_text = f"Location: {location['name']}. Visible defining features: {'; '.join(visible_features)}." if visible_features else f"Location: {location['name']}."
    if decision["shot_type"] == "character":
        details = " ".join(
            _monochrome_details(characters[identifier]["appearance_en"], bible["style"]["id"])
            for identifier in decision["visible_character_ids"]
        )
        subject = f"Visible stick figure character details: {details}."
    elif decision["shot_type"] == "object":
        details = "; ".join(
            f"{props[identifier]['name']}: {props[identifier]['appearance_en'].rstrip(' .')}"
            for identifier in decision["visible_prop_ids"]
        )
        subject = f"Object-only shot. Show only these visible objects: {details}. Nobody visible, no hands, and no other person."
    else:
        subject = "Environment-only shot. Show the setting with no visible characters, props, hands, or people."
    ending = "no text, no letters, no numbers, no watermark"
    content = decision["content"].strip().rstrip(" .")
    return f"{_style_header(bible)} {location_text} {subject} {content}. {ending}"


def _shot_key(prompt: str) -> str:
    return " ".join(prompt.lower().split())


def _continuity_context(batches: list[dict[str, Any]], beat_by_number: dict[int, dict[str, Any]]) -> list[dict[str, str | int]]:
    accepted = [item for batch in batches for item in batch.get("prompts", [])]
    return [
        {"beat": item["beat"], "summary": item["prompt"]}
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


def _batch_prompt(beats: list[dict[str, Any]], bible: dict[str, Any], genres: list[str], continuity: list[dict[str, Any]] | None = None, prop_state: dict[str, list[dict[str, str]]] | None = None, feedback: str | None = None) -> str:
    style = bible["style"]
    context = {
        "style": style,
        "characters": bible["characters"],
        "props": bible["props"],
        "locations": bible["locations"],
        "scenes": [],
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
Return JSON only as {{"prompts":[{{"beat": number, "scene_id": string, "shot_type": "character|object|environment", "visible_character_ids": [string], "visible_prop_ids": [string], "visible_location_feature_ids": [string], "content": string}}]}}.
Select an existing scene_id using the beat and narration context; never infer identity from location-name equality or beat number.
For the selected scene, select only visible location feature IDs; a close-up may select none. Do not copy all location features into every shot.
Use shot_type character only with one or more visible_character_ids; a character shot may also include visible_prop_ids when the person is interacting with a prop. For an object-focused action, use shot_type character with the interacting character ID and prop ID, and describe the hand/action in content. Use shot_type object only with one or more visible_prop_ids and no characters; object-only means no visible person, hand, or other character. For example: object-only = shot_type object, visible_prop_ids ["prop-key"], visible_character_ids []; object-focused action = shot_type character, visible_character_ids ["char-explorer"], visible_prop_ids ["prop-key"].
Use environment only with no visible characters and no visible props. An environment may show only a setting.
Content must describe only the current scene event and must not include style, framing, aspect ratio, ending restrictions, or complete prompt boilerplate.
Do not mention unselected characters or props in content. Preserve each beat's event and do not invent or reveal later events.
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
                        requested_beats: list[int] | None = None) -> Path:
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
    prop_state: dict[str, list[dict[str, str]]] = {}
    for position, beat in enumerate(ordered, 1):
        item = by_beat.get(beat)
        if item is None:
            if parsed_ok:
                lines.extend(("", f"{position}. Beat {beat} — NEEDS REVIEW / NOT FULLY VALIDATED", "No record was returned for this beat; no description was invented.", "Record validation: missing beat record"))
            continue
        content = item.get("content")
        if not isinstance(content, str) or not content.strip():
            lines.extend(("", f"{position}. Beat {beat} — NEEDS REVIEW / NOT FULLY VALIDATED", "No readable English visual description was returned."))
            continue
        try:
            if beat in duplicate_beats:
                raise ValueError(f"beat {beat} has duplicate records in the response; ambiguous")
            decision = _validate_visibility(item, {"beat": beat}, bible)
            composed = _finalize_prompt(decision, bible, prop_state)
            prop_state = _apply_prop_changes(prop_state, decision["prop_state_changes"])
            lines.extend(("", f"{position}. Beat {beat} — COMPOSED FROM INDEPENDENTLY VALIDATED RECORD", composed))
        except ValueError as exc:
            lines.extend(("", f"{position}. Beat {beat} — NEEDS REVIEW / NOT FULLY VALIDATED", content.strip(), f"Record validation: {exc}"))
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
        kept.append(part.rstrip("\n"))
    kept.append(section)
    _atomic_text_write(review_path, "\n\n".join(kept) + "\n")
    return review_path


def _call(adapter: Any, job_id: str, prompt: str) -> str:
    if isinstance(adapter, LLM):
        return adapter.generate(job_id, "flow_prompts", prompt, json_mode=True,
                                response_schema=FLOW_RESPONSE_SCHEMA, max_output_tokens=8000, thinking_budget=0).text
    generate = getattr(adapter, "generate", None)
    if not callable(generate):
        raise TypeError("Flow prompt adapter must provide generate")
    try:
        params = inspect.signature(generate).parameters
        positional = [p for p in params.values() if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    except (TypeError, ValueError):
        positional = []
    if len(positional) >= 3:
        response = generate(job_id, "flow_prompts", prompt, json_mode=True, response_schema=FLOW_RESPONSE_SCHEMA)
    else:
        response = generate(prompt, json_mode=True, response_schema=FLOW_RESPONSE_SCHEMA)
    if isinstance(response, str):
        return response
    if isinstance(response, dict):
        return str(response.get("text", ""))
    text = getattr(response, "text", None)
    if isinstance(text, str):
        return text
    raise ValueError("Flow prompt adapter returned no text")


def _validate_batch(raw: Any, requested: list[int], bible: dict[str, Any]) -> list[dict[str, Any]]:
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
        validated[number] = _validate_visibility(item, {"beat": number}, bible)
    return [{"beat": number, **validated[number]} for number in requested]


def _cache_key(script: str, genres: list[str], beats: dict[str, Any], bible: dict[str, Any], model: str, mode: str) -> str:
    payload = {"script": script, "genres": genres, "beats": beats, "story_bible": bible,
               "model": model, "mode": mode, "prompt_version": PROMPT_VERSION}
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
    return {"ready": True, "mode": mode_name, "model": model, "total_beats": len(entries), "entries": entries}


def export_flow_prompts(view: dict[str, Any]) -> str:
    if not view.get("ready"):
        raise ValueError(view.get("error") or "Flow prompt output is not ready.")
    return "\n".join(f"{index}. {entry['prompt']}" for index, entry in enumerate(view["entries"], 1)) + "\n"


def build_flow_prompts_for_job(job_folder: Path, *, adapter: Any = None,
                               config: dict[str, Any] | None = None,
                               mode: str | None = None,
                               max_batches: int | None = None,
                               checkpoint_path: Path | None = None,
                               review_draft_dir: Path | None = None) -> dict[str, Any]:
    """Write or resume sequential batches in ``voice_job/flow_prompts.json``.

    ``max_batches`` is an absolute batch boundary for preview checkpoints. When
    set, partial output is written to ``checkpoint_path`` (or a separate default
    preview path) and never replaces the complete job artifact.
    """
    if max_batches is not None and (isinstance(max_batches, bool) or max_batches < 1):
        raise ValueError("max_batches must be a positive integer")
    folder = Path(job_folder)
    script, genres, job, beats, bible = _input(folder)
    config = dict(config or settings())
    validation_retries = max(0, int(config.get("flow_validation_retries", 1)))
    live = (mode or ("live" if not config.get("stub_mode", True) else "stub")) == "live"
    mode_name = "live" if live else "stub"
    model = str(config.get("model", "gemini-2.5-flash" if live else "stub"))
    key = _cache_key(script, genres, beats, bible, model, mode_name)
    output = folder / "voice_job" / OUTPUT_NAME
    preview = max_batches is not None
    checkpoint = Path(checkpoint_path) if checkpoint_path is not None else folder / "voice_job" / "flow_prompts.preview.json"
    review_dir = Path(review_draft_dir) if review_draft_dir is not None else folder / "voice_job" / "h3_review"
    artifact_path = checkpoint if preview else output
    total = len(beats["beats"])
    total_batches = (total + BATCH_SIZE - 1) // BATCH_SIZE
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
    for start in range(0, total, BATCH_SIZE):
        batch_number = start // BATCH_SIZE + 1
        if batch_number > batch_limit:
            break
        selected = beats["beats"][start:start + BATCH_SIZE]
        requested = [item["beat"] for item in selected]
        if batch_number in completed and [p.get("beat") for p in completed[batch_number].get("prompts", [])] == requested:
            batches.append(completed[batch_number])
            prop_state = {key: [dict(item) for item in value] for key, value in completed[batch_number].get("state_after", {}).items()}
            continue
        state = {"job_id": job["id"], "cache_key": key, "prompt_version": PROMPT_VERSION,
                 "mode": mode_name, "model": model, "total_beats": total,
                 "completed_batches": len(batches), "batches": batches}
        if not (live and validation_retries == 0 and artifact_path.is_file()):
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
                    _write_review_draft(review_dir, batch=batch_number, attempt=attempt + 1, raw=raw, bible=bible, job_id=job["id"], requested_beats=requested)
                    supplied = _validate_batch(_parse_json(raw), requested, bible)
                    finalized = []
                    batch_state = {key: [dict(item) for item in value] for key, value in prop_state.items()}
                    for beat, item in zip(selected, supplied):
                        item["prop_state_changes"] = _validate_prop_changes(item["prop_state_changes"], bible, beat["beat"])
                        batch_state = _apply_prop_changes(batch_state, item["prop_state_changes"])
                        decision = _validate_visibility(item, beat, bible)
                        prompt = _finalize_prompt(decision, bible, batch_state)
                        finalized.append({"beat": item["beat"], "prompt": prompt, "shot_type": decision["shot_type"], "prop_state_changes": item["prop_state_changes"]})
                    prior = [item for batch in batches for item in batch.get("prompts", [])]
                    _validate_repeated_shots(finalized, prior)
                    prompts = finalized
                    next_state = batch_state
                    break
                except ValueError as exc:
                    if raw:
                        _write_review_draft(review_dir, batch=batch_number, attempt=attempt + 1, raw=raw, bible=bible, error=str(exc), job_id=job["id"], requested_beats=requested)
                    if attempt >= validation_retries:
                        raise
                    feedback = str(exc)
                    request_prompt = _batch_prompt(selected, bible, genres, continuity, prop_state, feedback)
            if prompts is None:
                raise ValueError("Flow prompt batch was not accepted")
        else:
            prompts = []
            for beat in selected:
                decision = {
                    "scene_id": bible["scenes"][0]["id"],
                    "location_id": bible["scenes"][0]["location_id"],
                    "visible_location_feature_ids": [],
                    "shot_type": "environment",
                    "visible_character_ids": [],
                    "visible_prop_ids": [],
                    "prop_state_changes": [],
                    "content": f"Offline sample visual description unavailable for beat {beat['beat']}; use the narration beat as editorial reference only.",
                }
                prompt = _finalize_prompt(decision, bible, prop_state)
                prompts.append({"beat": beat["beat"], "prompt": prompt, "shot_type": decision["shot_type"]})
            prior = [item for batch in batches for item in batch.get("prompts", [])]
            _validate_repeated_shots(prompts, prior)
        if live:
            prop_state = next_state
        batches.append({"batch": batch_number, "start_beat": requested[0], "end_beat": requested[-1],
                        "status": "completed", "prompts": prompts, "state_after": prop_state})
        write_json(artifact_path, {"job_id": job["id"], "cache_key": key, "prompt_version": PROMPT_VERSION,
                            "mode": mode_name, "model": model, "total_beats": total,
                            "completed_batches": len(batches), "batches": batches})
    result = {"job_id": job["id"], "cache_key": key, "prompt_version": PROMPT_VERSION,
              "mode": mode_name, "model": model, "total_beats": total,
              "completed_batches": len(batches), "batches": batches}
    write_json(artifact_path, result)
    return result
