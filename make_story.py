"""Create a Burmese narrated story package from the command line.

This CLI is independent of the FastAPI web application. It never starts a
server or uses the web app's job/background-worker machinery.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import wave
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import yaml
from dotenv import load_dotenv
from style_tools import load_style, self_check, style_prompt

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")


def load_config() -> dict[str, Any]:
    with (ROOT / "config.yaml").open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def safe_error(exc: Exception) -> str:
    message = re.sub(r"(?i)(api[_ -]?key|token|authorization|bearer)\s*[:=]\s*[^\s,;}]+", r"\1=[REDACTED]", str(exc))
    message = re.sub(r"AIza[0-9A-Za-z_-]{20,}|sk-[0-9A-Za-z_-]{16,}", "[REDACTED]", message)
    return message[:300]


def call_gemini(prompt: str, config: dict[str, Any], *, max_output_tokens: int = 8192) -> str:
    if config.get("stub_mode", False):
        return "မင်္ဂလာပါ။ ဒီဇာတ်လမ်းက စမ်းသပ်အသုံးပြုရန်အတွက် ဖြစ်ပါတယ်။ နောက်ဆုံးမှာ အဖြေမရသေးတဲ့ မေးခွန်းတစ်ခု ကျန်ခဲ့ပါတယ်။"
    import os
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not configured")
    from google import genai
    timeout_seconds = float(config.get("timeout_seconds", 240))
    client = genai.Client(api_key=key, http_options={"timeout": int(timeout_seconds * 1000)})
    try:
        response = client.models.generate_content(
            model=str(config.get("model", "gemini-3.8-flash")),
            contents=prompt,
            config={"max_output_tokens": max_output_tokens},
        )
        text = getattr(response, "text", "") or ""
        if not text.strip():
            raise RuntimeError("Gemini returned an empty response")
        return text.strip()
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()


def split_sentences(text: str, limit: int = 300) -> list[str]:
    sentences = [part.strip() for part in re.split(r"(?<=[။!?…])\s+|\n+", text) if part.strip()]
    chunks: list[str] = []
    current = ""
    for sentence in sentences:
        if len(sentence) <= limit and (not current or len(current) + 1 + len(sentence) <= limit):
            current = f"{current} {sentence}".strip()
            continue
        if current:
            chunks.append(current)
            current = ""
        if len(sentence) <= limit:
            current = sentence
            continue
        remainder = sentence
        while len(remainder) > limit:
            cut = max(remainder.rfind("၊", 0, limit), remainder.rfind(" ", 0, limit))
            cut = cut if cut > 0 else limit
            chunks.append(remainder[:cut].strip())
            remainder = remainder[cut:].strip()
        current = remainder
    if current:
        chunks.append(current)
    return chunks


def split_colab_chunks(text: str, limit: int = 180) -> list[str]:
    """Prefer Burmese sentence/comma endings; never split at an arbitrary byte."""
    units = [part.strip() for part in re.split(r"(?<=[။၊])\s*", text) if part.strip()]
    chunks: list[str] = []
    current = ""
    for unit in units:
        if current and len(current) + 1 + len(unit) <= limit:
            current = f"{current} {unit}".strip()
        elif current:
            chunks.append(current)
            current = unit
        else:
            current = unit
    if current:
        chunks.append(current)
    return chunks


def write_wav(path: Path, samples: np.ndarray, sample_rate: int = 24000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        output.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())


def synthesize_chunks(chunks: list[str], voice: str, output_dir: Path) -> tuple[list[Path], Path, float]:
    model_root = ROOT / "nara-mini-v1" / "onnx"
    if voice not in {"shoon", "thazin", "ko-banyar", "htet-myat"}:
        raise ValueError(f"Unknown voice: {voice}")
    sys.path.insert(0, str(ROOT / "nara-mini-v1"))
    from synthesize import synthesize
    wav_paths: list[Path] = []
    audio_parts: list[np.ndarray] = []
    pause = np.zeros(4800, dtype=np.float32)
    for index, chunk in enumerate(chunks, 1):
        print(f"  audio chunk {index}/{len(chunks)}")
        samples = synthesize(model_root / voice, chunk)
        path = output_dir / f"chunk_{index:03d}.wav"
        write_wav(path, samples)
        wav_paths.append(path)
        if audio_parts:
            audio_parts.append(pause)
        audio_parts.append(samples)
    joined = np.concatenate(audio_parts) if audio_parts else np.zeros(0, dtype=np.float32)
    joined_path = output_dir / "narration.wav"
    write_wav(joined_path, joined)
    return wav_paths, joined_path, joined.size / 24000


def prepare_colab_job(script: str, topic: str, minutes: float, voice: str, output_root: Path) -> Path:
    voice_job = output_root / "voice_job"
    voice_job.mkdir(parents=True, exist_ok=True)
    chunks = split_colab_chunks(script, 180)
    (voice_job / "chunks.json").write_text(json.dumps({
        "job_id": output_root.name,
        "voice": voice,
        "chunks": [{"id": f"{index:03d}", "text": chunk} for index, chunk in enumerate(chunks, 1)],
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (voice_job / "request.json").write_text(json.dumps({
        "job_id": output_root.name,
        "topic": topic,
        "minutes": minutes,
        "voice": voice,
        "voice_reference": "voice_ref.wav",
        "created_at": datetime.now().isoformat(),
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return voice_job


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--topic", required=True)
    parser.add_argument("--minutes", type=float, required=True)
    parser.add_argument("--voice", choices=["shoon", "thazin", "ko-banyar", "htet-myat"], default="shoon")
    parser.add_argument("--voice-source", choices=["local", "colab_job"], default="local")
    parser.add_argument("--narration-file", type=Path, help="Use a returned narration.mp3/wav and skip local voice synthesis")
    args = parser.parse_args()
    if args.minutes <= 0:
        parser.error("--minutes must be positive")
    config = load_config()
    job_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    output_root = ROOT / ("out" if args.voice_source == "colab_job" else "output") / job_id
    output_root.mkdir(parents=True, exist_ok=True)
    script_path = output_root / "script.txt"
    chunks_path = output_root / "chunks.txt"
    prompts_path = output_root / "prompts.txt"
    print(f"Output directory: {output_root}")
    script = ""
    chunks: list[str] = []
    narration_path: Path | None = None
    try:
        print("1/5 Writing natural spoken Burmese narration…")
        target_words = round(args.minutes * float(config.get("words_per_minute", 145)))
        learned_stats, guide, refs = load_style(ROOT)
        samples = [path.read_text(encoding="utf-8") for path in (ROOT / "style" / "samples").glob("*.txt")] if (ROOT / "style" / "samples").exists() else []
        prompt = style_prompt(learned_stats.get("stats", learned_stats), guide, refs, args.topic, "", target_words)
        script = call_gemini(prompt, config)
        check = self_check(script, samples, learned_stats.get("stats", learned_stats), float(config.get("style", {}).get("stats_tolerance", 0.35)))
        rewrites = 0
        while not check["ok"] and rewrites < 2:
            rewrites += 1
            script = call_gemini(prompt + "\nFix exactly these issues without borrowing any sample wording:\n" + json.dumps(check, ensure_ascii=False), config)
            check = self_check(script, samples, learned_stats.get("stats", learned_stats), float(config.get("style", {}).get("stats_tolerance", 0.35)))
        (output_root / "style_check.json").write_text(json.dumps({"check": check, "rewrites": rewrites}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        script_path.write_text(script + "\n", encoding="utf-8")
        print(f"  saved {script_path}")
    except Exception as exc:
        print(f"  ERROR: could not write narration: {safe_error(exc)}")
    try:
        print("2/5 Splitting narration at sentence ends…")
        if not script:
            raise RuntimeError("no narration script is available")
        chunks = split_sentences(script, 300)
        chunks_path.write_text("\n\n--- CHUNK ---\n\n".join(chunks) + "\n", encoding="utf-8")
        print(f"  saved {len(chunks)} chunks to {chunks_path}")
    except Exception as exc:
        print(f"  ERROR: could not split narration: {safe_error(exc)}")
    try:
        if args.voice_source == "colab_job":
            print("3/5 Preparing Colab voice job…")
            voice_job = prepare_colab_job(script, args.topic, args.minutes, args.voice, output_root)
            print(f"  saved {voice_job}")
            print(f"  Upload {voice_job} renamed to {output_root.name} into My Drive/StoryVoice/jobs/")
            print("  Upload colab/voice_worker.py into My Drive/StoryVoice/code/voice_worker.py")
            print("  Upload voice_ref.mp3 or voice_ref.wav into My Drive/StoryVoice/")
            print("  Afterwards download My Drive/StoryVoice/jobs/" + output_root.name + "/audio/narration.mp3")
        elif args.narration_file:
            print("3/5 Using returned narration file…")
            source = args.narration_file.expanduser().resolve()
            if not source.exists():
                raise FileNotFoundError(source)
            narration_path = output_root / f"narration{source.suffix.lower()}"
            shutil.copy2(source, narration_path)
            print(f"  copied {narration_path}")
        else:
            print("3/5 Synthesizing Burmese narration with Nara Mini v1…")
            if not chunks:
                raise RuntimeError("no narration chunks are available")
            _, narration_path, seconds = synthesize_chunks(chunks, args.voice, output_root)
            print(f"  saved {narration_path} ({int(seconds // 60)}m {int(seconds % 60)}s)")
    except Exception as exc:
        print(f"  ERROR: voice step failed: {safe_error(exc)}")
    try:
        print("4/5 Writing consistent English image prompts for Google Flow…")
        prompt_count = max(1, round(max(args.minutes * 60, 1) / 20))
        prompts = call_gemini(f"""Write {prompt_count} English image prompts for Google Flow for this Burmese narration.
Create one prompt per approximately 20 seconds. Every prompt must repeat one consistent visual style description and maintain the same characters, setting, era, palette, and cinematic composition. Do not add text, moral lessons, or explanations. Number the prompts.
NARRATION:
{script}""", config)
        prompts_path.write_text(prompts + "\n", encoding="utf-8")
        print(f"  saved {prompts_path}")
    except Exception as exc:
        print(f"  ERROR: image prompt generation failed: {safe_error(exc)}")
    print("5/5 Finished.")
    print("Summary:")
    for path in (script_path, chunks_path, narration_path, prompts_path):
        if path:
            print(f"  {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
