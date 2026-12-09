"""Colab/Drive mailbox worker for StoryVoice voice jobs.

Import this module from a manually started Colab notebook. The notebook supplies
`synthesize_chunk(text, voice_ref_path, seed, model_dir)`, which must return mono
float32 samples at the model sample rate. This module does not contact the Colab
API and is not imported by the web app.
"""
from __future__ import annotations

import json
import math
import subprocess
import tempfile
import time
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np

SAMPLE_RATE = 24000
SynthesizeChunk = Callable[[str, Path, int, Path], np.ndarray]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _read_json(path: Path, default: dict[str, Any] | None = None) -> dict[str, Any]:
    if not path.exists():
        return default or {}
    return json.loads(path.read_text(encoding="utf-8"))


def _pause_after_ms(value: Any) -> int:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and not (isinstance(value, float) and math.isnan(value)):
        return int(max(0, min(3000, value)))
    return 200


def _write_wav(path: Path, samples: np.ndarray, sample_rate: int) -> None:
    values = np.asarray(samples, dtype=np.float32).reshape(-1)
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        output.writeframes((np.clip(values, -1, 1) * 32767).astype("<i2").tobytes())


def _encode_mp3(wav_path: Path, mp3_path: Path) -> None:
    result = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav_path), str(mp3_path)], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"ffmpeg MP3 encoding failed: {result.stderr[:300]}")


def _take_number(audio_dir: Path, chunk_id: str) -> int:
    takes = []
    for path in audio_dir.glob(f"{chunk_id}_take*.mp3"):
        try:
            takes.append(int(path.stem.rsplit("take", 1)[1]))
        except (IndexError, ValueError):
            pass
    return max(takes, default=0) + 1


def _latest_take(audio_dir: Path, chunk_id: str) -> Path | None:
    paths = list(audio_dir.glob(f"{chunk_id}_take*.mp3"))
    if not paths:
        return None
    return max(paths, key=lambda path: int(path.stem.rsplit("take", 1)[1]))


def _status(job_dir: Path, state: str, chunks: list[dict[str, Any]], setup_seconds: float, generation_seconds: float, error: str | None = None) -> None:
    _atomic_json(job_dir / "status.json", {"job_id": job_dir.name, "state": state, "setup_seconds": round(setup_seconds, 3), "generation_seconds": round(generation_seconds, 3), "updated_at": _now(), "chunks": chunks, "error": error})


