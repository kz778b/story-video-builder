"""RunPod Serverless voice worker (VoxCPM2, reference-voice cloning).

Input:
  {
    "chunks": [{"id": "s001", "text": "..."}],
    "voice": "na_ngal",
    "reference_wav_b64": "...",          # or reference_wav_path / volume path
    "reference_text": "...",             # or reference_text_path / volume path
    "lexicon": {"word": "spoken form"}   # optional
  }

Output:
  {
    "audio_mp3_b64": "...",              # or an audio_url if a handler variant returns one
    "timings": [{"id": "s001", "dur_sec": 4.21}],
    "duration_seconds": 690.7,
    "sample_rate": 48000,
    "voice": "na_ngal"
  }

The model can be baked into the image (VOXCPM_MODEL_DIR) or loaded by name
(VOXCPM_MODEL, default openbmb/VoxCPM2). A RunPod network volume can hold
voices under /runpod-volume/voices/<voice>.wav and <voice>.txt.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import tempfile
import time
import unicodedata
import wave
from pathlib import Path
from typing import Any

DEFAULT_MODEL = os.environ.get("VOXCPM_MODEL", "openbmb/VoxCPM2")
MODEL_DIR = os.environ.get("VOXCPM_MODEL_DIR", "")
VOLUME_DIR = Path(os.environ.get("RUNPOD_VOLUME_DIR", "/runpod-volume"))
PAUSE_SECONDS = 0.2
CFG_VALUE = 2.0
INFERENCE_TIMESTEPS = 10
SAMPLE_RATE_FALLBACK = 48000

_MODEL = None


def _normalize_text(text: str, lexicon: dict[str, str] | None = None) -> str:
    text = unicodedata.normalize("NFC", str(text or ""))
    text = text.replace("\u200b", "").replace("\u200c", "")
    text = re.sub(r"\s+", " ", text).strip()
    for word, spoken in sorted((lexicon or {}).items(), key=lambda kv: -len(kv[0])):
        if word:
            text = text.replace(str(word), str(spoken))
    return text


def _resolve_lexicon(input_data: dict[str, Any]) -> dict[str, str]:
    raw = input_data.get("lexicon")
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items() if str(k)}
    path = input_data.get("lexicon_path")
    if path:
        try:
            data = json.loads(Path(str(path)).read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items() if str(k)}
        except (OSError, ValueError, UnicodeDecodeError):
            pass
    return {}


def _resolve_reference(input_data: dict[str, Any]) -> tuple[Path, str, tempfile.TemporaryDirectory | None]:
    """Return (reference_wav_path, reference_text, temp_dir_to_keep_alive)."""
    voice = str(input_data.get("voice") or "na_ngal").strip() or "na_ngal"
    temp_dir: tempfile.TemporaryDirectory | None = None
    wav_b64 = input_data.get("reference_wav_b64")
    if isinstance(wav_b64, str) and wav_b64.strip():
        temp_dir = tempfile.TemporaryDirectory(prefix="runpod-voice-ref-")
        wav_path = Path(temp_dir.name) / f"{voice}.wav"
        wav_path.write_bytes(base64.b64decode(wav_b64))
    else:
        raw_path = input_data.get("reference_wav_path")
        candidates = []
        if raw_path:
            candidates.append(Path(str(raw_path)))
        candidates.extend([
            VOLUME_DIR / "voices" / f"{voice}.wav",
            VOLUME_DIR / f"{voice}.wav",
        ])
        wav_path = next((p for p in candidates if p.is_file()), candidates[0])
        if not wav_path.is_file():
            raise ValueError(
                f"reference_wav_b64 or reference_wav_path is required (missing {wav_path})"
            )

    text = input_data.get("reference_text")
    if not isinstance(text, str) or not text.strip():
        raw_text_path = input_data.get("reference_text_path")
        candidates = []
        if raw_text_path:
            candidates.append(Path(str(raw_text_path)))
        candidates.extend([
            VOLUME_DIR / "voices" / f"{voice}.txt",
            VOLUME_DIR / f"{voice}.txt",
        ])
        text_path = next((p for p in candidates if p.is_file()), None)
        if text_path is None:
            if temp_dir:
                temp_dir.cleanup()
            raise ValueError("reference_text or reference_text_path is required")
        text = text_path.read_text(encoding="utf-8")
    text = text.strip()
    if not text:
        if temp_dir:
            temp_dir.cleanup()
        raise ValueError("reference text is empty")
    return wav_path, text, temp_dir


def _validate_chunks(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("input.chunks must be a non-empty list")
    chunks: list[dict[str, str]] = []
    for index, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            raise ValueError(f"chunk {index} must be an object")
        chunk_id = str(item.get("id") or "").strip()
        text = str(item.get("text") or "").strip()
        if not chunk_id:
            raise ValueError(f"chunk {index} is missing id")
        if not text:
            raise ValueError(f"chunk {index} ({chunk_id}) is missing text")
        chunks.append({"id": chunk_id, "text": text})
    return chunks


def _check_torch_compat() -> str:
    """VoxCPM 2.0.3 uses @torch.jit.script; torch >= 2.16 removed it."""
    import torch

    version = str(getattr(torch, "__version__", "unknown"))
    if not hasattr(getattr(torch, "jit", None), "script"):
        raise RuntimeError(
            f"Incompatible torch {version}: torch.jit.script is missing. "
            "voxcpm 2.0.3 needs torch==2.5.1 (TorchScript was removed in newer torch). "
            "Rebuild the RunPod worker image from runpod_worker/Dockerfile."
        )
    return version


def _load_model():
    global _MODEL
    if _MODEL is None:
        _check_torch_compat()
        from voxcpm import VoxCPM  # imported lazily so pure helpers stay testable

        source = MODEL_DIR if MODEL_DIR and Path(MODEL_DIR).exists() else DEFAULT_MODEL
        started = time.time()
        _MODEL = VoxCPM.from_pretrained(source, load_denoiser=False)
        print(f"VoxCPM ready from {source} in {time.time() - started:.1f}s", flush=True)
    return _MODEL


def _encode_mp3(samples, sample_rate: int) -> bytes:
    import numpy as np

    pcm = (np.clip(np.asarray(samples, dtype=np.float32), -1, 1) * 32767).astype("<i2")
    with tempfile.TemporaryDirectory(prefix="runpod-voice-audio-") as tmp:
        wav_path = Path(tmp) / "narration.wav"
        mp3_path = Path(tmp) / "narration.mp3"
        with wave.open(str(wav_path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(int(sample_rate))
            handle.writeframes(pcm.tobytes())
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(wav_path),
             "-codec:a", "libmp3lame", "-q:a", "2", str(mp3_path)],
            check=True,
        )
        return mp3_path.read_bytes()


def process(input_data: dict[str, Any], model: Any = None) -> dict[str, Any]:
    """Synthesize all chunks and return transport-friendly output."""
    if not isinstance(input_data, dict):
        raise ValueError("input must be an object")
    chunks = _validate_chunks(input_data.get("chunks"))
    voice = str(input_data.get("voice") or "na_ngal").strip() or "na_ngal"
    ref_wav_path, ref_text, temp_ref = _resolve_reference(input_data)
    try:
        import numpy as np

        lexicon = _resolve_lexicon(input_data)
        model = model or _load_model()
        rate = int(getattr(getattr(model, "tts_model", None), "sample_rate", 0) or SAMPLE_RATE_FALLBACK)
        cfg_value = float(input_data.get("cfg_value") or CFG_VALUE)
        timesteps = int(input_data.get("inference_timesteps") or INFERENCE_TIMESTEPS)
        parts = []
        timings: list[dict[str, Any]] = []
        started = time.time()
        for index, chunk in enumerate(chunks):
            wav = model.generate(
                text=_normalize_text(chunk["text"], lexicon),
                prompt_wav_path=str(ref_wav_path),
                prompt_text=_normalize_text(ref_text, lexicon),
                reference_wav_path=str(ref_wav_path),
                cfg_value=cfg_value,
                inference_timesteps=timesteps,
                normalize=False,
                denoise=False,
                retry_badcase=True,
            )
            samples = np.asarray(wav, dtype=np.float32).reshape(-1)
            peak = float(np.max(np.abs(samples))) if samples.size else 0.0
            if peak > 0:
                samples = samples * min(0.89 / peak, 6.0)
            parts.append(samples)
            if index < len(chunks) - 1:
                parts.append(np.zeros(int(rate * PAUSE_SECONDS), dtype=np.float32))
            dur_sec = round(len(samples) / rate, 3)
            timings.append({"id": chunk["id"], "dur_sec": dur_sec})
            print(f"[{index + 1}/{len(chunks)}] {chunk['id']} {dur_sec:.2f}s "
                  f"(total {time.time() - started:.0f}s)", flush=True)
        audio = np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
        mp3 = _encode_mp3(audio, rate)
        return {
            "audio_mp3_b64": base64.b64encode(mp3).decode("ascii"),
            "timings": timings,
            "duration_seconds": round(sum(float(t["dur_sec"]) for t in timings)
                                      + PAUSE_SECONDS * max(0, len(timings) - 1), 3),
            "sample_rate": rate,
            "voice": voice,
        }
    finally:
        if temp_ref is not None:
            temp_ref.cleanup()


def handler(job: dict[str, Any]) -> dict[str, Any]:
    payload = job.get("input") if isinstance(job, dict) else None
    return process(payload or {})


if __name__ == "__main__":
    import runpod

    runpod.serverless.start({"handler": handler})
