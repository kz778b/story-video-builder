"""Kaggle cloud voice: push chunks as private dataset, run GPU kernel, fetch narration.

One-time: kaggle.json at repo root (gitignored). Model comes from the public
Kaggle dataset llolzz/voxcpm2-model mounted as kernel input, so no model
download happens per run. Job data (chunks + reference voice) goes up as the
user's own private dataset storyvoice-job, versioned per run.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
USERNAME = "oyworkspace"
JOB_DATASET = f"{USERNAME}/storyvoice-job"
MODEL_DATASET = "llolzz/voxcpm2-model"
KERNEL = f"{USERNAME}/storyvoice-voice"

KERNEL_CODE = r'''
import json, os, re, subprocess, sys, time, unicodedata, wave
from pathlib import Path

subprocess.run([sys.executable, "-m", "pip", "install", "-q", "voxcpm==2.0.3", "soundfile"], check=True)

IN = Path("/kaggle/input")
print("input tree:", [str(x) for x in IN.rglob("*")][:50], flush=True)
job_dir = next(p.parent for p in IN.rglob("chunks.json"))
model_dir = None
for p in IN.rglob("config.json"):
    if "voxcpm" in str(p).lower() or (p.parent / "model.safetensors").exists():
        model_dir = p.parent
        break
print("job:", job_dir, "model:", model_dir, flush=True)

payload = json.loads((job_dir / "chunks.json").read_text(encoding="utf-8"))
chunks = payload["chunks"]
voice = payload.get("voice", "oarya")
ref_wav = job_dir / f"{voice}.wav"
ref_text = (job_dir / f"{voice}.txt").read_text(encoding="utf-8").strip()
try:
    lexicon = json.loads((job_dir / "lexicon.json").read_text(encoding="utf-8"))
except Exception:
    lexicon = {}

def normalize(text):
    text = unicodedata.normalize("NFC", text)
    text = text.replace("\u200b", "").replace("\u200c", "")
    text = re.sub(r"\s+", " ", text).strip()
    for word, spoken in sorted(lexicon.items(), key=lambda kv: -len(kv[0])):
        text = text.replace(word, spoken)
    return text

from voxcpm import VoxCPM
started = time.time()
model = VoxCPM.from_pretrained(str(model_dir) if model_dir else "openbmb/VoxCPM2",
                               load_denoiser=False)
print(f"model ready {time.time()-started:.0f}s", flush=True)
rate = int(model.tts_model.sample_rate)

import numpy as np
# Merge short chunks into sentence-sized groups so pauses fall at natural
# phrase boundaries, not mid-phrase. Per-chunk seconds are split back by
# character proportion for image sync.
groups, current = [], []
for chunk in chunks:
    current.append(chunk)
    joined = " ".join(c["text"] for c in current)
    if joined.rstrip().endswith("။") or len(joined) >= 220:
        groups.append(current); current = []
if current:
    if groups and len(" ".join(c["text"] for c in current)) < 40:
        groups[-1].extend(current)
    else:
        groups.append(current)
print(f"{len(chunks)} chunks -> {len(groups)} voice groups", flush=True)
parts, status_chunks = [], []
for i, group in enumerate(groups, 1):
    text = " ".join(c["text"] for c in group)
    print(f"[{i}/{len(groups)}] {group[0]['id']}-{group[-1]['id']} {len(text)} chars", flush=True)
    wav = model.generate(text=normalize(text),
                         prompt_wav_path=str(ref_wav),
                         prompt_text=normalize(ref_text),
                         reference_wav_path=str(ref_wav),
                         cfg_value=2.0, inference_timesteps=10,
                         normalize=False, denoise=False, retry_badcase=True)
    samples = np.asarray(wav, dtype=np.float32).reshape(-1)
    peak = float(np.max(np.abs(samples))) if samples.size else 0.0
    if peak > 0:
        samples = samples * min(0.89 / peak, 6.0)
    parts.append(samples)
    parts.append(np.zeros(int(rate * 0.2), dtype=np.float32))
    total_chars = sum(len(c["text"]) for c in group) or 1
    for c in group:
        status_chunks.append({"id": c["id"], "state": "completed",
                              "seconds": round(len(samples) / rate * len(c["text"]) / total_chars, 2)})

narration = np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
out = Path("/kaggle/working")
pcm = (np.clip(narration, -1, 1) * 32767).astype("<i2")
with wave.open(str(out / "narration.wav"), "wb") as f:
    f.setnchannels(1); f.setsampwidth(2); f.setframerate(rate)
    f.writeframes(pcm.tobytes())
subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(out / "narration.wav"),
                "-codec:a", "libmp3lame", "-q:a", "2", str(out / "narration.mp3")], check=True)
(out / "status.json").write_text(json.dumps({
    "state": "completed", "voice": voice, "done": len(chunks),
    "total": len(chunks), "chunks": status_chunks,
    "seconds": round(len(narration) / rate, 2),
}, ensure_ascii=False, indent=2), encoding="utf-8")
print("DONE", len(narration) / rate, "s", flush=True)
'''


def _env() -> dict:
    env = dict(os.environ)
    env["KAGGLE_CONFIG_DIR"] = str(ROOT)
    env["PYTHONUTF8"] = "1"
    return env


def _run(args: list[str], log) -> subprocess.CompletedProcess:
    log("$ kaggle " + " ".join(args))
    result = subprocess.run([sys.executable, "-m", "kaggle", *args],
                            capture_output=True, text=True, env=_env(),
                            encoding="utf-8", errors="replace")
    for line in (result.stdout + result.stderr).strip().splitlines():
        log(line)
    return result


def run_cloud_voice(job_folder: str, log=print) -> dict:
    folder = Path(job_folder)
    voice_dir = folder / "voice_job"
    voice_dir.mkdir(parents=True, exist_ok=True)
    if not (voice_dir / "chunks.json").exists():
        from .stages.voice import split_script
        job = json.loads((folder / "job.json").read_text(encoding="utf-8"))
        script = job.get("input", {}).get("script", "")
        texts = split_script(script, limit=220)
        payload = {"job_id": folder.name, "voice": "oarya",
                   "chunks": [{"id": f"s{i:03d}", "sentence_id": f"s{i:03d}", "text": t}
                              for i, t in enumerate(texts, 1)]}
        (voice_dir / "chunks.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        log(f"Chunks {len(texts)} ခု ဖြတ်ပြီးပြီ။")
    payload = json.loads((voice_dir / "chunks.json").read_text(encoding="utf-8"))
    voice = payload.get("voice", "oarya")
    job_dataset = f"{USERNAME}/storyvoice-job-{folder.name}"
    kernel = f"{USERNAME}/storyvoice-voice-{folder.name}"
    if not (ROOT / "kaggle.json").exists():
        raise RuntimeError("kaggle.json မတွေ့ပါ။ Repo folder ထဲ ထည့်ပေးပါ။")
    staging = voice_dir / "kaggle_staging"
    if staging.exists():
        shutil.rmtree(staging)
    (staging / "dataset").mkdir(parents=True)
    (staging / "kernel").mkdir(parents=True)
    shutil.copy(voice_dir / "chunks.json", staging / "dataset" / "chunks.json")
    for ext in ("wav", "txt"):
        shutil.copy(ROOT / "voices" / f"{voice}.{ext}", staging / "dataset" / f"{voice}.{ext}")
    lexicon = ROOT / "voices" / "lexicon.json"
    if lexicon.exists():
        shutil.copy(lexicon, staging / "dataset" / "lexicon.json")
    (staging / "dataset" / "dataset-metadata.json").write_text(json.dumps({
        "title": f"storyvoice-job-{folder.name}", "id": job_dataset,
        "licenses": [{"name": "CC0-1.0"}],
    }), encoding="utf-8")
    log("Chunks ကို Kaggle private dataset အဖြစ် တင်နေတယ်...")
    result = _run(["datasets", "version", "-p", str(staging / "dataset"),
                   "-m", f"job {folder.name}", "-r", "zip"], log)
    if result.returncode != 0:
        result = _run(["datasets", "create", "-p", str(staging / "dataset"), "-r", "zip"], log)
        if result.returncode != 0:
            raise RuntimeError("Dataset တင်တာ ပျက်တယ်။ Log ကြည့်ပါ။")
    (staging / "kernel" / "voice_kernel.py").write_text(KERNEL_CODE, encoding="utf-8")
    (staging / "kernel" / "kernel-metadata.json").write_text(json.dumps({
        "id": kernel, "title": f"storyvoice-voice-{folder.name}",
        "code_file": "voice_kernel.py", "language": "python",
        "kernel_type": "script", "is_private": True,
        "enable_gpu": True, "enable_internet": True,
        "dataset_sources": [job_dataset, MODEL_DATASET],
        "competition_sources": [], "kernel_sources": [],
    }), encoding="utf-8")
    log("Kaggle GPU kernel ကို run ခိုင်းနေတယ် (T4)...")
    result = _run(["kernels", "push", "-p", str(staging / "kernel")], log)
    if result.returncode != 0:
        raise RuntimeError("Kernel push ပျက်တယ်။ Log ကြည့်ပါ။")
    import re as _re
    m = _re.search(r"versionNumber[^0-9]*(\d+)", result.stdout + result.stderr)
    if m:
        (voice_dir / "kaggle_session.json").write_text(
            json.dumps({"session_id": int(m.group(1))}), encoding="utf-8")
        log(f"Kaggle session {m.group(1)}")
    started = time.time()
    while True:
        result = _run(["kernels", "status", kernel], log)
        text = (result.stdout + result.stderr).lower()
        if "complete" in text:
            break
        if "error" in text or "cancel" in text:
            raise RuntimeError("Kaggle kernel ပျက်တယ်။ Log ကြည့်ပါ။")
        if time.time() - started > 3 * 3600:
            raise RuntimeError("၃ နာရီကျော် စောင့်ပြီးပြီ။ Kaggle မှာ ကိုယ်တိုင် စစ်ပါ။")
        log(f"စောင့်နေတယ်... ({int(time.time() - started)}s)")
        time.sleep(30)
    log("Narration ပြန်ယူနေတယ်...")
    out_dir = staging / "output"
    out_dir.mkdir(exist_ok=True)
    result = _run(["kernels", "output", kernel, "-p", str(out_dir), "-o"], log)
    if result.returncode != 0:
        raise RuntimeError("Output ယူတာ ပျက်တယ်။ Log ကြည့်ပါ။")
    for name in ("narration.mp3", "narration.wav", "status.json"):
        src = out_dir / name
        if src.exists():
            shutil.copy(src, voice_dir / name)
            log(f"ရပြီ: voice_job/{name} ({src.stat().st_size} bytes)")
    if not (voice_dir / "narration.mp3").exists():
        raise RuntimeError("narration.mp3 ပြန်မရပါ။")
    return {"state": "completed", "seconds": int(time.time() - started)}


def stop_cloud_voice(job_folder: str, log=print) -> dict:
    """Cancel the running Kaggle kernel session for this job, if known."""
    import base64
    import urllib.request
    folder = Path(job_folder)
    session_path = folder / "voice_job" / "kaggle_session.json"
    if not session_path.exists():
        return {"state": "no_session"}
    session_id = json.loads(session_path.read_text(encoding="utf-8"))["session_id"]
    creds = json.loads((ROOT / "kaggle.json").read_text(encoding="utf-8"))
    token = base64.b64encode(f"{creds['username']}:{creds['key']}".encode()).decode()
    req = urllib.request.Request(
        f"https://www.kaggle.com/api/v1/kernels/cancel-session/{session_id}",
        data=b"{}", method="POST",
        headers={"Authorization": f"Basic {token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = resp.read().decode("utf-8", "replace")
    log(f"Kaggle session {session_id} cancel: {body[:200]}")
    return {"state": "cancel_requested", "session_id": session_id}


if __name__ == "__main__":
    job = sys.argv[1] if len(sys.argv) > 1 else "jobs/05128d11f9ea"
    print(run_cloud_voice(job))
