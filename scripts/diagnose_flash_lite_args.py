"""Probe Gemini model configuration one option at a time.

Usage: python scripts/diagnose_flash_lite_args.py [model]
This prints only step labels and sanitized exception text; it never prints keys or responses.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")


def main() -> int:
    from google import genai
    from google.genai import types

    model = sys.argv[1] if len(sys.argv) > 1 else "gemini-3.5-flash-lite"
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        print("GEMINI_API_KEY is not configured; no live probe was run.")
        return 2
    client = genai.Client(api_key=key, http_options={"timeout": 10000})
    steps = [
        ("baseline", {}),
        ("system instruction", {"systemInstruction": "Return concise answers."}),
        ("JSON mode", {"responseMimeType": "application/json"}),
        ("JSON schema", {"responseSchema": {"type": "OBJECT", "properties": {"answer": {"type": "STRING"}}, "required": ["answer"]}}),
        ("thinking config", {"thinkingConfig": types.ThinkingConfig(thinkingBudget=0)}),
        ("temperature", {"temperature": 0.2}),
        ("max tokens", {"maxOutputTokens": 32}),
    ]
    config: dict = {}
    try:
        for label, addition in steps:
            config.update(addition)
            try:
                response = client.models.generate_content(model=model, contents="Reply with OK.", config=types.GenerateContentConfig(**config))
                print(f"PASS: {label} (response received: {bool(getattr(response, 'text', ''))})")
            except Exception as exc:
                message = str(exc).replace(key, "[REDACTED]")
                print(f"FAIL: {label}: {type(exc).__name__}: {message[:300]}")
                print("First failing parameter:", label)
                return 1
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
