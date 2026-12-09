import json
import re
from pathlib import Path
from typing import Any

from ..jobs import JobStore, write_json
from ..llm import LLM, sanitize_error
from ..settings import settings


SUMMARY = "အသံဖိုင်ဆောက်ရန် chunks.json ကို ရေးသားပြီးပါပြီ။ Google Drive သို့ တင်၍ Colab တွင် voice_worker ကို run ပါ။"
_EMOTIONS = {"calm", "energetic", "dramatic", "neutral"}
_STUB_CONTROL = "calm, warm Burmese storytelling"
_LIVE_CONTROL = "calm Burmese storytelling"


def _split_long_segment(segment: str, limit: int) -> list[str]:
    """Split one sentence without dropping punctuation or Burmese text."""
    remaining = segment.strip()
    pieces: list[str] = []
    while len(remaining) > limit:
        cut = max(remaining.rfind("၊", 0, limit + 1), remaining.rfind(",", 0, limit + 1))
        if cut <= 0:
            cut = remaining.rfind(" ", 0, limit + 1)
        if cut <= 0:
            cut = limit
        # Keep a Burmese comma with the preceding piece.
        end = cut + 1 if remaining[cut:cut + 1] in {"၊", ","} else cut
        piece = remaining[:end].strip()
        if not piece:
            piece = remaining[:limit]
            end = limit
        pieces.append(piece)
        remaining = remaining[end:].strip()
    if remaining:
        pieces.append(remaining)
    return pieces


def split_script(text: str, limit: int = 180) -> list[str]:
    """Split narration at sentence/paragraph boundaries, then safe word boundaries."""
    if limit <= 0:
        raise ValueError("limit must be positive")
    segments = [part.strip() for part in re.split(r"(?<=[။!?])|\n+", text) if part.strip()]
    chunks: list[str] = []
    for segment in segments:
        chunks.extend(_split_long_segment(segment, limit) if len(segment) > limit else [segment])
    return [chunk for chunk in chunks if chunk.strip()]


def _default_chunks(
    script_text: str,
    *,
    emotion: str = "calm",
    control: str = _STUB_CONTROL,
) -> list[dict[str, Any]]:
    texts = split_script(script_text)
    chunks: list[dict[str, Any]] = []
    for index, text in enumerate(texts, 1):
        chunk_id = f"s{index:03d}"
        pause = 600 if text.endswith("။") else 300
        if index == len(texts):
            pause = 0
        chunks.append({
            "id": chunk_id,
            "sentence_id": chunk_id,
            "text": text,
            "pause_after_ms": pause,
            "emotion": emotion,
            "control": control,
            "speed": 1.0,
        })
    return chunks


def _clamp_number(value: Any, low: float, high: float, default: float) -> float:
    try:
        return max(low, min(high, float(value)))
    except (TypeError, ValueError):
        return default


def _live_chunks(job: dict[str, Any], script_text: str, cfg: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    chunks = _default_chunks(script_text, emotion="neutral", control=_LIVE_CONTROL)
    listing = "\n".join(f"{item['id']}: {item['text']}" for item in chunks)[:20000]
    prompt = (
        "You are a narration director for a Burmese audio story. Below are numbered text chunks "
        "that will be read aloud in order. For each chunk return a JSON array where every item has: "
        "id (string, same as given), emotion (one of: calm, energetic, dramatic, neutral), control "
        "(short English phrase for voice tone, max 8 words), pause_after_ms (integer 0-1200, silence "
        "after this chunk), speed (float 0.9-1.1). Use emotion=neutral and speed=1.0 for ordinary "
        "narration. Increase pause_after_ms at scene breaks or dramatic moments. Return the array only, "
        "no other text. CHUNKS:\n" + listing
    )
    try:
        llm = LLM(JobStore(), config=cfg)
        result = llm.generate(
            job["id"], "voice_chunk_direction", prompt, grounded=False, json_mode=True,
            max_output_tokens=int(cfg.get("script", {}).get("voice_direction_max_output_tokens", 2048)),
            thinking_budget=0,
            timeout_seconds=float(cfg.get("script", {}).get("voice_direction_timeout_seconds", 120)),
            retry_empty=True,
        )
        payload = json.loads(result.text.strip())
        if not isinstance(payload, list):
            raise ValueError("voice chunk direction JSON must be an array")
        by_id = {item["id"]: item for item in chunks}
        for item in payload:
            if not isinstance(item, dict) or str(item.get("id", "")) not in by_id:
                continue
            target = by_id[str(item["id"])]
            emotion = item.get("emotion") if item.get("emotion") in _EMOTIONS else "neutral"
            pause = int(_clamp_number(item.get("pause_after_ms"), 0, 1200, 300))
            speed = round(_clamp_number(item.get("speed"), 0.9, 1.1, 1.0), 3)
            control = str(item.get("control") or _LIVE_CONTROL).strip()[:60]
            target.update({"emotion": emotion, "control": control, "pause_after_ms": pause, "speed": speed})
        if chunks:
            chunks[-1]["pause_after_ms"] = 0
        return chunks, "ok"
    except Exception as exc:
        safe_error = sanitize_error(str(exc))
        print(f"VOICE direction unavailable: {safe_error}", flush=True)
        return _default_chunks(script_text), "unavailable"


def run(job: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    cfg = settings()
    script_data = previous.get("script", {}).get("data", {})
    script_text = script_data.get("narration") or job.get("input", {}).get("script")
    if not isinstance(script_text, str) or not script_text.strip():
        raise ValueError("No script narration found for voice stage.")

    stub = bool(cfg.get("stub_mode", True))
    if stub:
        chunks, direction_status = _default_chunks(script_text), "stub"
    else:
        chunks, direction_status = _live_chunks(job, script_text, cfg)
    payload = {
        "job_id": job["id"],
        "voice": job.get("input", {}).get("voice", "shoon"),
        "chunks": chunks,
    }
    folder = Path(job["_job_folder"]) if job.get("_job_folder") else JobStore().path(job["id"])
    chunks_path = folder / "voice_job" / "chunks.json"
    write_json(chunks_path, payload)
    print(
        f"VOICE STEP: Upload {chunks_path.resolve()} to My Drive/StoryVoice/jobs/{job['id']}/chunks.json "
        "then run the Colab voice_worker notebook.",
        flush=True,
    )
    return {
        "stage": "voice",
        "status": "completed",
        "stub": stub,
        "summary": SUMMARY,
        "data": {
            "chunks_written": len(chunks),
            "chunks_json_path": str(chunks_path.relative_to(folder)),
            "direction_status": direction_status,
            "audio_file": None,
        },
    }
