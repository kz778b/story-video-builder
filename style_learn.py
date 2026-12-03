from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
import yaml

from style_tools import sentences, style_stats

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")


def config() -> dict[str, Any]:
    with (ROOT / "config.yaml").open(encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def gemini(prompt: str, cfg: dict[str, Any]) -> tuple[str, int]:
    if cfg.get("stub_mode", False):
        return "စမ်းသပ်ပြောစကား ဇာတ်လမ်းတိုတစ်ပုဒ် ဖြစ်ပါတယ်။ မိုးပြီးနောက် အိမ်ဟောင်းနားမှာ အလင်းတစ်စင်း ပေါ်လာခဲ့တယ်။ ဘာကြောင့်လဲဆိုတာ ဒီနေ့ထိ မသိရသေးပါဘူး။", 0
    import os
    from google import genai
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not configured")
    client = genai.Client(api_key=key, http_options={"timeout": int(float(cfg.get("timeout_seconds", 240)) * 1000)})
    try:
        response = client.models.generate_content(model=str(cfg.get("model")), contents=prompt, config={"max_output_tokens": 8192})
        usage = getattr(response, "usage_metadata", None)
        tokens = int(getattr(usage, "prompt_token_count", 0) or 0) + int(getattr(usage, "candidates_token_count", 0) or 0)
        return (getattr(response, "text", "") or "").strip(), tokens
    finally:
        close = getattr(client, "close", None)
        if callable(close): close()


def main() -> int:
    cfg = config(); sample_dir = ROOT / "style" / "samples"; files = sorted(sample_dir.glob("*.txt"), key=lambda p: (not p.name.startswith("best_"), p.name))
    if not files:
        print("No UTF-8 .txt files found in style/samples/")
        return 1
    samples = [path.read_text(encoding="utf-8") for path in files]
    combined = "\n\n--- SAMPLE ---\n\n".join(samples)
    max_chars = int(cfg.get("style", {}).get("max_input_chars", 60000))
    combined = combined[:max_chars]
    style_dir = ROOT / "style"; style_dir.mkdir(exist_ok=True)
    stats = style_stats("\n\n".join(samples))
    (style_dir / "style_stats.json").write_text(json.dumps({"files": [p.name for p in files], "stats": stats}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Loaded {len(files)} samples; local stats saved.")
    guide_prompt = f"""Analyze these Burmese scripts as style data only. Write a Burmese style guide describing tone, spoken register, common sentence endings/particles, hook patterns, tension building, beat transitions, listener address, and overused cliches to avoid. Do not quote more than 10 consecutive words from any sample. Describe patterns, never copy content.\n\n{combined}"""
    try:
        guide, tokens = gemini(guide_prompt, cfg)
        (style_dir / "style_guide.md").write_text(guide + "\n", encoding="utf-8")
        print(f"Style guide saved; tokens used: {tokens}")
    except Exception as exc:
        print(f"Style guide failed: {exc}")
    excerpts = []
    for sample in samples:
        for sentence in sentences(sample):
            if 20 <= len(sentence) <= 600:
                excerpts.append(sentence)
    excerpts = excerpts[:3]
    (style_dir / "rhythm_refs.md").write_text("# Rhythm references\n\n" + "\n\n---\n\n".join(excerpts) + "\n", encoding="utf-8")
    print("Saved 3-or-fewer rhythm references.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
