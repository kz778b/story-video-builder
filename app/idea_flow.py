"""Idea flow: mood (or auto) -> Your Idea from resource bank -> script.

The owner writes whatever mood they have (history, body, anything) or
presses Auto. Gemini reads the resource bank titles, picks the best
matching transcripts, reads those in full, and builds 1-2 original
ideas. The script writer then reads the selected transcripts in full
and writes an original Burmese documentary script — never a translation
of one video.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .jobs import JobStore
from .llm import LLM, sanitize_error
from .settings import settings
from .voice_examples import BOOKISH_BAN_LIST, VOICE_EXAMPLES
from .voice_rules import VOICE_RULES

ROOT = Path(__file__).resolve().parent
BANK_DIR = ROOT / "resource-bank"
INDEX_PATH = BANK_DIR / "index.json"
TRANSCRIPTS_DIR = BANK_DIR / "transcripts"
USED_TOPICS_PATH = ROOT.parent / "jobs" / "used_topics.json"

QUALITY_BAR = """Quality bar (every idea must pass all):
1. Starts from the viewer's own feeling or question, not one person's case or a foreign news event.
2. Science/history root cause — the viewer thinks "so THAT is why" — with a concrete takeaway.
3. Changes how the viewer sees their own body, mind, or life. If knowing changes nothing, it fails.
4. Fun to retell to a friend. Worthy-but-heavy fails.
5. At most 3 new technical terms and 2-3 easy foreign names in the whole script.
6. A single interesting fact is one layer, not an idea. The subject must sustain several layers, each with one genuine surprise.
7. No comforting, validation, or lecturing angle. No predictable self-help.
8. Never copy a source video's structure. Sources supply facts only; build an original story and angle.
9. Topics already done by Myanmar channels (dying, North Korea, Prohibition, language, beauty bias) are not untouched — avoid them."""


class IdeaFlowError(RuntimeError):
    pass


def _load_index() -> dict[str, Any]:
    if not INDEX_PATH.exists():
        raise IdeaFlowError("Resource bank index မတွေ့ပါ။ app\\resource-bank\\index.json ရှိမရှိ စစ်ပါ။")
    try:
        data = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        raise IdeaFlowError(f"Resource bank index ဖတ်မရပါ။ ({sanitize_error(str(exc))[:120]})") from exc
    videos = data.get("videos") if isinstance(data, dict) else None
    if not isinstance(videos, dict) or not videos:
        raise IdeaFlowError("Resource bank ထဲမှာ transcript မရှိပါ။")
    return videos


def _transcript_text(video: dict[str, Any], limit_chars: int = 30000) -> str:
    rel = str(video.get("transcript") or "")
    name = Path(rel).name or f"{video.get('video_id', '')}.txt"
    path = TRANSCRIPTS_DIR / name
    if not path.exists():
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="ignore")[:limit_chars]
    except Exception:
        return ""


def _used_entries() -> list[dict[str, Any]]:
    try:
        data = json.loads(USED_TOPICS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return []
    if isinstance(data, dict):
        entries = data.get("used_topics") or data.get("topics") or []
    elif isinstance(data, list):
        entries = data
    else:
        entries = []
    result = []
    for entry in entries:
        if isinstance(entry, dict) and str(entry.get("title") or "").strip():
            result.append(entry)
    return result


def _save_used_entries(entries: list[dict[str, Any]]) -> None:
    USED_TOPICS_PATH.parent.mkdir(parents=True, exist_ok=True)
    USED_TOPICS_PATH.write_text(
        json.dumps({"used_topics": entries}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def load_used_topics() -> list[dict[str, Any]]:
    return _used_entries()


_ANGLE_STOPWORDS = {
    "conclusion", "script", "source", "sources", "video", "videos", "note", "notes",
    "facebook", "instagram", "youtube", "viber", "notification", "screen", "cache",
    "browser", "memory", "virtual", "conclusion", "the", "and", "that", "this",
    "with", "from", "have", "will", "your", "about", "into", "they", "them",
}


def extract_angle_keywords(title: str, script: str = "", limit: int = 10) -> list[str]:
    """Offline deterministic keywords/angle terms from a title + script."""
    text = f"{title or ''}\n{script or ''}"
    counts: dict[str, int] = {}
    display: dict[str, str] = {}
    for match in re.findall(r"[A-Za-z][A-Za-z0-9\-]+(?:\s+[A-Z][A-Za-z0-9\-]+)*", text):
        term = re.sub(r"\s+", " ", match).strip(" -")
        if len(term) < 4 or term.lower() in _ANGLE_STOPWORDS:
            continue
        key = term.lower()
        counts[key] = counts.get(key, 0) + 1
        display.setdefault(key, term)
    def score(key: str) -> tuple[int, int, int, int]:
        term = display[key]
        return (
            counts[key],
            1 if " " in term else 0,
            1 if term[:1].isupper() else 0,
            len(term),
        )
    ranked = sorted(counts, key=score, reverse=True)
    return [display[key] for key in ranked[:limit]]


def summarize_angle(title: str, script: str = "") -> str:
    clean_title = re.sub(r"\s+", " ", str(title or "")).strip()
    keywords = extract_angle_keywords(clean_title, script)
    if keywords:
        return f"{clean_title} — keywords/angle: {', '.join(keywords)}"
    return clean_title


def record_used_topic(job_id: str, title: str, source_video_ids: list[str] | None = None,
                      script: str = "") -> dict[str, Any]:
    clean_title = re.sub(r"\s+", " ", str(title or "")).strip()
    if not clean_title or not job_id:
        return {}
    source_ids: list[str] = []
    for value in source_video_ids or []:
        text = re.sub(r"\s+", " ", str(value or "")).strip()
        if text and text not in source_ids:
            source_ids.append(text)
    entries = _used_entries()
    existing = next((entry for entry in entries if str(entry.get("job_id") or "") == str(job_id)), {})
    entries = [entry for entry in entries if str(entry.get("job_id") or "") != str(job_id)]
    keywords = extract_angle_keywords(clean_title, script)
    if not keywords and existing.get("angle_keywords"):
        keywords = [str(value) for value in existing.get("angle_keywords") or [] if str(value or "").strip()]
    phenomenon = summarize_angle(clean_title, script)
    if not script and existing.get("phenomenon"):
        phenomenon = str(existing.get("phenomenon"))
    entry = {
        "job_id": str(job_id),
        "title": clean_title,
        "source_video_ids": source_ids or [str(value) for value in existing.get("source_video_ids") or []],
        "angle_keywords": keywords,
        "phenomenon": phenomenon,
        "used_at": datetime.now(timezone.utc).isoformat(),
    }
    entries.append(entry)
    _save_used_entries(entries)
    return entry


def backfill_used_topics(jobs_dir: Path | None = None) -> list[dict[str, Any]]:
    """Offline backfill used_topics keywords/angle from existing job titles+scripts."""
    base = Path(jobs_dir) if jobs_dir is not None else USED_TOPICS_PATH.parent
    entries = _used_entries()
    by_job = {str(entry.get("job_id") or ""): entry for entry in entries if entry.get("job_id")}
    changed = False
    for job_file in sorted(base.glob("*/job.json")):
        try:
            job = json.loads(job_file.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        job_id = job_file.parent.name
        inp = job.get("input") if isinstance(job.get("input"), dict) else {}
        title = re.sub(r"\s+", " ", str(inp.get("topic") or inp.get("title") or "")).strip()
        script = str(inp.get("script") or "")
        if not title:
            continue
        keywords = extract_angle_keywords(title, script)
        phenomenon = summarize_angle(title, script)
        existing = by_job.get(job_id)
        if existing is None:
            entry = {
                "job_id": job_id,
                "title": title,
                "source_video_ids": [],
                "angle_keywords": keywords,
                "phenomenon": phenomenon,
                "used_at": datetime.now(timezone.utc).isoformat(),
            }
            entries.append(entry)
            by_job[job_id] = entry
            changed = True
        else:
            if existing.get("title") != title or existing.get("phenomenon") != phenomenon \
                    or existing.get("angle_keywords") != keywords:
                existing["title"] = existing.get("title") or title
                existing["angle_keywords"] = keywords
                existing["phenomenon"] = phenomenon
                changed = True
    if changed:
        _save_used_entries(entries)
    return entries


def remove_used_topic(job_id: str) -> bool:
    entries = _used_entries()
    kept = [entry for entry in entries if str(entry.get("job_id") or "") != str(job_id)]
    if len(kept) == len(entries):
        return False
    _save_used_entries(kept)
    return True


def _llm() -> LLM:
    return LLM(JobStore(), settings())


def _parse_json(text: str) -> Any:
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except Exception:
        match = re.search(r"\{.*\}", cleaned, re.S)
        if match:
            return json.loads(match.group(0))
        raise


def create_ideas(mood: str, auto: bool, video_ids: list[str] | None = None) -> dict[str, Any]:
    videos = _load_index()
    ticked_ids: list[str] = []
    for value in video_ids or []:
        text = re.sub(r"\s+", " ", str(value or "")).strip()
        if text and text not in ticked_ids:
            ticked_ids.append(text)
    if ticked_ids:
        missing = [vid for vid in ticked_ids if vid not in videos]
        if missing:
            raise IdeaFlowError("ရွေးထားသော resource ကို မတွေ့ပါ။ " + ", ".join(missing[:3]))
    used_entries = load_used_topics()
    used_source_ids: list[str] = []
    for entry in used_entries:
        for value in entry.get("source_video_ids") or []:
            text = str(value or "").strip()
            if text and text not in used_source_ids:
                used_source_ids.append(text)
    used_lines = []
    for entry in used_entries:
        title = str(entry.get("title") or "").strip()
        if not title:
            continue
        ids = [str(value) for value in (entry.get("source_video_ids") or []) if str(value or "").strip()]
        phenomenon = str(entry.get("phenomenon") or "").strip() or summarize_angle(title, "")
        keywords = [str(value) for value in (entry.get("angle_keywords") or []) if str(value or "").strip()]
        if not keywords:
            keywords = extract_angle_keywords(title, "")
        line = f"- phenomenon/angle: {phenomenon}"
        if title not in phenomenon:
            line += f" | used title: {title}"
        if keywords:
            line += f" | keywords: {', '.join(keywords)}"
        line += f" | source video_ids: {', '.join(ids) if ids else 'unknown'}"
        used_lines.append(line)
    used_block = "\n".join(used_lines) if used_lines else "- (none yet)"
    used_sources_text = ", ".join(used_source_ids) if used_source_ids else "(none yet)"
    catalog = []
    for vid, video in videos.items():
        catalog.append({
            "video_id": vid,
            "title": video.get("title", ""),
            "channel": video.get("channel", ""),
            "used_before": vid in used_source_ids,
        })
    llm = _llm()

    if ticked_ids:
        mood_block = (
            "The owner ticked the exact resources below. "
            + (f"Extra mood/notes: \"\"\"{mood.strip()}\"\"\"" if mood.strip() else "No extra mood was given.")
        )
    elif auto or not mood.strip():
        mood_block = (
            "The owner pressed AUTO and gave no mood. Choose freely: find the most "
            "surprising, retellable story hiding across this bank."
        )
    else:
        mood_block = (
            "The owner's mood, in their own words (Burmese, could be about history "
            f"or anything at all):\n\"\"\"{mood.strip()}\"\"\"\n"
            "Analyse what feeling/question is really inside this mood, then find the "
            "story in the bank that fits it best. The fit is about the feeling, not "
            "keyword matching."
        )

    if ticked_ids:
        chosen_ids = list(ticked_ids)
    else:
        pick_prompt = f"""You are the idea judge for a Burmese curiosity documentary channel.

