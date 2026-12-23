import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from ..jobs import JobStore, write_json
from ..settings import settings


SUMMARY = "Local voice စတင်ပြီးပါပြီ။ Progress ကို voice_job/status.json မှာ ကြည့်နိုင်ပြီး ပြီးရင် narration.wav ရပါမယ်။"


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


def split_script(text: str, limit: int = 220) -> list[str]:
    """Split narration at sentence/paragraph boundaries, then safe word boundaries."""
    if limit <= 0:
        raise ValueError("limit must be positive")
    segments = [part.strip() for part in re.split(r"(?<=[။!?])|\n+", text) if part.strip()]
    chunks: list[str] = []
    for segment in segments:
        chunks.extend(_split_long_segment(segment, limit) if len(segment) > limit else [segment])
    return [chunk for chunk in chunks if chunk.strip()]


def run(job: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    script_text = job.get("input", {}).get("script")
    if not isinstance(script_text, str) or not script_text.strip():
        raise ValueError("No script narration found for voice stage.")

    texts = split_script(script_text)
    chunks = [
        {"id": f"s{index:03d}", "sentence_id": f"s{index:03d}", "text": text}
        for index, text in enumerate(texts, 1)
    ]
    payload = {
        "job_id": job["id"],
        "voice": job.get("input", {}).get("voice", "oarya"),
        "chunks": chunks,
    }
    folder = Path(job["_job_folder"]) if job.get("_job_folder") else JobStore().path(job["id"])
    chunks_path = folder / "voice_job" / "chunks.json"
    write_json(chunks_path, payload)
    root = Path(__file__).resolve().parents[2]
    voice_python = root / ".venv-voice" / "Scripts" / "python.exe"
    log_path = folder / "voice_job" / "local_voice.log"
    with open(log_path, "ab") as log:
        subprocess.Popen(
            [str(voice_python), "-m", "app.local_voice", "--job", str(folder),
             "--voice", payload["voice"]],
            cwd=root, stdout=log, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
    print(f"VOICE STEP: local voice started for {len(chunks)} chunks; progress in voice_job/status.json", flush=True)
    return {
        "stage": "voice",
        "status": "completed",
        "stub": True,
        "summary": SUMMARY,
        "data": {
            "chunks_written": len(chunks),
            "chunks_json_path": str(chunks_path.relative_to(folder)),
            "audio_file": None,
        },
    }
