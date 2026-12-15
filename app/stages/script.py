import json
import re
from pathlib import Path
from typing import Any

from ..jobs import JobStore
from ..llm import LLM, sanitize_error
from ..settings import settings
from style_tools import load_style, style_prompt, self_check


def _stub_voice_direction(cfg: dict[str, Any], status: str = "stub", error: str | None = None) -> dict[str, Any]:
    return {
        "status": status,
        "overall_mood": "neutral storytelling",
        "voice_tone": "calm, warm Burmese storyteller",
        "pacing": {
            "overall": "medium",
            "words_per_minute": int(cfg.get("words_per_minute", 145)),
            "pause_notes": "Pause briefly at each ။",
        },
        "emphasis": [],
        "error": error,
    }


def _voice_direction(job: dict[str, Any], script_text: str, cfg: dict[str, Any]) -> dict[str, Any]:
    if cfg.get("stub_mode", True):
        return _stub_voice_direction(cfg)

    genres = ", ".join(str(genre) for genre in job["input"].get("genres", []))
    topic = job["input"].get("topic") or ""
    prompt = (
        'You are a narration director for a Burmese audio story. Read the story below. '
        'Do NOT rewrite, correct, summarize, translate, shorten, extend or continue it. '
        'Do not quote more than 12 words from it. Your only job is to describe how it '
        'should be read aloud as a whole. Return JSON only with this schema: '
        '{"overall_mood": "", "voice_tone": "", "pacing": '
        '{"overall": "slow|medium|fast", "words_per_minute": 0, "pause_notes": ""}, '
        '"emphasis": ["short notes on what to stress"]}. words_per_minute must be '
        'between 90 and 180. Write in English, Burmese terms allowed. '
        f"GENRES: {genres}. TOPIC: {topic}. STORY:\n{script_text[:30000]}"
    )
    try:
        llm = LLM(JobStore(), config=cfg)
        result = llm.generate(
            job["id"],
            "script_voice_direction",
            prompt,
            grounded=False,
            json_mode=True,
            max_output_tokens=int(cfg.get("script", {}).get("voice_direction_max_output_tokens", 2048)),
            thinking_budget=0,
            timeout_seconds=float(cfg.get("script", {}).get("voice_direction_timeout_seconds", 120)),
            retry_empty=True,
        )
        cleaned = result.text.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.split("\n", 1)[1].rsplit("```", 1)[0]
        payload = json.loads(cleaned)
        if not isinstance(payload, dict):
            raise ValueError("voice direction JSON must be an object")
        defaults = _stub_voice_direction(cfg)
        pacing = payload.get("pacing") if isinstance(payload.get("pacing"), dict) else {}
        overall = pacing.get("overall") if pacing.get("overall") in {"slow", "medium", "fast"} else "medium"
        try:
            words_per_minute = max(90, min(180, int(pacing.get("words_per_minute", 145))))
        except (TypeError, ValueError):
            words_per_minute = 145
        emphasis = payload.get("emphasis", [])
        if not isinstance(emphasis, list):
            emphasis = []
        return {
            "status": "ok",
            "overall_mood": str(payload.get("overall_mood") or defaults["overall_mood"]),
            "voice_tone": str(payload.get("voice_tone") or defaults["voice_tone"]),
            "pacing": {
                "overall": overall,
                "words_per_minute": words_per_minute,
                "pause_notes": str(pacing.get("pause_notes") or defaults["pacing"]["pause_notes"]),
            },
            "emphasis": [str(item) for item in emphasis[:8]],
            "error": None,
        }
    except Exception as exc:
        safe_error = sanitize_error(str(exc))
        safe_error = re.sub(r"(?i)api[_ -]?key", "[REDACTED]", safe_error)
        return _stub_voice_direction(cfg, status="unavailable", error=safe_error)


def run(job: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    cfg = settings()
    user_script = job["input"].get("script")
    if not isinstance(user_script, str) or not user_script.strip():
        raise ValueError("No submitted script found for this job. Create a new job and paste your script.")

    narration = user_script
    title = job["input"].get("topic") or "ကိုယ်ပိုင်ဇာတ်လမ်း"
    voice_direction = _voice_direction(job, narration, cfg)
    result = {
        "stage": "script",
        "status": "completed",
        "stub": bool(cfg.get("stub_mode", True)),
        "summary": "ကိုယ်တိုင်ရေးထားသော ဇာတ်လမ်းကို အသုံးပြုထားပြီး အသံ၊ ခံစားချက်၊ အမြန်နှုန်း လမ်းညွှန်ချက်များ ထည့်ထားပါသည်။",
        "data": {
            "title": title,
            "narration": narration,
            "source": "user_script",
            "char_count": len(narration),
            "voice_direction": voice_direction,
            "style_check": {"ok": True, "skipped": "user_script", "stats": {}, "stats_issues": [], "overlap_runs": []},
            "rewrites": 0,
        },
    }
    if result["data"]["narration"] != job["input"]["script"]:
        raise RuntimeError("Submitted script changed unexpectedly before saving.")
    return result


# Legacy: no longer called by run(); user supplies the script.
def _legacy_generated_script(job: dict[str, Any], previous: dict[str, Any], cfg: dict[str, Any], root: Path) -> dict[str, Any]:
    style_stats_data, guide, refs = load_style(root)
    target_words = round(float(job["input"].get("duration_minutes") or 1) * float(cfg.get("words_per_minute", 145)))
    topic = job["input"].get("topic") or "မြန်မာ့လျှို့ဝှက်ဇာတ်လမ်းတစ်ပုဒ်"
    context = json.dumps(previous.get("research", {}), ensure_ascii=False)[:12000]
    prompt = style_prompt(style_stats_data.get("stats", style_stats_data), guide, refs, topic, context, target_words)
    llm = LLM(JobStore(), config=cfg)
    script = llm.generate(job["id"], "script", prompt).text
    sample_dir = root / "style" / "samples"
    samples = [path.read_text(encoding="utf-8") for path in sample_dir.glob("*.txt")] if sample_dir.exists() else []
    check = self_check(script, samples, style_stats_data.get("stats", style_stats_data), float(cfg.get("style", {}).get("stats_tolerance", 0.35)))
    rewrites = 0
    while not check["ok"] and rewrites < 2:
        rewrites += 1
        fix = "Fix exactly these issues without borrowing sample wording: " + json.dumps(check, ensure_ascii=False)
        script = llm.generate(job["id"], f"script_rewrite_{rewrites}", prompt + "\n" + fix).text
        check = self_check(script, samples, style_stats_data.get("stats", style_stats_data), float(cfg.get("style", {}).get("stats_tolerance", 0.35)))
    return {"stage": "script", "status": "completed", "stub": cfg.get("stub_mode", True), "summary": "Original Burmese script generated with optional learned style guidance.", "data": {"title": topic, "narration": script, "style_check": check, "rewrites": rewrites}}