{mood_block}

{QUALITY_BAR}

Already used phenomena / angles — NEVER generate the same topic or angle, and NEVER repeat the same underlying phenomenon or angle even if the title is worded differently:
{used_block}
Source videos already used: {used_sources_text}
Prefer source videos that have not been used before (used_before: false in the catalog). If you must reuse a used source, pair it with an unused source and choose a clearly different topic and angle.

Below is the resource bank catalog (video_id, title, channel, used_before). Pick the 2 best transcripts
whose facts together could build the strongest original idea(s). Prefer combinations
that cross topics — the final script must be an original documentary, not a retelling
of one video.

Return ONLY JSON: {{"video_ids": ["...", "..."], "reason": "one short Burmese sentence"}}

Catalog:
{json.dumps(catalog, ensure_ascii=False)}"""

        try:
            picked = llm.generate("idea-flow", "idea-pick", pick_prompt, json_mode=True, max_output_tokens=2000)
            pick_data = _parse_json(picked.text)
        except IdeaFlowError:
            raise
        except Exception as exc:
            raise IdeaFlowError(f"Idea ရွေးချယ်မှု မအောင်မြင်ပါ။ ({sanitize_error(str(exc))[:160]})") from exc

        chosen_ids = [v for v in pick_data.get("video_ids", []) if v in videos][:2]
        if not chosen_ids:
            raise IdeaFlowError("ကိုက်ညီတဲ့ resource မတွေ့ပါ။ Mood ကို ပြောင်းရေးကြည့်ပါ။")

    sources = []
    missing_sources: list[str] = []
    for vid in chosen_ids:
        video = videos[vid]
        text = _transcript_text(video)
        if text:
            sources.append({
                "video_id": vid,
                "title": video.get("title", ""),
                "channel": video.get("channel", ""),
                "transcript": text,
            })
        elif ticked_ids:
            missing_sources.append(vid)
    if not sources:
        raise IdeaFlowError("Transcript file တွေ မတွေ့ပါ။ zip extract လုပ်ပြီးပြီလား စစ်ပါ။")
    if ticked_ids and missing_sources:
        raise IdeaFlowError(
            "ရွေးထားသော resource transcript မတွေ့ပါ။ " + ", ".join(missing_sources[:5])
        )

    source_block = "\n\n".join(
        f"=== SOURCE {i + 1}: {s['title']} ({s['channel']}) ===\n{s['transcript']}"
        for i, s in enumerate(sources)
    )
    if ticked_ids:
        source_preference = (
            "Even though the ticked sources are fixed, do not reuse an already used phenomenon/angle."
        )
        source_rules = (
            "The owner ticked these exact sources. You MUST use ONLY these transcripts — combine facts from ALL of "
            "them into ONE original story. Do not substitute, drop, or add any other source. Every outline layer's "
            "source fact must come from one of these ticked transcripts, and every layer must cite which ticked "
            "source (title or video_id) it uses.\n\n"
            "Read ALL ticked source transcripts below in full. They are a menu of facts — leave most unused, take "
            "only the best material, and combine across ALL ticked sources where it makes the story stronger and "
            "more original. Never follow one source's structure."
        )
        count_rule = "Build exactly ONE idea (not 2; never pad with a weak second idea)."
        max_ideas = 1
    else:
        source_preference = (
            "Prefer source videos that have not been used before; if a used source appears below, combine it with "
            "an unused source and pick a clearly different topic and angle."
        )
        source_rules = (
            "Read ALL the source transcripts below in full. They are a menu of facts — leave most unused, take only "
            "the best material, and combine across sources where it makes the story stronger and more original. "
            "Never follow one source's structure."
        )
        count_rule = "Build 1 or 2 ideas (2 only if both are genuinely strong; never pad with a weak one)."
        max_ideas = 2

    idea_prompt = f"""You are the idea judge for a Burmese curiosity documentary channel.

