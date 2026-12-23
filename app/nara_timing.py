"""Correct existing beat start/end times from the real narration audio.

Design A (user-approved 2026-12-23): beat text splitting and prompt
generation are NOT touched. Nara SAR only measures when each already-built
beat is actually spoken, by aligning its character timestamps to the known
beat text. The recognised text is never used for prompts, so recognition
mistakes cannot corrupt anything. On any failure the old estimated times
are kept and a warning is returned; Visual/Assemble are never blocked.

Audio reading/chunking adapted from nara-test/transcribe.py
(Apache-2.0, Nara contributors). Runs locally/offline on CPU; no API spend.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import math
import os
import threading
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any

CACHE_NAME = "nara_timing.json"
LOG_NAME = "nara_timing.log"
MIN_MATCH_RATIO = 0.35
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock_for(folder: Path) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(str(folder), threading.Lock())


def _log(folder: Path, message: str) -> None:
    try:
        voice_dir = folder / "voice_job"
        voice_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with (voice_dir / LOG_NAME).open("a", encoding="utf-8") as handle:
            handle.write(f"[{stamp}] {message}\n")
    except OSError:
        pass


def _model_dir(folder: Path) -> Path | None:
    candidates = []
    env = os.environ.get("NARA_MODEL_DIR")
    if env:
        candidates.append(Path(env))
    repo_root = Path(__file__).resolve().parent.parent
    candidates += [repo_root / "nara-test", repo_root / "nara-model",
                   Path(__file__).resolve().parent / "nara-model"]
    for candidate in candidates:
        if (candidate / "sar.json").is_file() and \
                (candidate / "onnx" / "acoustic.onnx").is_file():
            return candidate
    return None


def _audio_path(folder: Path) -> Path | None:
    for name in ("narration.wav", "narration.mp3"):
        path = folder / "voice_job" / name
        if path.is_file():
            return path
    return None


def _normalise(text: str) -> str:
    """Letters/marks/digits only, so punctuation/spacing cannot skew alignment."""
    return "".join(
        char for char in text
        if not char.isspace() and not unicodedata.category(char).startswith("P")
    )


def _beats_hash(texts: list[str]) -> str:
    return hashlib.sha256("\n".join(texts).encode("utf-8")).hexdigest()[:16]


# --- audio (adapted from nara-test/transcribe.py, Apache-2.0) ---------------

def _read_audio(path: Path):
    import numpy as np
    import soundfile as sf

    if path.stat().st_size > 256 * 1024 ** 2:
        raise ValueError("Audio exceeds 256 MiB")
    info = sf.info(path)
    if not 1 <= info.channels <= 8 or not 8000 <= info.samplerate <= 192000:
        raise ValueError("Expected 1-8 channels and an 8-192 kHz sample rate")
    if not 0.25 <= info.frames / info.samplerate <= 1800:
        raise ValueError("Audio must be between 0.25 seconds and 30 minutes")
    audio, rate = sf.read(path, dtype="float32", always_2d=True)
    if not np.isfinite(audio).all():
        raise ValueError("Audio contains non-finite samples")
    mono = audio.mean(axis=1, dtype=np.float64).astype(np.float32)
    if rate != 16000:
        positions = np.arange(len(mono) * 16000 // rate, dtype=np.float64) * (rate / 16000)
        low = positions.astype(np.int64)
        fraction = positions - low
        mono = (mono[low] * (1 - fraction)
                + mono[np.minimum(low + 1, len(mono) - 1)] * fraction).astype(np.float32)
    return mono


def _chunks(samples):
    """Bounded ~10s windows, split at the quietest point (as transcribe.py)."""
    start = 0
    while start < len(samples):
        end = min(start + 160000, len(samples))
        if end < len(samples):
            limit, quietest = end, math.inf
            for at in range(limit - 32000, limit - 3200 + 1, 320):
                window = samples[at:at + 3200].astype("float64")
                energy = float((window * window).sum())
                if energy < quietest:
                    quietest = energy
                    end = max(start + 128000, at + 1600)
        if len(samples) - end < 4000:
            end = len(samples)
        yield start, end
        start = end


def _normalise_audio(samples):
    import numpy as np

    values = samples.astype(np.float64)
    values -= values.mean()
    return (values / math.sqrt(float(np.mean(values * values)) + 1e-5)).astype(np.float32)


def _character_timestamps(audio_path: Path, model_dir: Path) -> tuple[list[tuple[str, float]], float]:
    """CTC greedy character timestamps, same method as nara-test/timing2.py."""
    import numpy as np
    import onnxruntime as ort

    meta = json.loads((model_dir / "sar.json").read_text(encoding="utf-8"))
    id2char = {int(k): v for k, v in meta["id2char"].items()}
    samples = _read_audio(audio_path)
    duration = len(samples) / 16000.0
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(
        str(model_dir / "onnx" / "acoustic.onnx"), options,
        providers=["CPUExecutionProvider"])
    chars: list[tuple[str, float]] = []
    for start, end in _chunks(samples):
        window = samples[start:end]
        if not np.any(np.abs(window) > 1e-5):
            continue
        logits = session.run(None, {"audio": _normalise_audio(window)[None]})[0][0]
        ids = logits.argmax(axis=1)
        frame_seconds = (end - start) / 16000.0 / max(len(ids), 1)
        previous = -1
        for index, token in enumerate(ids):
            token = int(token)
            if token != 0 and token != previous:
                char = id2char.get(token, "")
                if char and not char.isspace():
                    chars.append((char, start / 16000.0 + index * frame_seconds))
            previous = token
    return chars, duration


# --- alignment to the known beat text ---------------------------------------

def align_boundaries(beat_texts: list[str], recognised: list[tuple[str, float]],
                     duration: float) -> tuple[list[float], float]:
    """Return beat boundary times [0, ..., duration] and the match ratio.

    Pure function (no model/audio) so it is unit-testable offline.
    """
    known_parts = [_normalise(text) for text in beat_texts]
    known = "".join(known_parts)
    heard = _normalise("".join(char for char, _ in recognised))
    heard_times = [when for char, when in recognised
                   if _normalise(char)]
    if not known or not heard or len(heard) != len(heard_times):
        raise ValueError("empty text for alignment")
    matcher = difflib.SequenceMatcher(None, known, heard, autojunk=False)
    anchors: dict[int, float] = {}
    matched = 0
    for known_at, heard_at, size in matcher.get_matching_blocks():
        matched += size
        for offset in range(size):
            anchors[known_at + offset] = heard_times[heard_at + offset]
    ratio = matched / len(known)
    if ratio < MIN_MATCH_RATIO or not anchors:
        raise ValueError(f"alignment match too low ({ratio:.2f})")
    anchor_positions = sorted(anchors)

    def time_at(position: int) -> float:
        if position in anchors:
            return anchors[position]
        before = [p for p in anchor_positions if p < position]
        after = [p for p in anchor_positions if p > position]
        if before and after:
            low, high = before[-1], after[0]
            span = high - low
            return anchors[low] + (anchors[high] - anchors[low]) * (position - low) / span
        if after:
            return anchors[after[0]]
        return anchors[before[-1]]

    boundaries = [0.0]
    position = 0
    for part in known_parts[:-1]:
        position += len(part)
        boundaries.append(time_at(position))
    boundaries.append(float(duration))
    # Monotonic, with a small minimum gap, inside the narration.
    for index in range(1, len(boundaries) - 1):
        floor = boundaries[index - 1] + 0.05
        ceiling = duration - 0.05 * (len(boundaries) - 1 - index)
        boundaries[index] = min(max(boundaries[index], floor), max(ceiling, floor))
    return [round(value, 3) for value in boundaries], ratio


def _cache_key(folder: Path, texts: list[str]) -> dict[str, Any] | None:
    audio = _audio_path(folder)
    if audio is None:
        return None
    stat = audio.stat()
    return {"audio": audio.name, "size": stat.st_size,
            "mtime": int(stat.st_mtime), "beats_hash": _beats_hash(texts)}


def _read_cache(folder: Path, key: dict[str, Any]) -> dict[str, Any] | None:
    path = folder / "voice_job" / CACHE_NAME
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if data.get("key") == key else None


def _write_cache(folder: Path, data: dict[str, Any]) -> None:
    try:
        path = folder / "voice_job" / CACHE_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    except OSError:
        pass


def correct_beat_items(folder: Path, items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Apply Nara-measured times to existing beat items (text untouched).

    ``items`` carry beat_text/chunk plus estimated start/end/seconds.
    Returns (items, info); info has source "nara" or "estimated" and a
    Burmese warning when the estimate had to be kept. Results are cached
    per job so refresh/repeat views never rerun Nara.
    """
    folder = Path(folder)
    if not items:
        return items, {"source": "estimated", "warning": None}
    texts = [str(it.get("beat_text") or it.get("chunk") or "") for it in items]
    key = _cache_key(folder, texts)
    if key is None:
        return items, {"source": "estimated",
                       "warning": "Narration အသံဖိုင် မရှိသေးလို့ အရင်ခန့်မှန်းအချိန်နဲ့ ပြထားပါတယ်။"}
    with _lock_for(folder):
        cached = _read_cache(folder, key)
        if cached is None:
            cached = _compute(folder, items, texts, key)
        return _apply(folder, items, cached)


