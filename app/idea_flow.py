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


def create_ideas(mood: str, auto: bool) -> dict[str, Any]:
    videos = _load_index()
    catalog = []
    for vid, video in videos.items():
        catalog.append({
            "video_id": vid,
            "title": video.get("title", ""),
            "channel": video.get("channel", ""),
        })
    llm = _llm()

    if auto or not mood.strip():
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

    pick_prompt = f"""You are the idea judge for a Burmese curiosity documentary channel.

{mood_block}

{QUALITY_BAR}

Below is the resource bank catalog (video_id, title, channel). Pick the 2 best transcripts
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
    if not sources:
        raise IdeaFlowError("Transcript file တွေ မတွေ့ပါ။ zip extract လုပ်ပြီးပြီလား စစ်ပါ။")

    source_block = "\n\n".join(
        f"=== SOURCE {i + 1}: {s['title']} ({s['channel']}) ===\n{s['transcript']}"
        for i, s in enumerate(sources)
    )

    idea_prompt = f"""You are the idea judge for a Burmese curiosity documentary channel.

{mood_block}

{QUALITY_BAR}

Read ALL the source transcripts below in full. They are a menu of facts — leave most
unused, take only the best material, and combine across sources where it makes the
story stronger and more original. Never follow one source's structure.

Build 1 or 2 ideas (2 only if both are genuinely strong; never pad with a weak one).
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
    return {"ideas": ideas[:2], "sources_used": source_refs}


def write_script(idea: dict[str, Any]) -> dict[str, Any]:
    """Write the Burmese script from the chosen idea + full transcripts.

    Reuses the existing VOICE_RULES from voice_rules — the owner's
    internal writing rules do not change.
    """
    videos = _load_index()
    sources = []
    for ref in idea.get("sources", [])[:2]:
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
