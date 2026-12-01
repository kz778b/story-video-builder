"""Diagnose one scout prompt across Gemini request variants.

The report is written as UTF-8. This script never prints or reads secret values;
the application settings loader reads GEMINI_API_KEY internally.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.llm import GeminiProvider
from app.settings import settings


def main() -> int:
    config = settings()
    if config.get("stub_mode", True):
        print("Set stub_mode: false in config.yaml before running the live diagnostic.")
        return 2
    key = config.get("gemini_api_key")
    if not key:
        print("GEMINI_API_KEY is not configured.")
        return 2
    provider = GeminiProvider(str(config["model"]), key, 90)
    prompt = "Search in Burmese and English for one obscure, documented-but-little-told Myanmar local belief or strange place. Return plain-text notes with concrete details and do not invent sources."
    variants = [
        {"name": "a_plain_grounded", "grounded": True, "json_mode": False, "max_output_tokens": 1200},
        {"name": "b_json_without_search", "grounded": False, "json_mode": True, "max_output_tokens": 1200},
        {"name": "c_larger_output", "grounded": True, "json_mode": False, "max_output_tokens": 4000},
        {"name": "d_low_thinking", "grounded": True, "json_mode": False, "max_output_tokens": 1200, "thinking_budget": 0},
        {"name": "e_short_prompt", "grounded": True, "json_mode": False, "max_output_tokens": 1200, "prompt": "Search Burmese and English for one obscure Myanmar historical mystery. Plain-text notes only."},
    ]
    report = {"created_at": datetime.now(timezone.utc).isoformat(), "model": str(config["model"]), "variants": []}
    for variant in variants:
        started = time.monotonic()
        call = {"name": variant["name"], "works": False, "elapsed_seconds": None}
        try:
            payload = provider.generate(variant.get("prompt", prompt), grounded=variant.get("grounded", False), json_mode=variant.get("json_mode", False), max_output_tokens=variant.get("max_output_tokens"), thinking_budget=variant.get("thinking_budget"))
            text = payload.get("text", "")
            call.update({"works": bool(text), "finish_reason": payload.get("finish_reason"), "prompt_feedback": payload.get("prompt_feedback"), "thoughts_tokens": payload.get("thoughts_tokens", 0), "candidate_count": 1 if text else 0, "text_returned": bool(text), "grounding_metadata_exists": bool(payload.get("sources")), "source_count": len(payload.get("sources", [])), "error_type": payload.get("error_type"), "text_preview": text[:500] if text else ""})
        except Exception as exc:
            call.update({"exception_type": type(exc).__name__, "exception_message": str(exc)})
        call["elapsed_seconds"] = round(time.monotonic() - started, 3)
        report["variants"].append(call)
    out_dir = ROOT / "diagnostic_reports"
    out_dir.mkdir(exist_ok=True)
    output = out_dir / f"scout-diagnosis-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