def _compute(folder: Path, items: list[dict[str, Any]], texts: list[str],
             key: dict[str, Any]) -> dict[str, Any]:
    model_dir = _model_dir(folder)
    if model_dir is None:
        # Cheap check: do not cache, so installing the model later just works.
        _log(folder, "Nara model မတွေ့ပါ — ခန့်မှန်းအချိန် သုံးသည်")
        return {"key": key, "source": "estimated", "boundaries": None,
                "warning": "Nara model မတွေ့လို့ အရင်ခန့်မှန်းအချိန်နဲ့ ပြထားပါတယ်။",
                "cache": False}
    audio = _audio_path(folder)
    started = time.perf_counter()
    _log(folder, f"Nara timing စတင် ({audio.name}, beat {len(items)} ခု)")
    try:
        recognised, duration = _character_timestamps(audio, model_dir)
        boundaries, ratio = align_boundaries(texts, recognised, duration)
        old_starts = [float(it.get("start") or 0) for it in items]
        limit = max(4.0, duration * 0.15)
        worst = max(abs(new - old) for new, old in zip(boundaries[:-1], old_starts))
        if worst > limit:
            raise ValueError(f"boundary moved {worst:.1f}s (limit {limit:.1f}s)")
    except Exception as exc:  # never block Visual/Assemble
        elapsed = round(time.perf_counter() - started, 2)
        _log(folder, f"Nara timing မအောင်မြင် ({elapsed}s): {exc}")
        data = {"key": key, "source": "estimated", "boundaries": None,
                "elapsed_seconds": elapsed,
                "warning": f"Nara timing မရပါ ({exc}) — အရင်ခန့်မှန်းအချိန်နဲ့ ဆက်သုံးနေပါတယ်။"}
        _write_cache(folder, data)
        return data
    elapsed = round(time.perf_counter() - started, 2)
    _log(folder, f"Nara timing ပြီးပြီ ({elapsed}s, match {ratio:.2f}, "
                 f"narration {duration:.2f}s)")
    data = {"key": key, "source": "nara", "boundaries": boundaries,
            "duration_seconds": round(duration, 3),
            "matched_ratio": round(ratio, 3), "elapsed_seconds": elapsed,
            "warning": None,
            "created_at": datetime.now().isoformat(timespec="seconds")}
    _write_cache(folder, data)
    return data