def run_job(job_dir: str | Path, synthesize_chunk: SynthesizeChunk, *, model_dir: str | Path = "/content/VoxCPM2", sample_rate: int = SAMPLE_RATE) -> dict[str, Any]:
    """Process a normal job or only the chunks listed in regen.json.

    Seeds are recorded for reproducibility metadata. The callback must seed
    Python/NumPy/PyTorch itself before calling the official VoxCPM2 generate API;
    VoxCPM2 2.0.3 does not accept a seed keyword.
    """
    job_dir = Path(job_dir)
    model_dir = Path(model_dir)
    audio_dir = job_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    chunks_data = _read_json(job_dir / "chunks.json")
    source_chunks = chunks_data.get("chunks", [])
    voice = str(chunks_data.get("voice", "shoon"))
    chunks = [{"id": str(item.get("id") or f"{index:03d}"), "sentence_id": str(item.get("sentence_id") or item.get("id") or f"s{index:03d}"), "text": str(item.get("text", "")), "pause_after_ms": _pause_after_ms(item.get("pause_after_ms", 200))} for index, item in enumerate(source_chunks, 1)]
    known_ids = {item["id"] for item in chunks}
    regen_path = job_dir / "regen.json"
    regen = _read_json(regen_path)
    regen_entries = regen.get("chunks", [])
    if regen_path.exists() and not isinstance(regen_entries, list):
        raise ValueError("regen.json chunks must be a list")
    if regen_path.exists() and not regen_entries:
        raise ValueError("regen.json chunks must not be empty")
    requested: dict[str, int] = {}
    if regen_path.exists():
        for item in regen_entries:
            chunk_id = str(item.get("id", "")) if isinstance(item, dict) else ""
            if chunk_id not in known_ids:
                raise ValueError(f"Unknown regen chunk id: {chunk_id}")
            if not isinstance(item.get("seed"), int) or isinstance(item.get("seed"), bool):
                raise ValueError(f"regen seed must be an integer for chunk {chunk_id}")
            requested[chunk_id] = int(item["seed"])
    target_ids = set(requested) if regen_path.exists() else known_ids
    voice_ref = job_dir / "voice_ref.wav"
    if not voice_ref.exists():
        voice_ref = job_dir.parent.parent / "voice_ref.wav"
    if not voice_ref.exists():
        raise FileNotFoundError("voice_ref.wav is missing from the job and StoryVoice root")
    prior_status = _read_json(job_dir / "status.json")
    prior_chunks = prior_status.get("chunks", []) if isinstance(prior_status.get("chunks", []), list) else []
    setup_seconds = 0.0
    generation_started = time.monotonic()
    status_chunks: list[dict[str, Any]] = list(prior_chunks)
    _status(job_dir, "running", status_chunks, setup_seconds, 0)
    try:
        for chunk in chunks:
            chunk_id = chunk["id"]
            current = _read_json(job_dir / "status.json")
            old = next((item for item in current.get("chunks", []) if item.get("id") == chunk_id), {})
            if chunk_id not in target_ids and old.get("state") == "completed":
                continue
            seed = requested.get(chunk_id, int(time.time_ns() % 2_147_483_647))
            take = _take_number(audio_dir, chunk_id)
            with tempfile.TemporaryDirectory(dir=audio_dir) as temporary:
                samples = np.asarray(synthesize_chunk(chunk["text"], voice_ref, seed, model_dir), dtype=np.float32)
                wav_path = Path(temporary) / f"{chunk_id}.wav"
                mp3_path = audio_dir / f"{chunk_id}_take{take:02d}.mp3"
                _write_wav(wav_path, samples, sample_rate)
                _encode_mp3(wav_path, mp3_path)
            entry = {"id": chunk_id, "sentence_id": chunk.get("sentence_id", chunk_id), "text": chunk["text"], "pause_after_ms": chunk["pause_after_ms"], "duration_seconds": round(len(samples) / sample_rate, 3), "seed": seed, "take": take, "file": str(mp3_path.relative_to(job_dir)), "state": "completed"}
            status_chunks = [item for item in status_chunks if item.get("id") != chunk_id] + [entry]
            _status(job_dir, "running", sorted(status_chunks, key=lambda item: item["id"]), setup_seconds, time.monotonic() - generation_started)
        status_chunks = sorted(status_chunks, key=lambda item: item["id"])
        pause_by_id = {chunk["id"]: chunk["pause_after_ms"] for chunk in chunks}
        for item in status_chunks:
            item["pause_after_ms"] = pause_by_id.get(item["id"], _pause_after_ms(item.get("pause_after_ms", 200)))
        cursor = 0.0
        for index, item in enumerate(status_chunks):
            item["start_seconds"] = round(cursor, 3)
            cursor += float(item.get("duration_seconds", 0))
            pause_seconds = item["pause_after_ms"] / 1000 if index < len(status_chunks) - 1 else 0.0
            item["pause_after_seconds"] = pause_seconds
            cursor += pause_seconds
            item["end_seconds"] = round(cursor - pause_seconds, 3)
        with tempfile.TemporaryDirectory(dir=audio_dir) as temporary:
            wav_parts = []
            available_chunks = [(chunk, _latest_take(audio_dir, chunk["id"])) for chunk in chunks]
            available_chunks = [(chunk, take_path) for chunk, take_path in available_chunks if take_path is not None]
            for index, (chunk, take_path) in enumerate(available_chunks):
                part_wav = Path(temporary) / f"{index:03d}.wav"
                subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(take_path), str(part_wav)], check=True)
                with wave.open(str(part_wav), "rb") as source:
                    wav_parts.append(np.frombuffer(source.readframes(source.getnframes()), dtype="<i2").astype(np.float32) / 32767)
                if index < len(available_chunks) - 1:
                    wav_parts.append(np.zeros(int(sample_rate * chunk["pause_after_ms"] / 1000), dtype=np.float32))
            joined = np.concatenate(wav_parts) if wav_parts else np.zeros(0, dtype=np.float32)
            joined_wav = job_dir / "narration.wav"
            _write_wav(joined_wav, joined, sample_rate)
            _encode_mp3(joined_wav, job_dir / "narration.mp3")
        joined_wav.unlink(missing_ok=True)
        if regen.get("chunks"):
            (job_dir / "regen.json").replace(job_dir / "regen.consumed.json")
        result = {"job_id": job_dir.name, "state": "completed", "setup_seconds": round(setup_seconds, 3), "generation_seconds": round(time.monotonic() - generation_started, 3), "updated_at": _now(), "chunks": status_chunks, "error": None}
        _atomic_json(job_dir / "status.json", result)
        return result
    except Exception as exc:
        _status(job_dir, "failed", status_chunks, setup_seconds, time.monotonic() - generation_started, str(exc)[:300])
        raise
