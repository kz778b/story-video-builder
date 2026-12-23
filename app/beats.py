"""Beat building from measured voice timings.

Deterministic and offline. ``voice_job/status.json`` is the source of truth for
both text and timing; ``voice_job/chunks.json`` is optional and is used only to
cross-check text, with mismatches recorded as warnings. Beats are grouped to
roughly ``scenes.target_seconds``.

The text-preserving splitter here is independent of
``scene_planner.deterministic_beats``, which estimates durations from character
counts and must not change.
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from .jobs import write_json

DEFAULT_TARGET = 4.0
DEFAULT_MIN = 3.0
DEFAULT_MAX = 6.0
TOLERANCE = 0.001
SPLIT_MARKERS = ("ဒါပေမဲ့", "ပြီးတော့", "ဆိုတော့", "ဒါကြောင့်")


def _round(value: float) -> float:
    return round(float(value), 3)


def _round_half_up(value: float) -> int:
    return int(value + 0.5)


def _number(value: Any, sentence_id: str, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"status.json chunk {sentence_id} has no numeric {field}")
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        raise ValueError(f"status.json chunk {sentence_id} has a non-finite {field}")
    return number


def _read_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path.name} is not valid JSON") from exc


def _timeline(chunks_json: dict[str, Any], status_json: dict[str, Any]) -> tuple[dict[str, str], list[dict[str, Any]], list[str]]:
    """Use chunks.json text and status.json timing after strict cross-checking."""
    matching_files_error = "chunks.json and status.json must be matching job files"
    if not isinstance(chunks_json, dict):
        raise ValueError(matching_files_error)
    if not isinstance(status_json, dict):
        raise ValueError(matching_files_error)

    chunk_items = chunks_json.get("chunks")
    status_items = status_json.get("chunks")
    if not isinstance(chunk_items, list) or not chunk_items:
        raise ValueError(matching_files_error)
    if not isinstance(status_items, list) or not status_items:
        raise ValueError(matching_files_error)
    if len(chunk_items) != len(status_items):
        raise ValueError(matching_files_error + ": sentence counts differ")

    texts: dict[str, str] = {}
    timeline: list[dict[str, Any]] = []
    for index, (chunk_item, status_item) in enumerate(zip(chunk_items, status_items), 1):
        if not isinstance(chunk_item, dict) or not isinstance(status_item, dict):
            raise ValueError(matching_files_error + f" at chunk {index}")
        sentence_id = chunk_item.get("sentence_id")
        status_sentence_id = status_item.get("sentence_id")
        if (
            not isinstance(sentence_id, str)
            or not sentence_id
            or status_sentence_id != sentence_id
        ):
            raise ValueError(matching_files_error + f" at chunk {index}: sentence IDs differ")
        text = chunk_item.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError(matching_files_error + f" at {sentence_id}: chunks.json text is missing")
        status_text = status_item.get("text")
        if status_text is not None:
            if not isinstance(status_text, str) or "".join(status_text.split()) != "".join(text.split()):
                raise ValueError(matching_files_error + f" at {sentence_id}: text differs")
        texts[sentence_id] = text.strip()
        start = _number(status_item.get("start_seconds"), sentence_id, "start_seconds")
        end = _number(status_item.get("end_seconds"), sentence_id, "end_seconds")
        pause = _number(status_item.get("pause_after_seconds", 0.0), sentence_id, "pause_after_seconds")
        if end < start:
            raise ValueError(f"status.json chunk {sentence_id} ends before it starts")
        if start < 0 or pause < 0:
            raise ValueError(f"status.json chunk {sentence_id} has a negative time")
        timeline.append({"sentence_id": sentence_id, "start": start, "end": end, "pause": pause})

    for index in range(len(timeline) - 1):
        if timeline[index + 1]["start"] < timeline[index]["start"] - TOLERANCE:
            raise ValueError(f"status.json timings go backwards at {timeline[index]['sentence_id']}")
    return texts, timeline, []


def _candidate_points(text: str) -> dict[int, int]:
    """Split positions by priority tier: 1 = ၊/, 2 = discourse marker, 3 = space."""
    total = len(text)
    points: dict[int, int] = {}

    def add(position: int, tier: int) -> None:
        if 0 < position < total:
            points[position] = min(points.get(position, 3), tier)

    for index, char in enumerate(text):
        if char in ("၊", ","):
            add(index + 1, 1)
    for marker in SPLIT_MARKERS:
        start = 0
        while True:
            index = text.find(marker, start)
            if index < 0:
                break
            add(index, 2)
            start = index + len(marker)
    for index, char in enumerate(text):
        if char == " ":
            add(index, 3)
    return points


def _split_text(text: str, count: int) -> list[str] | None:
    """Split text at the best candidates for ``count`` pieces, or None."""
    points = _candidate_points(text)
    if not points:
        return None
    # Balance piece lengths while still preferring clause boundaries:
    # a comma/marker near the ideal position beats a space, but an early
    # comma no longer wins over a well-placed space (that left a very
    # long final piece on long sentence chunks).
    remaining = sorted(points)
    boundaries_needed = min(count - 1, len(remaining))
    boundaries: list[int] = []
    for index in range(boundaries_needed):
        needed = boundaries_needed - index
        pool = remaining[: len(remaining) - needed + 1]
        ideal = len(text) * (index + 1) / (boundaries_needed + 1)
        best = min(pool, key=lambda position: (abs(position - ideal) + (points[position] - 1) * len(text) * 0.08, position))
        boundaries.append(best)
        remaining = remaining[remaining.index(best) + 1:]

    pieces: list[str] = []
    previous = 0
    for position in boundaries + [len(text)]:
        piece = text[previous:position].strip()
        if piece:
            pieces.append(piece)
        previous = position
    return pieces if len(pieces) >= 2 else None


def _chunk_pieces(item: dict[str, Any], text: str, start: float, end: float, target: float, max_seconds: float) -> list[dict[str, Any]]:
    sentence_id = item["sentence_id"]
    slot = end - start
    base = {
        "sentence_id": sentence_id,
        "start": _round(start),
        "end": _round(end),
        "split_index": None,
        "split_of": None,
        "unsplittable": False,
    }
    if slot <= max_seconds + TOLERANCE:
        return [{**base, "text": text}]
    count = min(4, max(2, _round_half_up(slot / target)))
    pieces = _split_text(text, count)
    if pieces is None:
        return [{**base, "text": text, "unsplittable": True}]

    lengths = [len(piece) for piece in pieces]
    total_chars = sum(lengths)
    boundaries = [start]
    cumulative = 0
    for length in lengths[:-1]:
        cumulative += length
        boundaries.append(start + slot * cumulative / total_chars)
    boundaries.append(end)
    return [
        {
            **base,
            "text": piece,
            "start": _round(boundaries[index - 1]),
            "end": _round(boundaries[index]),
            "split_index": index,
            "split_of": len(pieces),
        }
        for index, piece in enumerate(pieces, 1)
    ]


def _merge_split_run(run: list[dict[str, Any]], target: float, max_seconds: float) -> list[list[dict[str, Any]]]:
    """Greedily merge adjacent split pieces of one sentence, never across sentences."""
    groups: list[list[dict[str, Any]]] = []
    current = [run[0]]
    for piece in run[1:]:
        duration = current[-1]["end"] - current[0]["start"]
        candidate = piece["end"] - current[0]["start"]
        if duration < target - 1e-9 and candidate <= max_seconds + 1e-9:
            current.append(piece)
        else:
            groups.append(current)
            current = [piece]
    groups.append(current)
    return groups


def _merge_pieces(pieces: list[dict[str, Any]], target: float, min_seconds: float, max_seconds: float) -> list[list[dict[str, Any]]]:
    beats: list[list[dict[str, Any]]] = []
    index = 0
    while index < len(pieces):
        piece = pieces[index]
        if piece["split_index"] is not None:
            # Split pieces may merge only with adjacent pieces of the same sentence,
            # so a sentence stays covered by consecutive split beats.
            sentence_id = piece["sentence_id"]
            run: list[dict[str, Any]] = []
            while (
                index < len(pieces)
                and pieces[index]["split_index"] is not None
                and pieces[index]["sentence_id"] == sentence_id
            ):
                run.append(pieces[index])
                index += 1
            beats.extend(_merge_split_run(run, target, max_seconds))
            continue
        if not beats or beats[-1][0]["split_index"] is not None:
            beats.append([piece])
        else:
            current = beats[-1]
            duration = current[-1]["end"] - current[0]["start"]
            candidate = piece["end"] - current[0]["start"]
            if duration < target - 1e-9 and candidate <= max_seconds + 1e-9:
                current.append(piece)
            else:
                beats.append([piece])
        index += 1
    if len(beats) >= 2:
        last, previous = beats[-1], beats[-2]
        if last[0]["split_index"] is None and previous[0]["split_index"] is None:
            last_duration = last[-1]["end"] - last[0]["start"]
            merged_span = last[-1]["end"] - previous[0]["start"]
            if last_duration < min_seconds - 1e-9 and merged_span <= max_seconds + 1.0 + 1e-9:
                beats[-2:] = [previous + last]
    return beats


def _number_split_groups(groups: list[list[dict[str, Any]]]) -> list[tuple[list[dict[str, Any]], int | None, int | None]]:
    """Renumber split beats per sentence after same-sentence merges."""
    totals: Counter[str] = Counter()
    for group in groups:
        if group[0]["split_index"] is not None:
            totals[group[0]["sentence_id"]] += 1
    positions: Counter[str] = Counter()
    numbered: list[tuple[list[dict[str, Any]], int | None, int | None]] = []
    for group in groups:
        sentence_id = group[0]["sentence_id"]
        if group[0]["split_index"] is None:
            numbered.append((group, None, None))
        else:
            positions[sentence_id] += 1
            numbered.append((group, positions[sentence_id], totals[sentence_id]))
    return numbered


def _beat_dict(number: int, pieces: list[dict[str, Any]], split_index: int | None = None, split_of: int | None = None) -> dict[str, Any]:
    sentence_ids: list[str] = []
    for piece in pieces:
        if piece["sentence_id"] not in sentence_ids:
            sentence_ids.append(piece["sentence_id"])
    if split_index is not None and split_of is not None and split_of > 1:
        kind = "split"
        split_part = {"sentence_id": pieces[0]["sentence_id"], "index": split_index, "of": split_of}
    elif split_index is not None:
        # Every piece merged back into one beat, so it is no longer a split.
        kind = "single"
        split_part = None
    else:
        kind = "merged" if len(pieces) > 1 else "single"
        split_part = None
    start, end = pieces[0]["start"], pieces[-1]["end"]
    return {
        "beat": number,
        "sentence_ids": sentence_ids,
        "text": " ".join(piece["text"] for piece in pieces),
        "start_seconds": _round(start),
        "end_seconds": _round(end),
        "duration_seconds": _round(end - start),
        "kind": kind,
        "split_part": split_part,
        "unsplittable": any(piece["unsplittable"] for piece in pieces),
    }


def _validate(
    beats: list[dict[str, Any]],
    timeline: list[dict[str, Any]],
    texts: dict[str, str],
    narration_seconds: float,
) -> None:
    if not beats:
        raise ValueError("no beats were produced")
    if abs(beats[0]["start_seconds"] - _round(timeline[0]["start"])) > TOLERANCE:
        raise ValueError("first beat does not start at the first chunk")
    if abs(beats[-1]["end_seconds"] - narration_seconds) > TOLERANCE:
        raise ValueError("last beat does not end at narration_seconds")
    for index in range(len(beats) - 1):
        if abs(beats[index]["end_seconds"] - beats[index + 1]["start_seconds"]) > TOLERANCE:
            raise ValueError(
                f"beats {index + 1} and {index + 2} are not contiguous: "
                f"{beats[index]['end_seconds']} != {beats[index + 1]['start_seconds']}"
            )
    for beat in beats:
        if not beat["text"].strip():
            raise ValueError(f"beat {beat['beat']} has empty text")
        if beat["duration_seconds"] <= 0:
            raise ValueError(f"beat {beat['beat']} has a non-positive duration")

    flattened = [sentence_id for beat in beats for sentence_id in beat["sentence_ids"]]
    counts = Counter(flattened)
    expected = [item["sentence_id"] for item in timeline]
    missing = [sentence_id for sentence_id in expected if counts.get(sentence_id, 0) == 0]
    unknown = [sentence_id for sentence_id in counts if sentence_id not in set(expected)]
    invalid_split = []
    for sentence_id, count in counts.items():
        if count <= 1:
            continue
        entries = [(beat["beat"], beat["split_part"]) for beat in beats if sentence_id in beat["sentence_ids"]]
        parts = [part for _, part in entries]
        if any(part is None or part["sentence_id"] != sentence_id for part in parts):
            invalid_split.append(sentence_id)
            continue
        total = parts[0]["of"]
        indexes = [part["index"] for part in parts]
        numbers = [number for number, _ in entries]
        if (
            len(entries) != total
            or indexes != list(range(1, total + 1))
            or numbers != list(range(numbers[0], numbers[0] + len(numbers)))
        ):
            invalid_split.append(sentence_id)
    if missing or unknown or invalid_split:
        details = []
        if missing:
            details.append(f"missing: {', '.join(missing)}")
        if unknown:
            details.append(f"unknown: {', '.join(unknown)}")
        if invalid_split:
            details.append(f"split coverage invalid: {', '.join(invalid_split)}")
        raise ValueError("beats do not cover sentence_ids exactly once (" + "; ".join(details) + ")")

    split_groups: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for beat in beats:
        part = beat["split_part"]
        if part is None:
            continue
        if part["sentence_id"] not in beat["sentence_ids"]:
            raise ValueError(f"beat {beat['beat']} split_part sentence_id is not in the beat")
        split_groups.setdefault(part["sentence_id"], []).append((beat["beat"], part))
    for sentence_id, entries in split_groups.items():
        total = entries[0][1]["of"]
        indexes = [part["index"] for _, part in entries]
        if len(entries) != total or indexes != list(range(1, total + 1)):
            raise ValueError(f"split parts for {sentence_id} must be consecutive with indexes 1..{total}, got {indexes}")
        numbers = [number for number, _ in entries]
        if numbers != list(range(numbers[0], numbers[0] + len(numbers))):
            raise ValueError(f"split parts for {sentence_id} are not in consecutive beats")

    produced = "".join("".join(beat["text"].split()) for beat in beats)
    original = "".join("".join(texts[item["sentence_id"]].split()) for item in timeline)
    if produced != original:
        raise ValueError("beat text does not preserve chunk text in order")


def build_beats(
    chunks_json: dict[str, Any],
    status_json: dict[str, Any],
    target: float = DEFAULT_TARGET,
    min_seconds: float = DEFAULT_MIN,
    max_seconds: float = DEFAULT_MAX,
) -> dict[str, Any]:
    """Build timed beats from chunks.json text and measured status.json timings.

    The two job artifacts must match before any beats are produced.
    """
    target = float(target)
    min_seconds = float(min_seconds)
    max_seconds = float(max_seconds)
    if target <= 0:
        raise ValueError("target must be positive")
    if max_seconds < min_seconds:
        raise ValueError("max_seconds must not be below min_seconds")

    texts, timeline, warnings = _timeline(chunks_json, status_json)
    narration_seconds = _round(timeline[-1]["end"] + timeline[-1]["pause"])

    pieces: list[dict[str, Any]] = []
    for index, item in enumerate(timeline):
        start = item["start"]
        if index + 1 < len(timeline):
            end = timeline[index + 1]["start"]
        else:
            end = item["end"] + item["pause"]
        if end - start <= 0:
            raise ValueError(f"chunk {item['sentence_id']} has no playable duration")
        pieces.extend(_chunk_pieces(item, texts[item["sentence_id"]], start, end, target, max_seconds))

    groups = _merge_pieces(pieces, target, min_seconds, max_seconds)
    beats = [
        _beat_dict(number, group, split_index, split_of)
        for number, (group, split_index, split_of) in enumerate(_number_split_groups(groups), 1)
    ]
    _validate(beats, timeline, texts, narration_seconds)

    durations = [beat["duration_seconds"] for beat in beats]
    stats = {
        "count": len(beats),
        "min": _round(min(durations)),
        "max": _round(max(durations)),
        "mean": _round(sum(durations) / len(durations)),
        "below_min": sum(1 for duration in durations if duration < min_seconds - 1e-9),
        "above_max": sum(1 for duration in durations if duration > max_seconds + 1e-9),
        "unsplittable": sum(1 for beat in beats if beat["unsplittable"]),
    }
    job_id = ""
    if isinstance(chunks_json, dict):
        job_id = chunks_json.get("job_id") or ""
    job_id = job_id or status_json.get("job_id") or ""
    return {
        "job_id": job_id,
        "target_seconds": _round(target),
        "min_seconds": _round(min_seconds),
        "max_seconds": _round(max_seconds),
        "narration_seconds": narration_seconds,
        "beats": beats,
        "stats": stats,
        "warnings": warnings,
    }


def _scene_limits() -> tuple[float, float, float]:
    from .settings import settings

    config = settings() or {}
    scenes = config.get("scenes") or {}
    return (
        float(scenes.get("target_seconds", DEFAULT_TARGET)),
        float(scenes.get("min_seconds", DEFAULT_MIN)),
        float(scenes.get("max_seconds", DEFAULT_MAX)),
    )


def build_beats_for_job(job_folder: Path) -> dict[str, Any]:
    """Read a job's voice artifacts and write ``voice_job/beats.json`` atomically.

    ``status.json`` is required; ``chunks.json`` is optional and only
    cross-checked, so a stale or missing chunks.json produces warnings.
    """
    folder = Path(job_folder)
    voice_dir = folder / "voice_job"
    chunks_path = voice_dir / "chunks.json"
    status_path = voice_dir / "status.json"
    if not chunks_path.is_file():
        raise FileNotFoundError(f"matching job files required: {chunks_path} not found")
    if not status_path.is_file():
        raise FileNotFoundError(f"matching job files required: {status_path} not found")
    try:
        chunks_json = _read_json(chunks_path)
        status_json = _read_json(status_path)
    except ValueError as exc:
        raise ValueError(f"matching job files required: invalid chunks.json or status.json ({exc})") from exc
    target, min_seconds, max_seconds = _scene_limits()
    result = build_beats(chunks_json, status_json, target=target, min_seconds=min_seconds, max_seconds=max_seconds)
    if not result.get("job_id"):
        result["job_id"] = folder.name
    write_json(voice_dir / "beats.json", result)
    return result