def _apply(folder: Path, items: list[dict[str, Any]],
           data: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    info = {"source": data.get("source", "estimated"),
            "warning": data.get("warning"),
            "elapsed_seconds": data.get("elapsed_seconds"),
            "matched_ratio": data.get("matched_ratio"),
            "duration_seconds": data.get("duration_seconds")}
    boundaries = data.get("boundaries")
    if not boundaries or len(boundaries) != len(items) + 1:
        return items, info
    changed = False
    for index, item in enumerate(items):
        start, end = boundaries[index], boundaries[index + 1]
        if item.get("start") != start or item.get("end") != end:
            changed = True
        item["start"], item["end"] = start, end
        item["seconds"] = round(end - start, 3)
        item["timing_source"] = "nara"
    if changed:
        _persist(folder, items, data)
    return items, info


def _persist(folder: Path, items: list[dict[str, Any]], data: dict[str, Any]) -> None:
    """Write corrected times back so Assemble (assemble_fade.py) uses them."""
    prompts_path = folder / "visual_prompts.json"
    if prompts_path.is_file():
        try:
            stored = json.loads(prompts_path.read_text(encoding="utf-8"))
            if isinstance(stored, list) and len(stored) == len(items):
                for stored_item, item in zip(stored, items):
                    stored_item["start"] = item["start"]
                    stored_item["end"] = item["end"]
                    stored_item["seconds"] = item["seconds"]
                    stored_item["timing_source"] = "nara"
                prompts_path.write_text(
                    json.dumps(stored, ensure_ascii=False, indent=2),
                    encoding="utf-8")
        except (OSError, json.JSONDecodeError):
            pass
    beats_path = folder / "voice_job" / "beats.json"
    if beats_path.is_file():
        try:
            beats = json.loads(beats_path.read_text(encoding="utf-8"))
            beat_list = beats.get("beats") or []
            if len(beat_list) == len(items):
                for beat, item in zip(beat_list, items):
                    beat["start_seconds"] = item["start"]
                    beat["end_seconds"] = item["end"]
                    beat["duration_seconds"] = item["seconds"]
                beats["narration_seconds"] = data.get("duration_seconds",
                                                      beats.get("narration_seconds"))
                beats["timing"] = {k: data.get(k) for k in
                                   ("source", "elapsed_seconds", "matched_ratio",
                                    "duration_seconds", "created_at")}
                beats_path.write_text(
                    json.dumps(beats, ensure_ascii=False, indent=2),
                    encoding="utf-8")
        except (OSError, json.JSONDecodeError):
            pass