{mood_block}

{QUALITY_BAR}

Already used phenomena / angles — NEVER generate the same topic or angle, and NEVER repeat the same underlying phenomenon or angle even if the title is worded differently:
{used_block}
Source videos already used: {used_sources_text}
{source_preference}

{source_rules}

{count_rule}
Each idea needs: a Burmese title, and an outline in Burmese that lists 4-5 layers in order.
Every layer must state:
1. exactly ONE genuine surprise the viewer did not expect, and
2. which source fact (from the transcripts below) that layer uses.
Format the outline with clear layer labels, for example:
အလွှာ 1 — အံ့အားသင့်ဖွယ်: ... | သုံးတဲ့ source fact: ...
အလွှာ 2 — အံ့အားသင့်ဖွယ်: ... | သုံးတဲ့ source fact: ...
... (4-5 layers total; opening paradox, escalating cause-effect layers, root cause, changed view at the end)
Do not add filler layers or repeat the same surprise.

Return ONLY JSON:
{{"ideas": [{{"title": "...", "outline": "...", "feeling": "...", "mechanism": "...", "changed_view": "..."}}]}}

Sources:
{source_block}"""

    try:
        result = llm.generate("idea-flow", "idea-create", idea_prompt, json_mode=True, max_output_tokens=8000)
        data = _parse_json(result.text)
    except Exception as exc:
        raise IdeaFlowError(f"Your Idea ထုတ်မှု မအောင်မြင်ပါ။ ({sanitize_error(str(exc))[:160]})") from exc

    ideas = data.get("ideas") if isinstance(data, dict) else None
    if not isinstance(ideas, list) or not ideas:
        raise IdeaFlowError("Your Idea မထွက်ပါ။ ထပ်ကြိုးစားကြည့်ပါ။")

    source_refs = [{"video_id": s["video_id"], "title": s["title"], "channel": s["channel"]} for s in sources]
    for idea in ideas:
        if isinstance(idea, dict):
            idea["sources"] = source_refs
            idea["mood"] = "" if auto else mood.strip()
    return {"ideas": ideas[:max_ideas], "sources_used": source_refs}


def write_script(idea: dict[str, Any]) -> dict[str, Any]:
    """Write the Burmese script from the chosen idea + full transcripts.

    Reuses the existing VOICE_RULES from voice_rules — the owner's
    internal writing rules do not change.
    """
    videos = _load_index()
    sources = []
    for ref in idea.get("sources", []):
        vid = ref.get("video_id") if isinstance(ref, dict) else None
        if vid and vid in videos:
            text = _transcript_text(videos[vid])
            if text:
                sources.append((videos[vid].get("title", ""), text))
    if not sources:
        raise IdeaFlowError("Script အတွက် transcript မတွေ့ပါ။")

    source_block = "\n\n".join(
        f"=== SOURCE {i + 1}: {title} ===\n{text}" for i, (title, text) in enumerate(sources)
    )
    voice_examples_block = "\n\n".join(
        f"--- {example['label']} ---\n{example['text']}" for example in VOICE_EXAMPLES
    )
    bookish_ban_block = "\n".join(
        f"- {word} → {replacement}" for word, replacement in BOOKISH_BAN_LIST
    )

    prompt = f"""Write a Burmese (Myanmar Unicode) narrated documentary script.

