from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any


def sentences(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"(?<=[။!?…])\s*", text) if part.strip()]


def words(text: str) -> list[str]:
    return [part for part in re.split(r"\s+", text.strip()) if part]


def style_stats(text: str, duration_minutes: float | None = None) -> dict[str, Any]:
    lines = [line.strip() for line in text.splitlines()]
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    sent = sentences(text)
    lengths = [len(item) for item in sent]
    beats = [len(item) for item in paragraphs]
    first_two = sent[:2]
    endings = {}
    for item in sent:
        ending = item[-1] if item else ""
        endings[ending] = endings.get(ending, 0) + 1
    result: dict[str, Any] = {
        "sentence_count": len(sent),
        "sentence_characters": {"average": round(sum(lengths) / len(lengths), 2) if lengths else 0, "min": min(lengths, default=0), "max": max(lengths, default=0), "distribution": lengths},
        "paragraph_count": len(paragraphs),
        "paragraph_characters": {"average": round(sum(beats) / len(beats), 2) if beats else 0, "distribution": beats},
        "question_share": round(sum("?" in item or "？" in item for item in sent) / len(sent), 3) if sent else 0,
        "ellipsis_share": round(sum("…" in item or "..." in item for item in sent) / len(sent), 3) if sent else 0,
        "short_one_line_paragraph_share": round(sum(len(p) <= 70 for p in paragraphs) / len(paragraphs), 3) if paragraphs else 0,
        "opening_hook_characters": len(" ".join(first_two)),
        "ending_shapes": endings,
        "characters": len(text),
        "words": len(words(text)),
    }
    if duration_minutes and duration_minutes > 0:
        result["estimated_words_per_minute"] = round(len(words(text)) / duration_minutes, 2)
    return result


def load_style(root: Path) -> tuple[dict[str, Any], str, str]:
    style_dir = root / "style"
    stats = json.loads((style_dir / "style_stats.json").read_text(encoding="utf-8")) if (style_dir / "style_stats.json").exists() else {}
    guide = (style_dir / "style_guide.md").read_text(encoding="utf-8") if (style_dir / "style_guide.md").exists() else ""
    refs = (style_dir / "rhythm_refs.md").read_text(encoding="utf-8") if (style_dir / "rhythm_refs.md").exists() else ""
    return stats, guide, refs


def overlap_runs(script: str, samples: list[str], minimum: int = 8) -> list[str]:
    target = words(script)
    found: set[str] = set()
    for sample in samples:
        source = words(sample)
        source_ngrams = {" ".join(source[i:i + minimum]) for i in range(len(source) - minimum + 1)}
        for i in range(len(target) - minimum + 1):
            phrase = " ".join(target[i:i + minimum])
            if phrase in source_ngrams:
                found.add(phrase)
    return sorted(found)


def compare_stats(actual: dict[str, Any], target: dict[str, Any], tolerance: float = 0.35) -> list[str]:
    issues = []
    pairs = [("sentence_characters.average", actual.get("sentence_characters", {}).get("average", 0), target.get("sentence_characters", {}).get("average", 0)),
             ("paragraph_characters.average", actual.get("paragraph_characters", {}).get("average", 0), target.get("paragraph_characters", {}).get("average", 0)),
             ("question_share", actual.get("question_share", 0), target.get("question_share", 0)),
             ("ellipsis_share", actual.get("ellipsis_share", 0), target.get("ellipsis_share", 0))]
    for name, value, expected in pairs:
        if expected and abs(value - expected) / abs(expected) > tolerance:
            issues.append(f"{name}: {value} vs target {expected}")
    return issues


def self_check(script: str, samples: list[str], target: dict[str, Any], tolerance: float = 0.35) -> dict[str, Any]:
    actual = style_stats(script)
    overlap = overlap_runs(script, samples)
    stats_issues = compare_stats(actual, target, tolerance)
    return {"ok": not overlap and not stats_issues, "stats": actual, "stats_issues": stats_issues, "overlap_runs": overlap}


def style_prompt(style_stats_data: dict[str, Any], guide: str, refs: str, topic: str, source_context: str, target_words: int) -> str:
    return f"""Write an ORIGINAL Burmese narration for this topic: {topic}
Sources/context: {source_context}
Target about {target_words} words. Natural spoken Burmese (ပြောစကား), not literary style. Hook in the first two sentences, concrete details, rising tension, an unresolved or surprising ending, no moral lecture or life lesson. Use punctuation that helps text-to-speech pacing.
Learn only voice, rhythm, and structure from the style material below. Never reuse sentences, plots, names, catchphrases, or distinctive wording from samples. Do not quote samples.
STYLE GUIDE:
{guide[:12000]}
STYLE STATS:
{json.dumps(style_stats_data, ensure_ascii=False)}
RHYTHM REFERENCES:
{refs[:6000]}
Return narration only."""
