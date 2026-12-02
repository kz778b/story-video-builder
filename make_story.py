"""Create a Burmese narrated story package from the command line.

This CLI is intentionally independent of the FastAPI web application. It never
starts a server or uses the web app's job/background-worker machinery.
"""
from __future__ import annotations

import argparse
import re
import sys
import wave
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import yaml
from dotenv import load_dotenv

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
    key = __import__("os").environ.get("GEMINI_API_KEY")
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
        # Preserve sentence-end splitting as much as possible; a long sentence
        # is split at Burmese comma/space boundaries only as a last resort.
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--topic", required=True)
    parser.add_argument("--minutes", type=float, required=True)
    parser.add_argument("--voice", choices=["shoon", "thazin", "ko-banyar", "htet-myat"], default="shoon")
    args = parser.parse_args()
    if args.minutes <= 0:
        parser.error("--minutes must be positive")
    config = load_config()
    output_dir = ROOT / "output" / datetime.now().strftime("%Y%m%d-%H%M%S")
    output_dir.mkdir(parents=True, exist_ok=True)
    script_path = output_dir / "script.txt"
    chunks_path = output_dir / "chunks.txt"
    prompts_path = output_dir / "prompts.txt"
    print(f"Output directory: {output_dir}")
    script = ""
    chunks: list[str] = []
    narration_path: Path | None = None
    try:
        print("1/5 Writing natural spoken Burmese narration…")
        target_words = round(args.minutes * float(config.get("words_per_minute", 145)))
        script = call_gemini(f"""Write a Burmese narration for YouTube, in natural spoken Burmese (ပြောစကား), not literary written style.
Topic: {args.topic}
Target approximately {target_words} Burmese words for {args.minutes} minutes. Put a strong hook in the first two sentences. Use concrete specific details. End with an unresolved or surprising detail. Do not moralize and do not add a life lesson. If the topic mixes documented history and folklore, clearly say which is documented and which is folklore inside the narration. Return narration only, with no headings or notes.""", config)
        script_path.write_text(script + "\n", encoding="utf-8")
        print(f"  saved {script_path}")
    except Exception as exc:
        print(f"  ERROR: could not write narration: {safe_error(exc)}")
        if script:
            script_path.write_text(script + "\n", encoding="utf-8")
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
        print("3/5 Synthesizing Burmese narration with Nara Mini v1…")
        if not chunks:
            raise RuntimeError("no narration chunks are available")
        _, narration_path, seconds = synthesize_chunks(chunks, args.voice, output_dir)
        print(f"  saved {narration_path} ({int(seconds // 60)}m {int(seconds % 60)}s)")
    except Exception as exc:
        print(f"  ERROR: audio synthesis failed: {safe_error(exc)}")
    try:
        print("4/5 Writing consistent English image prompts for Google Flow…")
        seconds = max(1.0, (narration_path.stat().st_size if narration_path and narration_path.exists() else len(script)) / 1000)
        prompt_count = max(1, round(seconds / 20))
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