Idea title: {idea.get('title', '')}
Outline: {idea.get('outline', '')}
Viewer feeling: {idea.get('feeling', '')}
Mechanism / root cause: {idea.get('mechanism', '')}
Changed view at the end: {idea.get('changed_view', '')}

Read ALL source transcripts below in full before writing. They are a menu of facts:
take only the best material, combine across sources, leave most unused. The script
must be an original documentary that feels natural and believable — never a
translation or retelling of any single source, never following a source's structure.

Rules:
- Target about 11,000 Burmese characters (band 9,500-12,500).
- Follow the outline's 4-5 layers in exact order. Each layer must deliver exactly one
  genuine surprise and use the source fact named for that layer. Do not skip, merge, reorder, or repeat layers.
- Opening: paradox and promise within the first 3 sentences, playful. A familiar
  opening scene only if it is the same object/feeling as the story.
- Every layer carries one genuine surprise the viewer did not expect.
- At most 3 new technical terms and 2-3 easy foreign names in the whole script.
- Ending: lively, short punchy sentences, energy lift, direct viewer question last.
  Honest limits before the final lift, never as the last word.
- Metaphors must map onto how the thing physically works. No invented framing systems.
- Do not force humour; the owner adds their own edits.
- Short and tight is fine if it hits the point: do NOT pad or expand just to reach a target length.

