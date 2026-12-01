"""Live Gemini diagnostic using the application's provider-agnostic LLM wrapper.

This script never reads, prints, or exposes .env contents. The existing settings
loader reads GEMINI_API_KEY internally from the process environment/.env file.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.jobs import JobStore
from app.llm import GeminiProvider, LLM
from app.settings import jobs_path, settings


def recommended_flash_model(model_names: list[str]) -> str:
    preferred = ("gemini-3.8-flash", "gemini-3.5-flash", "gemini-flash-latest")
    for candidate in preferred:
        if candidate in model_names:
            return candidate
    flash_models = [name for name in model_names if "flash" in name.lower()]
    return flash_models[0] if flash_models else "none"


def main() -> int:
    config = dict(settings())
    config["stub_mode"] = False
    if config.get("provider") != "gemini":
        print("Configured provider is not gemini.", file=sys.stderr)
        return 2
    api_key = config.get("gemini_api_key")
    if not api_key:
        print("GEMINI_API_KEY is not configured.", file=sys.stderr)
        return 2

    provider = GeminiProvider(
        model=str(config["model"]),
        api_key=api_key,
        timeout_seconds=float(config.get("timeout_seconds", 60)),
    )
    llm = LLM(JobStore(), config=config, provider=provider)

    usable_models: list[str] = []
    for model in provider.client.models.list():
        supported = getattr(model, "supported_actions", None) or []
        if not supported or "generateContent" in supported:
            name = str(getattr(model, "name", ""))
            if name:
                usable_models.append(name.removeprefix("models/"))
    for model_name in usable_models:
        print(model_name)

    configured = str(config["model"]).removeprefix("models/")
    if configured not in usable_models:
        flash_models = [name for name in usable_models if "flash" in name.lower()]
        print(f"Configured model unavailable: {configured}", file=sys.stderr)
        print("Available Flash model for config.yaml: " + recommended_flash_model(usable_models), file=sys.stderr)
        return 3

    job = JobStore().create({
        "genres": ["diagnostic"],
        "duration_minutes": 1,
        "topic": "Gemini live diagnostic",
    })
    try:
        result = llm.generate(
            job["id"],
            "diagnostic",
            "မြန်မာဘာသာဖြင့် စာကြောင်း သုံးကြောင်းတိတိပါသော ဇာတ်လမ်းတိုတစ်ပုဒ်ကို ရေးပါ။ စာကြောင်းတိုင်းကို မြန်မာစာဖြင့် ရေးပါ။",
        )
    except RuntimeError as exc:
        flash_models = [name for name in usable_models if "flash" in name.lower()]
        print(f"Configured model request failed: {exc}", file=sys.stderr)
        print("Available Flash model for config.yaml: " + recommended_flash_model(usable_models), file=sys.stderr)
        return 3
    print(result.text)
    usage_path = Path(jobs_path()) / job["id"] / "llm_usage.jsonl"
    print(usage_path.read_text(encoding="utf-8").splitlines()[-1])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