{VOICE_RULES}

Bookish / AI words BANNED in this script — never output these phrases; replace them with the spoken everyday words beside them:
{bookish_ban_block}
Also avoid formal essay wording and nominalizations (e.g. ဤ, ထိုအခါ, ဤသို့, သို့သော်လည်း, လုပ်ဆောင်ခြင်း, ဖြစ်ပေါ်လာခြင်း). If a word sounds like a report or AI explanation instead of a friend talking, say it in ordinary spoken Burmese.

Voice examples from the owner's liked scripts — imitate the speaking voice, rhythm and naturalness ONLY; never copy their topics, facts, names or sentences. Your script must use only the current idea and current source transcripts:
{voice_examples_block}

Return ONLY the script text, no JSON, no headings, no notes.

Sources:
{source_block}"""

    llm = _llm()
    try:
        result = llm.generate(
            "idea-flow", "idea-script", prompt,
            max_output_tokens=24000,
            timeout_seconds=300,
            thinking_budget=int(settings().get("script_thinking_budget", 512)),
            max_attempts=1,
            allow_fallback=False,
        )
    except Exception as exc:
        raise IdeaFlowError(f"Script ရေးမှု မအောင်မြင်ပါ။ ({sanitize_error(str(exc))[:240]})") from exc
    text = (result.text or "").strip()
    if len(text) < 2000:
        raise IdeaFlowError("Script တိုလွန်းနေသည်။ ထပ်ကြိုးစားကြည့်ပါ။")
    return {"script": text, "char_count": len(text), "title": idea.get("title", "")}
