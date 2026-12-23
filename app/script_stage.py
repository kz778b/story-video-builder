from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any

from .costs import CostLedger
from .idea_engine.script_writer import SCRIPT_PROMPT, ScriptWriterError, validate_script
from .jobs import atomic_write
from .llm import LLM, sanitize_error
from .research_pack import NOT_IN_SOURCE, ResearchPackStore, describe_error, failure_record
from .settings import cost_usage_path

STEPS = ("draft", "judge", "revision")
STEP_LABELS_MY = {
    "draft": "မူကြမ်း ရေး",
    "judge": "Taste judge စစ်ဆေး",
    "revision": "ပြင်ဆင်",
    "done": "ပြီးပါပြီ",
}
STEP_MESSAGES_MY = {
    "draft": "မူကြမ်း ရေးနေသည်…",
    "judge": "Taste judge စစ်ဆေးနေသည်…",
    "revision": "ပြင်ဆင်နေသည်…",
}
IDLE_MESSAGE_MY = "အဆင်သင့်ပါ။"
NO_CHAMPION_MY = "Champion မရွေးရသေးပါ။ Champion တစ်ခု အရင်ရွေးပါ။"
MISSING_RESEARCH_MY = (
    "ဒီ idea အတွက် ပြီးမြောက်သော research pack နှင့် outline မရှိသေးပါ။ "
    "Research ကို အရင်လုပ်ပါ။"
)
TARGET_SCORE = 7.0
MAX_REVISIONS = 2
MAX_ROUNDS = MAX_REVISIONS
MAX_JUDGE_CALLS = 3
TARGET_CHARS = 11000
BAND_MIN = 9500
BAND_MAX = 12500
SCRIPT_MAX_OUTPUT_TOKENS = 24000
CRITIQUE_MAX_OUTPUT_TOKENS = 24000
STRUCTURED_REASONING_MAX_TOKENS = 8000
DEFAULT_THINKING_BUDGET = 512
SCRIPT_STALE_SECONDS = 10 * 60
ESTIMATE_FALLBACK_USD = 0.15

# Speaking-voice rules extracted from the owner's reference scripts.
# Prompts carry these rules, never a channel name: the model cannot know
# the channel, it can only follow concrete rules.
VOICE_RULES = (
    "- Talk like a friend thinking aloud in a tea shop, never a lecturer\n"
    "  or essay. Narrator says ကျွန်တော် occasionally; address the viewer\n"
    "  as ခင်ဗျား / ခင်ဗျားတို့ only a few times in the whole script.\n"
    "- Hook first, scene second: within the first 3 sentences the viewer\n"
    "  must already know the paradox and the promise — the strange thing\n"
    "  this video will explain. A familiar moment may open only if it is\n"
    "  the same object/feeling the story is about, and it must connect\n"
    "  to the paradox immediately; never spend the opening on a slow\n"
    "  scene whose point the viewer cannot see yet. The hook should\n"
    "  feel playful and fun to hear, not heavy or confusing. Then the\n"
    "  big question. Inner thoughts are first-person, as the viewer\n"
    "  would think them (ငါ ... မလဲ).\n"
    "- Thinking-aloud connectors: ဆိုတော့, ဒါပေမဲ့, အဲ့ဒါ ဘာလဲဆိုတော့,\n"
    "  ပြဿနာက ဘာလဲဆိုတော့, ဆိုလို့ရှိရင်, ကျတော့, ထားပါတော့. Pivot\n"
    "  with ဒါပေမဲ့ when the obvious explanation turns out incomplete.\n"
    "  ဆိုတော့ starts a sentence (short for ဒါဆိုရင်တော့), moving to the\n"
    "  next step: ဆိုတော့ ဒီနေ့ ကျွန်တော်တို့ ပြောမှာက ...\n"
    "- Spoken sentence endings: mostly တယ်; ပေါ့ often. နော် stands\n"
    "  alone at the very end of a sentence as its own checking\n"
    "  question, voice rising, asking the viewer back — written as a\n"
    "  separate beat after the clause, never glued to ပေါ့ or inside a\n"
    "  flowing sentence. About 13-27 times in a full script; လေ at\n"
    "  most about 20-30 times, never in nearly every sentence\n"
    "  (without them the voice sounds like a report being read aloud);\n"
    "  ဗျ rarely (at most about 12 times); almost never formal\n"
    "  ပါတယ် / ပါသည်; avoid မဟုတ်လား.\n"
    "- Thinking-aloud connectors carry the pacing: ဆိုတော့ about\n"
    "  10 times in a full script, ဒါပေမဲ့ at every turn where the\n"
    "  obvious answer fails. A script with almost no connectors\n"
    "  reads flat even if every sentence is short.\n"
    "- Sentences are long and flowing, the way a person actually talks:\n"
    "  most sentences run 60-90 Burmese characters, chaining clauses\n"
    "  but never so long the listener runs out of breath,\n"
    "  with commas and connectors, thinking aloud as they go. Short\n"
    "  punch sentences are rare seasoning (a question, a denial, a\n"
    "  reveal), never the default. Uniform short declaratives sound\n"
    "  like a news report, not a friend talking. Avoid report verbs (ဖြစ်ပေါ်လာခဲ့တယ်, တွေ့ရှိရတယ်,\n"
    "  ဖြစ်နေတာပေါ့ repeated) — say it the way a person says it.\n"
    "- Spread 9-17 rhetorical questions through the script, pulling the\n"
    "  viewer along. Short fragments and punch sentences are welcome;\n"
    "  repeating a phrase for spoken emphasis is natural.\n"
    "- English loanwords where Burmese speakers actually use them\n"
    "  (experience, accident, signal, bias, phone, Facebook): do not\n"
    "  translate them stiffly, do not show off with them either.\n"
    "- Light self-aware humour or a small aside now and then, then\n"
    "  straight back to the topic. Slang sparse, never a forced joke\n"
    "  in every paragraph.\n"
    "- Everyday Myanmar texture where natural: phone at midnight,\n"
    "  contact list, tea shop, family, bus.\n"
    "- Ending lifts, never fades: honest limits come BEFORE the final\n"
    "  lift, never as the last word. Close with a conclusion marker\n"
    "  (ဆိုတော့ conclusion ပြောရရင်), then 4-6 short lively sentences,\n"
    "  return to the opening scene with energy, and end on a direct\n"
    "  question to the viewer. No trailing summary, no moral, no\n"
    "  lecture, no call to action.\n"
    "- If a sentence would not be said aloud to a friend, rewrite it\n"
    "  the way a friend would say it."
)

TASTE_PROFILE = (
    "1. Concrete anchors everywhere: named person, year, place, number.\n"
    "   Vague \"scientists found\" is a defect.\n"
    "2. Abstract ideas shown as concrete object/scene; technical term\n"
    "   kept, immediately followed by plain image/example. The image\n"
    "   must map onto how the thing physically works — no invented\n"
    "   framing systems or decorative metaphors that reality does not\n"
    "   match.\n"
    "3. Cause-effect chain, escalating layers; each section answers the\n"
    "   previous question and raises a deeper one. No repetition/filler.\n"
    "4. Speaking voice — follow these rules exactly; they are the whole\n"
    "   voice, nothing else may colour register, humour, or particles:\n"
    + VOICE_RULES + "\n"
    "5. Viewer inside it: second-person scenes, direct address,\n"
    "   Myanmar-life texture where natural.\n"
    "6. Root-cause reveal + reframe ending; viewer sees topic/life\n"
    "   differently.\n"
    "7. Honest limits; uncertainty plain, energy kept."
)

SCORING_GUIDE = (
    "9-10: anchors dense, strong escalating chain, light spoken voice per rule 4, clear reframe.\n"
    "7-8: publishable with minor patches.\n"
    "5-6: correct but bookish or vague.\n"
    "3-4: drags, repeats, or lectures.\n"
    "0-2: wrong angle or invented facts."
)

_JUDGE_ASSUMPTION = ("judge", 16000, 4000)
_REVISION_ASSUMPTION = ("revision", 20000, 12000)
_DRAFT_ASSUMPTION = ("draft", 8000, 12000)

_PLAN_ASSUMPTIONS: dict[str, tuple[tuple[str, int, int], ...]] = {
    # Worst case: draft + up to 3 judge + 2 targeted revisions.
    "full": (_DRAFT_ASSUMPTION,),
    "draft": (_DRAFT_ASSUMPTION,),
    "judge": (
        _JUDGE_ASSUMPTION,
        _REVISION_ASSUMPTION,
        _JUDGE_ASSUMPTION,
        _REVISION_ASSUMPTION,
        _JUDGE_ASSUMPTION,
    ),
    "revision": (
        _REVISION_ASSUMPTION,
        _JUDGE_ASSUMPTION,
        _REVISION_ASSUMPTION,
        _JUDGE_ASSUMPTION,
    ),
}

_LEGACY_CATEGORY_KEYS = (
    "weak_hook",
    "repetition_drag",
    "unsupported_facts",
    "uncertainty_as_fact",
    "forbidden_copied",
    "length_problems",
    "bookish_phrasing",
    "unexplained_terms",
    "lack_of_lightness",
    "missing_named_reference",
)
_LEGACY_CATEGORY_ALIASES = {
    *_LEGACY_CATEGORY_KEYS,
    "hook", "weak_hooks", "weak_opening", "slow_opening", "hook_issues", "weak_hook_issues",
    "hook_issues", "slow_openings",
    "repetition", "drag", "pacing", "repeat", "repetition_issues", "escalation",
    "non_escalation", "sections_that_repeat", "repetition_or_drag", "repeat_drag",
    "unsupported_claims", "facts_not_supported", "unsupported", "evidence_issues",
    "fact_issues", "unsupported_fact_issues", "facts_not_in_pack", "not_supported_by_pack",
    "claims_not_supported",
    "uncertainties_as_fact", "uncertainty_claims", "uncertainty_issues", "uncertainty",
    "uncertainty_stated_as_fact", "uncertainties_stated_as_fact",
    "forbidden", "forbidden_structure", "copied_structure", "source_copy", "forbidden_issues",
    "forbidden_copy", "forbidden_structure_copied", "copied_forbidden",
    "length", "section_lengths", "length_issues", "lengths", "section_length_problems",
    "length_problems_per_section",
    "bookish", "bookish_sentences", "bookish_language", "formal_phrasing", "formal_sentences",
    "essay_like_phrasing", "bookish_or_formal_phrasing", "stiff_phrasing",
    "unexplained_technical_terms", "technical_terms", "technical_jargon", "jargon",
    "unexplained_jargon", "term_explanations", "missing_term_explanations",
    "unexplained_concepts",
    "lightness", "too_heavy", "heavy_tone", "lack_of_humour", "lack_of_humor",
    "missing_lightness", "no_humour", "no_humor", "humour_and_slang", "humor_and_slang",
    "missing_named_references", "missing_reference", "missing_references", "missing_citation",
    "missing_citations", "unnamed_research", "missing_researcher", "named_references",
    "missing_source_reference",
}


class ScriptStageError(RuntimeError):
    pass


class StepError(ScriptStageError):
    def __init__(self, step: str, message_my: str, detail: str = "", reason_my: str = "",
                 call: dict[str, Any] | None = None):
        super().__init__(message_my)
        self.step = step
        self.message_my = message_my
        self.detail = detail
        self.reason_my = reason_my or describe_error(detail)
        self.call = call or {}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _extract_json(text: Any) -> Any:
    raw = str(text or "").strip()
    candidates: list[str] = []
    fenced = re.search(r"```(?:json|JSON)?\s*(.*?)\s*```", raw, re.S)
    if fenced:
        candidates.append(fenced.group(1).strip())
    stripped = re.sub(r"^\s*```(?:json|JSON)?\s*", "", raw)
    stripped = re.sub(r"\s*```\s*$", "", stripped)
    candidates.append(stripped)
    for opening, closing in (("{", "}"), ("[", "]")):
        start, end = stripped.find(opening), stripped.rfind(closing)
        if start != -1 and end > start:
            candidates.append(stripped[start:end + 1])
    for candidate in candidates:
        for attempt in (candidate, re.sub(r",\s*([}\]])", r"\1", candidate)):
            try:
                return json.loads(attempt)
            except (TypeError, ValueError):
                continue
    raise ValueError("JSON ဖတ်၍ မရပါ")


def _pick(mapping: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value not in (None, "", [], {}):
            return value
    return default


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return _clean(value)
    if isinstance(value, list):
        return " · ".join(part for part in (_as_text(item) for item in value) if part)
    if isinstance(value, dict):
        return _clean(_pick(value, "text", "problem", "issue", "summary", "message", "fix",
                            "rule", "quote", default=""))
    return _clean(value)


def _text_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = _clean(value)
        return [text] if text else []
    if isinstance(value, list):
        result: list[str] = []
        for item in value:
            text = _as_text(item)
            if text and text not in result:
                result.append(text)
        return result
    if isinstance(value, dict):
        for key in ("items", "list", "fixes", "strengths", "notes"):
            if isinstance(value.get(key), list):
                return _text_list(value[key])
        text = _as_text(value)
        return [text] if text else []
    return []


def check_length_band(text: Any) -> dict[str, Any]:
    """Check the length band (9,500-12,500 characters around 11,000)."""
    char_count = len(str(text or ""))
    return {
        "target_chars": TARGET_CHARS,
        "min_chars": BAND_MIN,
        "max_chars": BAND_MAX,
        "char_count": char_count,
        "in_band": BAND_MIN <= char_count <= BAND_MAX,
    }


def length_band_warning(check: dict[str, Any]) -> str:
    if check.get("in_band"):
        return ""
    return (
        f"စာလုံးရေ {check.get('char_count', 0):,} သည် သတ်မှတ် band "
        f"({check.get('min_chars', BAND_MIN):,}–{check.get('max_chars', BAND_MAX):,}) ပြင်ပဖြစ်သည်။"
    )


def _normalize_defect(item: Any, default_rule: str = "general") -> list[dict[str, str]]:
    if item is None:
        return []
    if isinstance(item, str):
        text = _clean(item)
        return [{"quote": "", "rule": text or default_rule, "fix": ""}] if text else []
    if isinstance(item, list):
        output: list[dict[str, str]] = []
        for sub in item:
            output.extend(_normalize_defect(sub, default_rule))
        return output
    if not isinstance(item, dict):
        return []
    for key in ("defects", "issues", "problems", "items", "findings", "examples", "details"):
        nested = item.get(key)
        if isinstance(nested, (list, dict)):
            return _normalize_defect(nested, default_rule)
    quote = _pick(item, "quote", "quoted_line", "evidence", "line", "lines", "excerpt",
                  "example", "example_lines", "location", default="")
    explicit_rule = _pick(item, "rule", "rule_broken", "rule_violated", "category", "area",
                          "type", default="")
    problem = _pick(item, "problem", "issue", "description", "finding", "summary", "reason",
                    default="")
    fix = _pick(item, "fix", "instruction", "suggestion", "recommendation", "action", "change",
                "how_to_fix", "concrete_fix", "revision_instruction", default="")
    quote_text = _as_text(quote)
    explicit_rule_text = _as_text(explicit_rule)
    problem_text = _as_text(problem)
    if explicit_rule_text:
        rule_text = explicit_rule_text
    elif default_rule not in ("", "general") and problem_text:
        rule_text = default_rule
    else:
        rule_text = problem_text or default_rule
    fix_text = _as_text(fix)
    if not (quote_text or rule_text or fix_text):
        return []
    if not rule_text:
        rule_text = default_rule
    return [{"quote": quote_text, "rule": rule_text, "fix": fix_text}]


def _parse_score(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        match = re.search(r"-?\d+(?:\.\d+)?", value)
        if not match:
            return None
        number = float(match.group(0))
    else:
        return None
    if number != number or number < 0:
        return None
    return min(10.0, round(number, 2))


def parse_judgement(text: Any) -> dict[str, Any]:
    """Parse taste judge JSON tolerantly: score 0-10, defects, strengths."""
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("Taste judge အဖြေ ဗလာဖြစ်နေပါသည်။")
    data = _extract_json(raw)
    if isinstance(data, list):
        data = {"defects": data}
    if isinstance(data, dict):
        for wrapper in ("judgement", "judgment", "result", "data", "review", "feedback", "evaluation"):
            value = data.get(wrapper)
            if isinstance(value, (dict, list)):
                data = value
                break
        if isinstance(data, list):
            data = {"defects": data}
    if not isinstance(data, dict):
        raise ValueError("Taste judge ပုံစံ မမှန်ပါ")

    score = _parse_score(_pick(data, "score", "rating", "grade", "overall_score",
                               "taste_score", "points", default=None))
    defects: list[dict[str, str]] = []
    for key in ("defects", "issues", "problems", "findings", "rule_breaks", "violations",
                "critique_items", "suggestions", "notes", "review_items"):
        if key in data:
            defects.extend(_normalize_defect(data[key], "general"))
    for key, value in data.items():
        lowered = re.sub(r"[\s\-/]+", "_", str(key).strip().lower())
        if lowered in _LEGACY_CATEGORY_ALIASES:
            defects.extend(_normalize_defect(value, lowered))
    deduped: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for defect in defects:
        marker = (defect.get("quote", ""), defect.get("rule", ""), defect.get("fix", ""))
        if marker in seen:
            continue
        seen.add(marker)
        deduped.append(defect)

    strengths: list[str] = []
    for key in ("strengths", "good", "positives", "keep", "works", "fine"):
        if key in data:
            for item in _text_list(data[key]):
                if item not in strengths:
                    strengths.append(item)

    summary = _as_text(_pick(data, "summary_my", "summary", "overall", "overview",
                             "comment", "verdict", "general_comment", default=""))
    if not summary:
        if deduped:
            summary = " · ".join(defect["rule"] for defect in deduped[:3] if defect.get("rule"))
        else:
            summary = "Taste judge စစ်ဆေးချက် ပြီးပါပြီ။"

    return {
        "score": score,
        "defects": deduped,
        "strengths": strengths,
        "summary_my": summary,
        "raw_text": raw,
    }


def fallback_judgement(raw_text: Any, error: Any) -> dict[str, Any]:
    """Keep unparsable judge output so one revision can still proceed."""
    raw = str(raw_text or "")
    return {
        "score": None,
        "defects": [],
        "strengths": [],
        "summary_my": (
            "Taste judge အဖြေကို JSON ပုံစံအဖြစ် ဖတ်၍မရပါ။ မူရင်းစာသားကို သိမ်းထားပြီး "
            "ပြင်ဆင်မှုကို ဆက်လုပ်ပါမည်။"
        ),
        "raw_text": raw,
        "parse_failed": True,
        "parse_error": sanitize_error(str(error)),
    }


def apply_length_judgement(judgement_data: dict[str, Any], draft_text: str) -> dict[str, Any]:
    """Judge must flag total length outside the 9,500-12,500 band."""
    band = check_length_band(draft_text)
    judgement_data["draft_char_count"] = band["char_count"]
    judgement_data["length_in_band"] = band["in_band"]
    if band["in_band"]:
        return judgement_data
    defects = judgement_data.get("defects")
    defects = defects if isinstance(defects, list) else []

    def already_flagged(item: Any) -> bool:
        if not isinstance(item, dict):
            return False
        text = " ".join(str(item.get(key, "")) for key in ("quote", "rule", "fix"))
        lowered = text.lower()
        return (f"{band['char_count']:,}" in text or "9,500" in text or "12,500" in text
                or str(band["char_count"]) in text or "length" in lowered
                or "အရှည်" in text or "စာလုံးအရေအတွက်" in text or "စာလုံးရေ" in text)

    if not any(already_flagged(item) for item in defects):
        defects.append({
            "quote": f"Total length: {band['char_count']:,} characters",
            "rule": (
                f"Length outside the {band['min_chars']:,}-{band['max_chars']:,} character band "
                f"(target about {TARGET_CHARS:,} characters)."
            ),
            "fix": (
                f"Adjust the total length from {band['char_count']:,} to about {TARGET_CHARS:,} "
                f"characters ({band['min_chars']:,}-{band['max_chars']:,})."
            ),
        })
        judgement_data["defects"] = defects
    return judgement_data


# Backward-compatible names for existing imports.
def parse_critique(text: Any) -> dict[str, Any]:
    return parse_judgement(text)


def fallback_critique(raw_text: Any, error: Any) -> dict[str, Any]:
    return fallback_judgement(raw_text, error)


def apply_length_critique(critique_data: dict[str, Any], draft_text: str) -> dict[str, Any]:
    return apply_length_judgement(critique_data, draft_text)


parse_judge = parse_judgement
fallback_judge = fallback_judgement


class ScriptStageStore:
    """UTF-8 append-only script stage persistence under ideas/scripts/<idea_id>.json."""

    def __init__(self, base: Path):
        self.base = Path(base) / "scripts"
        self.base.mkdir(parents=True, exist_ok=True)
        self._usage_lock = Lock()

    def path(self, idea_id: str) -> Path:
        if not isinstance(idea_id, str) or not idea_id or Path(idea_id).name != idea_id:
            raise FileNotFoundError(idea_id)
        return self.base / f"{idea_id}.json"

    def load(self, idea_id: str) -> dict[str, Any]:
        try:
            value = json.loads(self.path(idea_id).read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError, UnicodeDecodeError):
            return {}

    def save(self, document: dict[str, Any]) -> dict[str, Any]:
        idea_id = str(document.get("idea_id") or "")
        atomic_write(self.path(idea_id), json.dumps(document, ensure_ascii=False, indent=2) + "\n")
        return document

    def log_usage(self, job_id: str, record: dict[str, Any]) -> None:
        with self._usage_lock:
            with (self.base / "usage.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({**record, "script_run_id": job_id}, ensure_ascii=False) + "\n")


def _card_info(card: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": _clean(card.get("title_my")),
        "hook": _clean(card.get("hook_my")),
        "changed_view": _clean(card.get("changed_view")),
        "bucket": card.get("bucket"),
    }


def _named_references(pack: dict[str, Any]) -> list[dict[str, str]]:
    """Return only evidence items where the source actually supplied an anchor."""
    references: list[dict[str, str]] = []
    evidence = pack.get("evidence") if isinstance(pack.get("evidence"), list) else []
    for item in evidence:
        if not isinstance(item, dict):
            continue
        fields = {
            key: _clean(item.get(key))
            for key in ("named_people", "year", "institution_or_place", "what_they_found",
                        "concrete_detail")
        }
        if any(value and value.lower() != NOT_IN_SOURCE for value in fields.values()):
            references.append({"fact": _clean(item.get("fact")), **fields})
    return references


def _pack_anchors(pack: dict[str, Any]) -> list[dict[str, str]]:
    return _named_references(pack)


def _stub_narration(card: dict[str, Any], outline: dict[str, Any], *, round_no: int = 1,
                    revision_no: int = 0) -> str:
    title = _clean(card.get("title_my")) or "ဇာတ်လမ်း"
    hook = _clean(outline.get("hook_scene")) or "ညနေခင်း လက်ဖက်ရည်ဆိုင်မှာ ခင်ဗျားတစ်ယောက်တည်း ထိုင်နေတယ်။"
    sections = outline.get("sections") if isinstance(outline.get("sections"), list) else []
    if not sections:
        sections = [
            {"question": f"အပိုင်း {index}", "evidence": "", "turn": "", "target_chars": 2200}
            for index in range(1, 6)
        ]
    total_target = sum(max(int(item.get("target_chars") or 0), 300) for item in sections if isinstance(item, dict)) or TARGET_CHARS
    target_total = 10400
    paragraphs: list[str] = [hook]
    for index, section in enumerate(sections, start=1):
        if not isinstance(section, dict):
            continue
        target = max(int(round(max(int(section.get("target_chars") or 0), 300) * target_total / total_target)), 500)
        question = _clean(section.get("question")) or f"အပိုင်း {index}"
        evidence = _clean(section.get("evidence"))
        turn = _clean(section.get("turn"))
        unit = (
            f"{question} အကြောင်းကို ဆက်ကြည့်ရအောင်။ ခင်ဗျားရဲ့ နေ့စဉ်ဘဝမှာ ဒီအချက်က ဘယ်လိုပေါ်လာသလဲ စဉ်းစားကြည့်ပါ။ "
            f"{evidence + ' ' if evidence else ''}ဒါကို သိထားခြင်းက နောက်တစ်လှမ်းအတွက် အထောက်အကူဖြစ်တယ်။ "
            f"{turn + ' ' if turn else ''}ဒါပေမဲ့ ဒီမှာ နောက်ထပ်မေးစရာ တစ်ခုပေါ်လာတယ်။ "
        )
        pieces: list[str] = []
        while sum(len(piece) for piece in pieces) < target:
            pieces.append(unit)
        if revision_no:
            pieces.append("အရင်အဖြေထက် နည်းနည်းပိုရှင်းအောင် ပြောရရင် ဒီအပိုင်းက ခင်ဗျားရဲ့အမြင်ကို တစ်ဆင့်တက်စေတယ်။ ")
        paragraphs.append("".join(pieces)[:target].rstrip())
    ending = _clean(outline.get("ending_takeaway")) or "အရင်က ရိုးရိုးထင်ခဲ့တဲ့အရာကို အခု နောက်တစ်မျက်နှာကနေ မြင်လာနိုင်ပြီ။"
    if revision_no:
        ending += f" (ပြင်ဆင်မှု {revision_no})"
    text = "\n\n".join([*paragraphs, ending]).strip()
    filler_index = 0
    while len(text) < 10100:
        section = sections[filler_index % len(sections)] if sections else {}
        question = _clean(section.get("question")) if isinstance(section, dict) else ""
        filler = (
            f"နောက်တစ်ခါ ဒီအကြောင်းကို တွေးကြည့်တဲ့အခါ {question or title} နဲ့ ဆက်စပ်နေတဲ့ နေ့စဉ်မြင်ကွင်းတစ်ခုကို ပြန်သတိရလာနိုင်တယ်။ "
            "ခင်ဗျားဘာသာ စဉ်းစားကြည့်ရင် အဖြေက နည်းနည်းပိုရှင်းလာနိုင်တယ်။"
        )
        text = f"{text}\n\n{filler}"
        filler_index += 1
    if len(text) > BAND_MAX - 100:
        cut = text.rfind("\n\n", 0, BAND_MAX - 100)
        if cut > BAND_MIN:
            text = text[:cut].rstrip()
    return text


def _stub_judgement(revision_index: int) -> dict[str, Any]:
    if revision_index == 0:
        defect = {
            "quote": "အလယ်ပိုင်း",
            "rule": "repetition_drag: အလယ်ပိုင်းတွင် ထပ်ခါတလဲလဲ ရှင်းလင်းချက် အနည်းငယ်ရှိသည်။",
            "fix": "ထပ်နေသော စာကြောင်းများကို ချုံ့ပြီး အသစ်သော ဥပမာတစ်ခု ထည့်ပါ။",
        }
        return {
            "score": 6.0,
            "summary_my": "ဖွဲ့စည်းပုံနှင့် အရှည် ကောင်းမွန်ပါသည်။ အချို့နေရာ ထပ်နေမှုကို အနည်းငယ် ချုံ့ရန် လိုပါသည်။",
            "defects": [defect],
            "strengths": ["အစပိုင်း hook နှင့် အဆုံးသတ်က ရှင်းလင်းပါသည်။"],
            "raw_text": "",
        }
    return {
        "score": 8.0,
        "summary_my": "Target score ရပါပြီ။ ပေါ့ပါးပြီး ရှင်းလင်းပါသည်။",
        "defects": [],
        "strengths": ["Hook နှင့် cause-effect ကွင်းဆက် ကောင်းသည်။"],
        "raw_text": "",
    }


class ScriptStageService:
    def __init__(self, ideas_base: Path, config: dict[str, Any], *, champion_service: Any = None,
                 research_service: Any = None, research_store: ResearchPackStore | None = None,
                 provider: Any = None, ledger: CostLedger | None = None):
        self.config = config
        self.ideas_base = Path(ideas_base)
        self.store = ScriptStageStore(ideas_base)
        if research_store is not None:
            self.research_store = research_store
        elif research_service is not None and getattr(research_service, "store", None) is not None:
            self.research_store = research_service.store
        else:
            self.research_store = ResearchPackStore(ideas_base)
        self.champion_service = champion_service
        if self.champion_service is None and research_service is not None:
            self.champion_service = getattr(research_service, "champion_service", None)
        self.provider = provider
        self.ledger = ledger or CostLedger(config.get("cost_usage_path") or cost_usage_path())
        router_config = config.get("openrouter") if isinstance(config.get("openrouter"), dict) else {}
        reasoning_config = router_config.get("structured_reasoning") if isinstance(router_config.get("structured_reasoning"), dict) else {}
        self.draft_max_output_tokens = max(SCRIPT_MAX_OUTPUT_TOKENS,
                                           int(router_config.get("draft_max_output_tokens", SCRIPT_MAX_OUTPUT_TOKENS)))
        self.revision_max_output_tokens = max(SCRIPT_MAX_OUTPUT_TOKENS,
                                              int(router_config.get("revision_max_output_tokens", SCRIPT_MAX_OUTPUT_TOKENS)))
        self.critique_max_output_tokens = max(CRITIQUE_MAX_OUTPUT_TOKENS,
                                              int(router_config.get("critique_max_output_tokens", CRITIQUE_MAX_OUTPUT_TOKENS)))
        self.reasoning_max_tokens = int(reasoning_config.get("max_tokens", STRUCTURED_REASONING_MAX_TOKENS))
        self.thinking_budget = int(config.get("script_thinking_budget", DEFAULT_THINKING_BUDGET))
        self.call_timeout = float(config.get("script_call_timeout_seconds", config.get("timeout_seconds", 240)))
        self._locks_guard = Lock()
        self._locks: dict[str, Lock] = {}

    # ---------- chosen champion / research input ----------

    def chosen_card(self) -> dict[str, Any] | None:
        if self.champion_service is None:
            return None
        try:
            state = self.champion_service.state()
        except Exception:
            return None
        candidate_id = str((state.get("last_choice") or {}).get("candidate_id") or "")
        for round_record in reversed(state.get("rounds", [])):
            if not isinstance(round_record, dict):
                continue
            chosen = round_record.get("chosen")
            if isinstance(chosen, dict) and (not candidate_id or str(chosen.get("candidate_id")) == candidate_id):
                return chosen
            if candidate_id:
                for card in round_record.get("shown", []):
                    if isinstance(card, dict) and str(card.get("candidate_id")) == candidate_id:
                        return card
        return None

    def idea_id(self, card: dict[str, Any]) -> str:
        raw = str(card.get("candidate_id") or "champion")
        safe = re.sub(r"[^A-Za-z0-9_.-]", "-", raw).strip("-") or "champion"
        return f"idea-{safe}"

    def _research_document(self, idea_id: str) -> dict[str, Any]:
        try:
            document = self.research_store.load(idea_id)
            return document if isinstance(document, dict) else {}
        except Exception:
            return {}

    def latest_research(self, idea_id: str) -> dict[str, Any] | None:
        document = self._research_document(idea_id)
        for version in reversed(document.get("versions", [])):
            if (isinstance(version, dict) and version.get("status") == "complete"
                    and isinstance(version.get("pack"), dict) and isinstance(version.get("outline"), dict)):
                return version
        return None

    def _research_version(self, idea_id: str, version_id: Any) -> dict[str, Any] | None:
        if not version_id:
            return None
        document = self._research_document(idea_id)
        for version in document.get("versions", []):
            if (isinstance(version, dict) and version.get("id") == version_id
                    and version.get("status") == "complete"
                    and isinstance(version.get("pack"), dict) and isinstance(version.get("outline"), dict)):
                return version
        return None

    # ---------- estimate / cost ----------

    @staticmethod
    def _model_for_role(roles: dict[str, Any], role: str) -> Any:
        if role == "judge":
            return roles.get("judge") or roles.get("critique")
        return roles.get(role)

    def estimate(self, plan: str = "full") -> dict[str, Any]:
        plan = plan if plan in _PLAN_ASSUMPTIONS else "full"
        assumptions = _PLAN_ASSUMPTIONS[plan]
        roles = self.config.get("roles") if isinstance(self.config.get("roles"), dict) else {}
        prices = ((self.config.get("openrouter") or {}).get("prices", {})
                  if isinstance(self.config.get("openrouter"), dict) else {})
        base = {
            "plan": plan,
            "model_calls": len(assumptions),
            "worst_case": plan in ("full", "draft"),
            "max_judge_calls": MAX_JUDGE_CALLS,
            "max_revision_calls": MAX_REVISIONS,
            "roles": {role: self._model_for_role(roles, role) for role, _, _ in assumptions},
            "assumptions": [
                {"role": role, "input_tokens": input_tokens, "output_tokens": output_tokens}
                for role, input_tokens, output_tokens in assumptions
            ],
        }
        if self.config.get("stub_mode", True):
            return {**base, "estimated_cost_usd": 0.0, "mode": "stub"}
        total = 0.0
        for role, input_tokens, output_tokens in assumptions:
            model = self._model_for_role(roles, role)
            price = prices.get(model) if model else None
            if isinstance(price, dict):
                total += input_tokens * float(price.get("prompt", 0)) + output_tokens * float(price.get("completion", 0))
        if total <= 0:
            total = ESTIMATE_FALLBACK_USD
        return {**base, "estimated_cost_usd": round(total, 6), "mode": "live"}

    def _actual_cost(self, run_id: str) -> float:
        try:
            records = self.ledger.records()
        except Exception:
            records = []
        total = 0.0
        for record in records:
            if str(record.get("job_id")) == run_id:
                try:
                    total += float(record.get("cost_usd") or 0)
                except (TypeError, ValueError):
                    continue
        return round(total, 10)

    @staticmethod
    def _prior_cost(runs: list[dict[str, Any]]) -> float:
        total = 0.0
        for run in runs:
            if isinstance(run, dict):
                try:
                    total += float(run.get("actual_cost_usd") or 0)
                except (TypeError, ValueError):
                    continue
        return round(total, 10)

    # ---------- progress / stale recovery ----------

    def _lock(self, idea_id: str) -> Lock:
        with self._locks_guard:
            return self._locks.setdefault(idea_id, Lock())

    def _is_running(self, document: dict[str, Any]) -> bool:
        progress = document.get("progress") if isinstance(document.get("progress"), dict) else {}
        if not progress.get("running"):
            return False
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(str(progress.get("updated_at")))).total_seconds()
        except (TypeError, ValueError):
            age = SCRIPT_STALE_SECONDS + 1
        return age <= SCRIPT_STALE_SECONDS

    @staticmethod
    def _has_content(run: dict[str, Any]) -> bool:
        return bool(run.get("draft_version_id") or run.get("current_version_id")
                    or run.get("judgement_ids") or run.get("revision_version_ids"))

    def _find_run(self, document: dict[str, Any], run_id: str | None = None) -> dict[str, Any]:
        runs = [item for item in document.get("runs", []) if isinstance(item, dict)]
        if run_id:
            for run in runs:
                if run.get("id") == run_id or run.get("run_id") == run_id:
                    return run
            raise ScriptStageError("Script run ကို မတွေ့ပါ။")
        current_id = document.get("current_run_id")
        for run in runs:
            if run.get("id") == current_id:
                return run
        if runs:
            return runs[-1]
        raise ScriptStageError("Script run မရှိသေးပါ။")

    def _find_script_version(self, document: dict[str, Any], version_id: Any) -> dict[str, Any] | None:
        if not version_id:
            return None
        for version in document.get("versions", []):
            if isinstance(version, dict) and version.get("id") == version_id:
                return version
        return None

    def _find_judgement(self, document: dict[str, Any], judgement_id: Any) -> dict[str, Any] | None:
        if not judgement_id:
            return None
        for judgement in document.get("judgements", []):
            if isinstance(judgement, dict) and judgement.get("id") == judgement_id:
                return judgement
        return None

    @staticmethod
    def _versions(document: dict[str, Any]) -> list[dict[str, Any]]:
        return [item for item in document.get("versions", [])
                if isinstance(item, dict) and item.get("kind") in ("draft", "revision")]

    @staticmethod
    def _version_score(version: dict[str, Any]) -> float | None:
        value = version.get("score")
        if value is None or isinstance(value, bool):
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @classmethod
    def _best_score(cls, versions: list[dict[str, Any]]) -> float | None:
        scores = [score for score in (cls._version_score(v) for v in versions) if score is not None]
        return max(scores) if scores else None

    @classmethod
    def _recommended_version(cls, document: dict[str, Any]) -> dict[str, Any] | None:
        versions = cls._versions(document)
        current_run_id = document.get("current_run_id")
        scoped = [v for v in versions if v.get("run_id") == current_run_id]
        if scoped:
            versions = scoped
        if not versions:
            return None
        scored: list[tuple[float, int, int, int, dict[str, Any]]] = []
        for version in versions:
            score = cls._version_score(version)
            if score is None:
                continue
            try:
                number = int(version.get("version_number") or 0)
            except (TypeError, ValueError):
                number = 0
            try:
                char_count = int(version.get("char_count") or version.get("character_count")
                                 or len(str(version.get("text") or "")))
            except (TypeError, ValueError):
                char_count = len(str(version.get("text") or ""))
            in_band = 1 if BAND_MIN <= char_count <= BAND_MAX else 0
            distance = abs(TARGET_CHARS - char_count)
            scored.append((score, in_band, -distance, number, version))
        if scored:
            return max(scored, key=lambda item: item[:4])[4]
        def number(version: dict[str, Any]) -> int:
            try:
                return int(version.get("version_number") or 0)
            except (TypeError, ValueError):
                return 0
        return max(versions, key=number)

    def _progress_payload(self, document: dict[str, Any], run: dict[str, Any] | None, *,
                          running: bool, state: str, step: str, message_my: str,
                          error_my: str = "", error_reason_my: str = "",
                          error_detail: str = "") -> dict[str, Any]:
        versions = self._versions(document)
        run_id = (run or {}).get("id") or document.get("current_run_id")
        scoped = [v for v in versions if v.get("run_id") == run_id]
        best = self._best_score(scoped or versions)
        recommended = self._recommended_version(document)
        run = run or {}
        return {
            "state": state,
            "running": running,
            "run_id": run.get("id"),
            "version_id": run.get("id"),
            "round": run.get("round", 1),
            "step": step,
            "step_label_my": STEP_LABELS_MY.get(step, step),
            "message_my": message_my,
            "judge_calls": len(run.get("judgement_ids") or []),
            "max_judge_calls": MAX_JUDGE_CALLS,
            "revisions_done": len(run.get("revision_version_ids") or []),
            "max_revisions": MAX_REVISIONS,
            "target_score": TARGET_SCORE,
            "best_score": best,
            "recommended_version_id": recommended.get("id") if recommended else None,
            "target_reached": bool(best is not None and best >= TARGET_SCORE),
            "error_my": error_my,
            "error_reason_my": error_reason_my,
            "error_detail": error_detail,
            "updated_at": utc_now(),
        }

    def recover_stale(self, idea_id: str, document: dict[str, Any] | None = None) -> bool:
        document = document or self.store.load(idea_id)
        progress = document.get("progress") if isinstance(document.get("progress"), dict) else {}
        if not progress.get("running") or self._is_running(document):
            return False
        run_id = str(progress.get("run_id") or progress.get("version_id") or document.get("current_run_id") or "")
        try:
            run = self._find_run(document, run_id or None)
        except ScriptStageError:
            run = None
        step = str(progress.get("step") or "")
        if step == "critique":
            step = "judge"
        if not isinstance(run, dict):
            document["error_my"] = ""
            document["error_reason_my"] = ""
            document["error_detail"] = ""
            document["progress"] = self._progress_payload(
                document, None, running=False, state="stale", step="",
                message_my="အရင် script run ပြတ်တောက်သွားပါသည်။ ပြန်စနိုင်ပါပြီ။",
            )
            document["updated_at"] = utc_now()
            self.store.save(document)
            return True
        if run.get("status") == "running":
            run["status"] = "partial" if self._has_content(run) else "failed"
            if step in STEPS:
                run["failed_step"] = step
            run["finished_at"] = utc_now()
            failures = run.setdefault("failures", [])
            message = "အရင် script run ပြတ်တောက်သွားပါသည်။"
            if not any(isinstance(item, dict) and item.get("message_my") == message for item in failures):
                failures.append(failure_record(step if step in STEPS else "draft", message,
                                               "Script run interrupted before completion", reason_my=message))
            run["error_my"] = message
            run["error_reason_my"] = message
            run["error_detail"] = ""
            run["actual_cost_usd"] = self._actual_cost(str(run.get("run_id") or ""))
            run["total_cost_usd"] = round(float(run.get("prior_cost_usd") or 0) + run["actual_cost_usd"], 10)
            document["error_my"] = message
            document["error_reason_my"] = message
            document["error_detail"] = ""
        document["progress"] = self._progress_payload(
            document, run, running=False, state="stale", step=step,
            message_my="အရင် script run ပြတ်တောက်သွားပါသည်။ ပြန်စနိုင်ပါပြီ။",
        )
        document["updated_at"] = utc_now()
        self.store.save(document)
        return True

    # ---------- lifecycle ----------

    def _begin_document_common(self, document: dict[str, Any], idea_id: str, card: dict[str, Any],
                               research: dict[str, Any], run: dict[str, Any], *, step: str,
                               message_my: str) -> None:
        document.setdefault("idea_id", idea_id)
        document.setdefault("created_at", utc_now())
        document.setdefault("versions", [])
        document.setdefault("judgements", [])
        document.setdefault("runs", [])
        document["champion"] = card
        document["research_version_id"] = research.get("id")
        document["updated_at"] = utc_now()
        document["error_my"] = ""
        document["error_reason_my"] = ""
        document["error_detail"] = ""
        document["progress"] = self._progress_payload(
            document, run, running=True, state="running", step=step, message_my=message_my,
        )

    def _new_run(self, document: dict[str, Any], idea_id: str, run_id: str, *,
                 research_id: str, prior_cost: float, estimate_plan: str, **extra: Any) -> dict[str, Any]:
        run = {
            "id": run_id,
            "run_id": run_id,
            "seq": len(document.get("runs", [])) + 1,
            "round": 1,
            "created_at": utc_now(),
            "finished_at": None,
            "status": "running",
            "failed_step": None,
            "mode": "stub" if self.config.get("stub_mode", True) else "live",
            "resumed_from": None,
            "resume_from": "full",
            "based_on_run_id": None,
            "research_version_id": research_id,
            "draft_version_id": None,
            "current_version_id": None,
            "revision_version_ids": [],
            "judgement_ids": [],
            "judged_version_ids": [],
            "last_judgement_id": None,
            "last_score": None,
            "last_parse_failed": False,
            "last_has_raw": False,
            "last_has_guidance": False,
            "revisions_done": 0,
            "target_reached": False,
            "verdict": None,
            "recommended_version_id": None,
            "best_score": None,
            "failures": [],
            "failed_calls": [],
            "warnings": [],
            "model_calls": [],
            "estimated_cost_usd": self.estimate(estimate_plan)["estimated_cost_usd"],
            "actual_cost_usd": 0.0,
            "prior_cost_usd": round(prior_cost, 10),
            "total_cost_usd": round(prior_cost, 10),
            "term": None,
            "term_id": None,
            "error_my": "",
            "error_reason_my": "",
            "error_detail": "",
            "sent_job_id": None,
            **extra,
        }
        document.setdefault("runs", []).append(run)
        return run

    def begin(self) -> tuple[str, str]:
        card = self.chosen_card()
        if not card:
            raise ScriptStageError(NO_CHAMPION_MY)
        idea_id = self.idea_id(card)
        with self._lock(idea_id):
            document = self.store.load(idea_id)
            if (document.get("progress") or {}).get("running"):
                if self._is_running(document):
                    raise ScriptStageError("Script လုပ်ဆောင်နေဆဲဖြစ်ပါသည်။ ပြီးအောင်စောင့်ပါ။")
                self.recover_stale(idea_id, document)
                document = self.store.load(idea_id)
            research = self.latest_research(idea_id) or {"id": "none"}
            runs = document.get("runs") if isinstance(document.get("runs"), list) else []
            latest = runs[-1] if runs and isinstance(runs[-1], dict) else None
            if latest and latest.get("status") in ("running", "partial", "failed"):
                if self.resume_plan(latest):
                    raise ScriptStageError("မပြီးသေးသော script run ရှိပါသည်။ 'ပြန်စမယ်' ကို နှိပ်ပါ။")
                raise ScriptStageError("မပြီးဆုံးသေးသော script run ရှိပါသည်။ ပြန်စရန် resume ကို နှိပ်ပါ။")
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
            run_id = f"script:{idea_id}:{stamp}"
            run = self._new_run(document, idea_id, run_id, research_id=str(research.get("id")),
                                prior_cost=self._prior_cost(runs), estimate_plan="full")
            document["current_run_id"] = run_id
            self._begin_document_common(
                document, idea_id, card, research, run,
                step="draft", message_my=STEP_MESSAGES_MY["draft"],
            )
            self.store.save(document)
        return idea_id, run_id

    def run(self) -> dict[str, Any]:
        idea_id, run_id = self.begin()
        self.execute(idea_id, run_id)
        return self.view()

    @staticmethod
    def _next_step(run: dict[str, Any]) -> str | None:
        # Feeling-first direct writing: draft, then one expand pass if short.
        if not run.get("draft_version_id"):
            return "draft"
        if int(run.get("expands_done") or 0) < 2 and int(run.get("draft_chars") or 0) < BAND_MIN:
            return "expand"
        return None

    @staticmethod
    def resume_plan(run: dict[str, Any] | None) -> str | None:
        """Return the step a failed/partial run can resume from, if any."""
        if not isinstance(run, dict) or run.get("status") == "complete":
            return None
        step = ScriptStageService._next_step(run)
        if step is None:
            return None
        if step == "judge":
            if not (run.get("current_version_id") or run.get("draft_version_id")):
                return None
        if step == "revision":
            if not run.get("current_version_id") or not run.get("last_judgement_id"):
                return None
        return step

    def _select_resume_run(self, document: dict[str, Any], run_id: str | None) -> dict[str, Any]:
        runs = [item for item in document.get("runs", []) if isinstance(item, dict)]
        if not runs:
            raise ScriptStageError("ဆက်လုပ်နိုင်သော run မရှိပါ။")
        if run_id:
            source = next((item for item in runs if item.get("id") == run_id or item.get("run_id") == run_id), None)
            if source is None:
                raise ScriptStageError("ဆက်လုပ်မည့် run ကို မတွေ့ပါ။")
            return source
        current_id = document.get("current_run_id")
        return next((item for item in runs if item.get("id") == current_id), None) or runs[-1]

    def begin_resume(self, run_id: str | None = None) -> tuple[str, str]:
        card = self.chosen_card()
        if not card:
            raise ScriptStageError(NO_CHAMPION_MY)
        idea_id = self.idea_id(card)
        with self._lock(idea_id):
            document = self.store.load(idea_id)
            if (document.get("progress") or {}).get("running"):
                if self._is_running(document):
                    raise ScriptStageError("Script လုပ်ဆောင်နေဆဲဖြစ်ပါသည်။ ပြီးအောင်စောင့်ပါ။")
                self.recover_stale(idea_id, document)
                document = self.store.load(idea_id)
            source = self._select_resume_run(document, run_id)
            plan = self.resume_plan(source)
            if not plan:
                raise ScriptStageError("ဆက်လုပ်နိုင်သော မပြီးဆုံးသေးသည့် run မရှိပါ။")
            research = (self._research_version(idea_id, source.get("research_version_id"))
                        or self.latest_research(idea_id))
            if not research:
                research = {"id": "none"}
            if plan in ("judge", "revision"):
                target_id = source.get("current_version_id") or source.get("draft_version_id")
                if not self._find_script_version(document, target_id):
                    raise ScriptStageError("ပြန်အသုံးပြုမည့် script version ကို မတွေ့ပါ။")
            if plan == "revision" and not self._find_judgement(document, source.get("last_judgement_id")):
                raise ScriptStageError("ပြန်အသုံးပြုမည့် taste judge အဖြေကို မတွေ့ပါ။")
            runs = document.get("runs") if isinstance(document.get("runs"), list) else []
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
            new_id = f"script:{idea_id}:{stamp}"
            revision_ids = list(source.get("revision_version_ids") or [])
            run = self._new_run(
                document, idea_id, new_id,
                research_id=str(source.get("research_version_id") or research.get("id")),
                prior_cost=self._prior_cost(runs), estimate_plan=plan,
                resumed_from=source.get("id"), resume_from=plan,
                based_on_run_id=source.get("based_on_run_id"),
                draft_version_id=source.get("draft_version_id"),
                current_version_id=source.get("current_version_id"),
                revision_version_ids=revision_ids,
                judgement_ids=list(source.get("judgement_ids") or []),
                judged_version_ids=list(source.get("judged_version_ids") or []),
                last_judgement_id=source.get("last_judgement_id"),
                last_score=source.get("last_score"),
                last_parse_failed=bool(source.get("last_parse_failed")),
                last_has_raw=bool(source.get("last_has_raw")),
                last_has_guidance=bool(source.get("last_has_guidance")),
                revisions_done=len(revision_ids),
            )
            document["current_run_id"] = new_id
            self._begin_document_common(
                document, idea_id, card, research, run,
                step=plan, message_my=STEP_MESSAGES_MY.get(plan, "ပြန်လုပ်နေသည်…"),
            )
            self.store.save(document)
        return idea_id, new_id

    def resume(self, run_id: str | None = None) -> dict[str, Any]:
        idea_id, new_run_id = self.begin_resume(run_id)
        self.execute(idea_id, new_run_id)
        return self.view()

    # ---------- execution ----------

    def _save_progress(self, document: dict[str, Any], run: dict[str, Any], step: str,
                       message: str | None = None) -> None:
        revisions = len(run.get("revision_version_ids") or [])
        judges = len(run.get("judgement_ids") or [])
        base_message = message or STEP_MESSAGES_MY.get(step, "")
        if step == "judge":
            base_message = f"{base_message} (judge {judges + 1}/{MAX_JUDGE_CALLS})"
        elif step == "revision":
            base_message = f"{base_message} (revision {revisions + 1}/{MAX_REVISIONS})"
        document["progress"] = self._progress_payload(
            document, run, running=True, state="running", step=step, message_my=base_message,
        )
        document["updated_at"] = utc_now()
        self.store.save(document)

    def _llm(self) -> LLM:
        config = {
            **self.config,
            "cost_usage_path": self.ledger.path,
            "retry": {"max_attempts": 1, "backoff_seconds": 0},
        }
        return LLM(self.store, config=config, provider=self.provider)

    @staticmethod
    def _call_record(role: str, result: Any, timeout_seconds: float) -> dict[str, Any]:
        usage = getattr(result, "usage", {})
        return {
            "role": role,
            "stage": f"script_{role}",
            "model": getattr(result, "model", ""),
            "route": getattr(result, "route", ""),
            "input_tokens": getattr(result, "input_tokens", 0),
            "output_tokens": getattr(result, "output_tokens", 0),
            "reasoning_tokens": getattr(result, "reasoning_tokens", 0),
            "thoughts_tokens": getattr(result, "thoughts_tokens", 0),
            "finish_reason": getattr(result, "finish_reason", None),
            "native_finish_reason": getattr(result, "native_finish_reason", None),
            "usage": usage if isinstance(usage, dict) else {},
            "attempts": getattr(result, "attempts", 1),
            "cost_usd": getattr(result, "cost_usd", 0.0),
            "timeout_seconds": timeout_seconds,
        }

    def _failure_call(self, role: str, exc: BaseException) -> dict[str, Any]:
        call = dict(getattr(exc, "diagnostics", {}) or {})
        call["role"] = role
        call["stage"] = f"script_{role}"
        call["timeout_seconds"] = self.call_timeout
        return call

    def execute(self, idea_id: str, run_id: str) -> None:
        document = self.store.load(idea_id)
        try:
            run = self._find_run(document, run_id)
        except ScriptStageError:
            return
        card = document.get("champion") or self.chosen_card() or {}
        try:
            research = self._research_version(idea_id, run.get("research_version_id"))
            if not research:
                research = self.latest_research(idea_id)
            if not research:
                research = {"id": "none"}  # feeling-first: research optional
            if self.config.get("stub_mode", True):
                self._stub_steps(document, run, card, research)
            else:
                self._live_steps(document, run, card, research)
            versions = self._versions(document)
            best = self._best_score(versions)
            recommended = self._recommended_version(document)
            reached = bool(best is not None and best >= TARGET_SCORE)
            run["status"] = "complete"
            run["finished_at"] = utc_now()
            run["failed_step"] = None
            run["revisions_done"] = len(run.get("revision_version_ids") or [])
            run["best_score"] = best
            run["recommended_version_id"] = recommended.get("id") if recommended else None
            run["target_reached"] = reached
            run["verdict"] = "target_reached" if reached else "target_not_reached"
            run["error_my"] = ""
            run["error_reason_my"] = ""
            run["error_detail"] = ""
            document["error_my"] = ""
            document["error_reason_my"] = ""
            document["error_detail"] = ""
            if reached:
                message = (
                    "ပြီးပါပြီ။ Target score 7/10 ရပါပြီ။ "
                    "အမြင့်ဆုံး version ကို အကြံပြုထားပါသည်။"
                )
            elif best is not None:
                message = (
                    "ပြီးပါပြီ။ ဒါပေမဲ့ target score 7/10 မရသေးပါ။ "
                    "ပြင်ဆင်မှု အများဆုံး ၂ ကြိမ် ပြည့်သွားပါပြီ။ "
                    "အမြင့်ဆုံး version ကို အကြံပြုထားပါသည်။"
                )
            else:
                message = (
                    "ပြီးပါပြီ။ Taste judge အဖြေကို ဖတ်၍မရသောကြောင့် score မရပါ။ "
                    "ရှိသော version များကို သိမ်းထားပြီး အမြင့်ဆုံး/နောက်ဆုံး version ကို အကြံပြုထားပါသည်။"
                )
            document["progress"] = self._progress_payload(
                document, run, running=False, state="complete", step="done", message_my=message,
            )
            self.store.save(document)
        except StepError as exc:
            step = exc.step if exc.step in STEPS else "judge"
            record = failure_record(step, exc.message_my, detail=exc.detail, reason_my=exc.reason_my,
                                    call=exc.call)
            run["failed_step"] = step
            run["error_my"] = exc.message_my
            run["error_reason_my"] = record["reason_my"]
            run["error_detail"] = record["detail"]
            run.setdefault("failures", []).append(record)
            if exc.call:
                run.setdefault("failed_calls", []).append(exc.call)
            run["status"] = "partial" if self._has_content(run) else "failed"
            run["finished_at"] = utc_now()
            versions = self._versions(document)
            best = self._best_score(versions)
            recommended = self._recommended_version(document)
            run["best_score"] = best
            run["recommended_version_id"] = recommended.get("id") if recommended else None
            run["target_reached"] = bool(best is not None and best >= TARGET_SCORE)
            run["revisions_done"] = len(run.get("revision_version_ids") or [])
            document["error_my"] = exc.message_my
            document["error_reason_my"] = record["reason_my"]
            document["error_detail"] = record["detail"]
            document["progress"] = self._progress_payload(
                document, run, running=False, state=run["status"], step=step,
                message_my=exc.message_my, error_my=exc.message_my,
                error_reason_my=record["reason_my"], error_detail=record["detail"],
            )
            self.store.save(document)
        except Exception as exc:
            step = self._next_step(run) or str((document.get("progress") or {}).get("step") or "draft")
            if step == "critique":
                step = "judge"
            if step not in STEPS:
                step = "draft"
            message = "Script လုပ်ဆောင်မှု မအောင်မြင်ပါ။ ထပ်ကြိုးစားပါ။"
            record = failure_record(step, message, detail=str(exc))
            run["failed_step"] = step
            run["error_my"] = message
            run["error_reason_my"] = record["reason_my"]
            run["error_detail"] = record["detail"]
            run.setdefault("failures", []).append(record)
            run["status"] = "partial" if self._has_content(run) else "failed"
            run["finished_at"] = utc_now()
            versions = self._versions(document)
            best = self._best_score(versions)
            recommended = self._recommended_version(document)
            run["best_score"] = best
            run["recommended_version_id"] = recommended.get("id") if recommended else None
            run["target_reached"] = bool(best is not None and best >= TARGET_SCORE)
            run["revisions_done"] = len(run.get("revision_version_ids") or [])
            document["error_my"] = message
            document["error_reason_my"] = record["reason_my"]
            document["error_detail"] = record["detail"]
            document["progress"] = self._progress_payload(
                document, run, running=False, state=run["status"], step=step,
                message_my=message, error_my=message,
                error_reason_my=record["reason_my"], error_detail=record["detail"],
            )
            self.store.save(document)
        finally:
            run["actual_cost_usd"] = self._actual_cost(str(run.get("run_id") or ""))
            prior = round(float(run.get("prior_cost_usd") or 0), 10)
            run["prior_cost_usd"] = prior
            run["total_cost_usd"] = round(prior + run["actual_cost_usd"], 10)
            document["updated_at"] = utc_now()
            document["current_run_id"] = run["id"]
            self.store.save(document)

    def _next_version_number(self, document: dict[str, Any]) -> int:
        versions = self._versions(document)
        highest = 0
        for version in versions:
            try:
                highest = max(highest, int(version.get("version_number") or 0))
            except (TypeError, ValueError):
                continue
        return max(highest, len(versions)) + 1

    def _create_script_version(self, document: dict[str, Any], run: dict[str, Any], kind: str,
                               text: str, *, route: str = "stub", model: str = "stub") -> dict[str, Any]:
        clean, counts, warnings = validate_script(text)
        band = check_length_band(clean)
        warnings = list(warnings)
        warning = length_band_warning(band)
        if warning:
            warnings.append(warning)
        number = self._next_version_number(document)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        label = ("မူကြမ်း" if kind == "draft" else "ပြင်ဆင်ပြီး") + f" v{number}"
        version = {
            "id": f"v{number}-{kind}-{stamp}",
            "text": clean,
            "kind": kind,
            "label_my": label,
            "version_number": number,
            "created_at": utc_now(),
            "length": "normal",
            "route": route,
            "model": model,
            "notes_used": False,
            "warnings": warnings,
            "char_count": counts["char_count"],
            "character_count": counts["char_count"],
            "sentence_count": counts["sentence_count"],
            "average_words_per_sentence": counts["average_words_per_sentence"],
            "round": int(run.get("round") or 1),
            "run_id": run.get("run_id"),
            "research_version_id": run.get("research_version_id"),
            "length_in_band": band["in_band"],
            "length_band": band,
            "score": None,
            "judge_id": None,
            "judge_parse_failed": False,
            "judge_defects": [],
            "judge_strengths": [],
        }
        document.setdefault("versions", []).append(version)
        document["current_version_id"] = version["id"]
        document["updated_at"] = utc_now()
        return version

    def _store_judgement(self, document: dict[str, Any], run: dict[str, Any],
                         target: dict[str, Any], judgement_data: dict[str, Any],
                         *, raw_text: str = "") -> dict[str, Any]:
        target_id = target.get("id")
        parse_failed = bool(judgement_data.get("parse_failed"))
        defects = judgement_data.get("defects") if isinstance(judgement_data.get("defects"), list) else []
        strengths = judgement_data.get("strengths") if isinstance(judgement_data.get("strengths"), list) else []
        score = _parse_score(judgement_data.get("score"))
        raw = str(raw_text or judgement_data.get("raw_text") or "")
        existing = [item for item in run.get("judgement_ids", [])
                    if str(item).startswith(f"judge-{run['id']}-")]
        number = len(existing) + 1
        record = {
            "id": f"judge-{run['id']}-{number}",
            "created_at": utc_now(),
            "run_id": run.get("run_id"),
            "target_version_id": target_id,
            "score": score,
            "defects": defects,
            "strengths": strengths,
            "summary_my": judgement_data.get("summary_my", ""),
            "data": judgement_data,
            "raw_text": raw,
            "parse_failed": parse_failed,
            "target_char_count": target.get("char_count", len(str(target.get("text") or ""))),
            "draft_char_count": judgement_data.get("draft_char_count", target.get("char_count", 0)),
            "length_in_band": judgement_data.get("length_in_band", target.get("length_in_band")),
        }
        document.setdefault("judgements", []).append(record)
        target["score"] = score
        target["judge_id"] = record["id"]
        target["judge_parse_failed"] = parse_failed
        target["judge_defects"] = defects
        target["judge_strengths"] = strengths
        run.setdefault("judgement_ids", []).append(record["id"])
        judged = run.setdefault("judged_version_ids", [])
        if target_id not in judged:
            judged.append(target_id)
        run["last_judgement_id"] = record["id"]
        run["last_score"] = score
        run["last_parse_failed"] = parse_failed
        has_raw = bool(raw.strip())
        run["last_has_raw"] = has_raw
        run["last_has_guidance"] = bool(defects or has_raw)
        run["current_version_id"] = target_id
        if parse_failed:
            warning = (
                "Taste judge အဖြေကို JSON အဖြစ် ဖတ်၍မရပါ။ မူရင်းစာသားကို သိမ်းထားပြီး "
                "ပြင်ဆင်မှုကို ဆက်လုပ်ခဲ့သည်။"
            )
            warnings = run.setdefault("warnings", [])
            if warning not in warnings:
                warnings.append(warning)
        self.store.save(document)
        return record

    def _live_steps(self, document: dict[str, Any], run: dict[str, Any], card: dict[str, Any],
                    research: dict[str, Any]) -> None:
        llm = self._llm()
        run_id = str(run["run_id"])
        while True:
            step = self._next_step(run)
            if not step:
                return
            self._save_progress(document, run, step)
            if step == "draft":
                self._draft_step(document, run, card, research, llm, run_id)
            elif step == "expand":
                self._expand_step(document, run, card, research, llm, run_id)
            elif step == "judge":
                self._judge_step(document, run, card, research, llm, run_id)
            else:
                self._revision_step(document, run, card, research, llm, run_id)

    def _draft_step(self, document: dict[str, Any], run: dict[str, Any], card: dict[str, Any],
                    research: dict[str, Any], llm: LLM, run_id: str) -> None:
        prompt = self._draft_prompt(card, research)
        try:
            result = llm.generate(
                run_id, "script_draft", prompt, grounded=False, json_mode=False,
                job_type="draft", retry_empty=True, timeout_seconds=self.call_timeout,
                max_output_tokens=self.draft_max_output_tokens, thinking_budget=self.thinking_budget,
            )
        except Exception as exc:
            raise StepError("draft", "Script မူကြမ်း ရေး၍ မရပါ။", sanitize_error(str(exc)),
                            call=self._failure_call("draft", exc)) from exc
        record = self._call_record("draft", result, self.call_timeout)
        run.setdefault("model_calls", []).append(record)
        try:
            version = self._create_script_version(document, run, "draft", result.text,
                                                  route=str(getattr(result, "route", "")),
                                                  model=str(getattr(result, "model", "")))
        except ScriptWriterError as exc:
            raise StepError("draft", "Script မူကြမ်းကို ဖတ်၍ မရပါ။", sanitize_error(str(exc)),
                            call=record) from exc
        run["draft_version_id"] = version["id"]
        run["current_version_id"] = version["id"]
        run["draft_chars"] = len(str(result.text or ""))
        self.store.save(document)

    def _expand_step(self, document, run, card, research, llm, run_id) -> None:
        target = self._find_script_version(document, run.get("current_version_id"))
        draft_text = str((target or {}).get("text") or "")
        prompt = (
            "Below is a Burmese narration draft that is too short. Rewrite it as ONE complete "
            f"script of about {TARGET_CHARS:,} Burmese characters, 110-130 sentences. Keep the same "
            "feeling, hook, voice and ending. Expand ONLY with concrete everyday scenes, deeper "
            "cause-effect layers about the viewer's own life, and short real examples. Never add a "
            "case chronicle, technical detail, filler, or recap. At most 3 technical terms total.\n"
            "Voice rules:\n" + VOICE_RULES + "\nDRAFT:\n" + draft_text
        )
        result = llm.generate(run_id, "script_expand", prompt, grounded=False, json_mode=False,
                              job_type="revision", retry_empty=True,
                              timeout_seconds=self.call_timeout,
                              max_output_tokens=self.revision_max_output_tokens,
                              thinking_budget=self.thinking_budget)
        record = self._call_record("revision", result, self.call_timeout)
        run.setdefault("model_calls", []).append(record)
        version = self._create_script_version(document, run, "revision", result.text,
                                              route=str(getattr(result, "route", "")),
                                              model=str(getattr(result, "model", "")))
        run.setdefault("revision_version_ids", []).append(version["id"])
        run["current_version_id"] = version["id"]
        run["expanded"] = True
        run["expands_done"] = int(run.get("expands_done") or 0) + 1
        run["draft_chars"] = len(str(result.text or ""))
        self.store.save(document)

    def _judge_step(self, document: dict[str, Any], run: dict[str, Any], card: dict[str, Any],
                    research: dict[str, Any], llm: LLM, run_id: str) -> None:
        target_id = run.get("current_version_id") or run.get("draft_version_id")
        target = self._find_script_version(document, target_id)
        if not target:
            raise StepError("judge", "စစ်ဆေးရန် script မရှိပါ။", "Missing script version for taste judge.")
        prompt = self._judge_prompt(card, research, str(target.get("text") or ""))
        try:
            result = llm.generate(
                run_id, "script_judge", prompt, grounded=False, json_mode=True,
                job_type="critique", retry_empty=True, timeout_seconds=self.call_timeout,
                max_output_tokens=self.critique_max_output_tokens,
                reasoning_max_tokens=self.reasoning_max_tokens,
            )
        except Exception as exc:
            raise StepError("judge", "Script ကို Taste judge စစ်ဆေး၍ မရပါ။", sanitize_error(str(exc)),
                            call=self._failure_call("judge", exc)) from exc
        record = self._call_record("judge", result, self.call_timeout)
        run.setdefault("model_calls", []).append(record)
        try:
            judgement_data = parse_judgement(result.text)
        except Exception as exc:
            judgement_data = fallback_judgement(result.text, exc)
        judgement_data = apply_length_judgement(judgement_data, str(target.get("text") or ""))
        self._store_judgement(document, run, target, judgement_data, raw_text=str(result.text or ""))

    def _revision_step(self, document: dict[str, Any], run: dict[str, Any], card: dict[str, Any],
                       research: dict[str, Any], llm: LLM, run_id: str) -> None:
        target_id = run.get("current_version_id") or run.get("draft_version_id")
        target = self._find_script_version(document, target_id)
        judgement_record = self._find_judgement(document, run.get("last_judgement_id"))
        if not target:
            raise StepError("revision", "ပြင်ဆင်ရန် script မရှိပါ။", "Missing script version for revision.")
        if not judgement_record:
            raise StepError("revision", "ပြင်ဆင်ရန် taste judge အဖြေ မရှိပါ။",
                            "Missing taste judge result for revision.")
        prompt = self._revision_prompt(card, research, str(target.get("text") or ""), judgement_record)
        try:
            result = llm.generate(
                run_id, "script_revision", prompt, grounded=False, json_mode=False,
                job_type="revision", retry_empty=True, timeout_seconds=self.call_timeout,
                max_output_tokens=self.revision_max_output_tokens, thinking_budget=self.thinking_budget,
            )
        except Exception as exc:
            raise StepError("revision", "Script ပြင်ဆင်၍ မရပါ။", sanitize_error(str(exc)),
                            call=self._failure_call("revision", exc)) from exc
        record = self._call_record("revision", result, self.call_timeout)
        run.setdefault("model_calls", []).append(record)
        try:
            version = self._create_script_version(document, run, "revision", result.text,
                                                  route=str(getattr(result, "route", "")),
                                                  model=str(getattr(result, "model", "")))
        except ScriptWriterError as exc:
            raise StepError("revision", "Script ပြင်ဆင်ချက်ကို ဖတ်၍ မရပါ။", sanitize_error(str(exc)),
                            call=record) from exc
        run.setdefault("revision_version_ids", []).append(version["id"])
        run["current_version_id"] = version["id"]
        run["revisions_done"] = len(run["revision_version_ids"])
        self.store.save(document)

    def _stub_steps(self, document: dict[str, Any], run: dict[str, Any], card: dict[str, Any],
                    research: dict[str, Any]) -> None:
        outline = research.get("outline") if isinstance(research.get("outline"), dict) else {}
        while True:
            step = self._next_step(run)
            if not step:
                return
            self._save_progress(document, run, step)
            if step == "draft":
                text = _stub_narration(card, outline, round_no=1, revision_no=0)
                version = self._create_script_version(document, run, "draft", text)
                run["draft_version_id"] = version["id"]
                run["current_version_id"] = version["id"]
                run["draft_chars"] = BAND_MAX
                self.store.save(document)
            elif step == "judge":
                target_id = run.get("current_version_id") or run.get("draft_version_id")
                target = self._find_script_version(document, target_id)
                if not target:
                    raise StepError("judge", "စစ်ဆေးရန် script မရှိပါ။", "Missing script version for taste judge.")
                data = _stub_judgement(len(run.get("revision_version_ids") or []))
                data = apply_length_judgement(data, str(target.get("text") or ""))
                self._store_judgement(document, run, target, data, raw_text="")
            else:
                target = self._find_script_version(document, run.get("current_version_id"))
                if not target or not self._find_judgement(document, run.get("last_judgement_id")):
                    raise StepError("revision", "ပြင်ဆင်ရန် အချက်အလက် မပြည့်စုံပါ။",
                                    "Missing script or taste judge result for stub revision.")
                text = _stub_narration(card, outline, round_no=1,
                                       revision_no=len(run.get("revision_version_ids") or []) + 1)
                version = self._create_script_version(document, run, "revision", text)
                run.setdefault("revision_version_ids", []).append(version["id"])
                run["current_version_id"] = version["id"]
                run["revisions_done"] = len(run["revision_version_ids"])
                self.store.save(document)

    # ---------- prompts ----------

    @staticmethod
    def _draft_prompt(card: dict[str, Any], research: dict[str, Any]) -> str:
        # Feeling-first: write from the viewer's feeling/question on the
        # card. No research pack, no case chronicle. Science serves the
        # feeling; a named case may appear only as a short example.
        return (
            SCRIPT_PROMPT +
            "\n--- FEELING-FIRST DIRECT SCRIPT ---\n"
            "Write ONE complete Burmese narration script from the champion card below.\n"
            "The card gives the viewer's feeling/question, the mechanism, and the changed view. "
            "The whole script serves that feeling: every section must answer a question the viewer "
            "is actually asking about their own body, mind, or life.\n"
            "- Resource material is a menu, not a checklist. However much material is supplied, "
            "choose only the few facts, examples, and details that best serve the viewer's feeling "
            "and the six surprises. Leave the rest unused; leaving material out is success, not "
            "failure. Never include a fact merely because it was supplied.\n"
            "- The opening scene must be something almost every viewer has personally lived "
            "(a boss, senior, teacher, friend or family member singling them out, praising them, "
            "or asking a favour). NEVER open with an exotic event most viewers never had, such as "
            "a secret-society message at midnight. Test: would 9 of 10 viewers say 'that happened "
            "to me'? If not, choose a more ordinary scene.\n"
            "- NEVER turn the script into one person's case record, one study, or one foreign event "
            "told start to finish. A named case/example may take at most a short stretch as an "
            "illustration, then return to the viewer's own life.\n"
            "- At most 3 new technical terms in the whole script, each immediately shown as a plain "
            "everyday image. At most 2-3 easy foreign proper names. If you need more, simplify.\n"
            f"- Total about {TARGET_CHARS:,} Burmese characters (acceptable {BAND_MIN:,}-{BAND_MAX:,}). "
            "Control length by sentences: 110-130 sentences, most 5-10 words, none over about 18. "
            "Expand with concrete everyday scenes and cause-effect steps, never filler or recap.\n"
            "- Build SIX escalating layers, about 20 sentences each (120 total). Every layer must "
            "contain one genuine surprise: something the viewer would not have guessed, ideally "
            "showing the obvious answer is wrong or incomplete. A layer that only repeats the "
            "previous point in new words is forbidden. Each answer must raise a deeper question "
            "the viewer now wants answered. The last layer lands the changed view concretely. "
            "Do not stop early: a script under 110 sentences is incomplete.\n"
            "- Speaking voice — follow these rules exactly:\n" + VOICE_RULES + "\n"
            "- Plain spoken Burmese narration only. No markdown, no JSON.\n"
            "CARD (JSON):\n" + json.dumps(_card_info(card), ensure_ascii=False)
        )

    @staticmethod
    def _judge_prompt(card: dict[str, Any], research: dict[str, Any], draft_text: str) -> str:
        pack = research.get("pack") if isinstance(research.get("pack"), dict) else {}
        outline = research.get("outline") if isinstance(research.get("outline"), dict) else {}
        band = check_length_band(draft_text)
        block = {
            "champion_card": _card_info(card),
            "outline": outline,
            "pack": pack,
            "pack_anchors": _pack_anchors(pack),
            "pack_named_references": _named_references(pack),
            "pack_uncertainties": pack.get("uncertainties") if isinstance(pack.get("uncertainties"), list) else [],
            "forbidden_source_structure": pack.get("forbidden") if isinstance(pack.get("forbidden"), list) else [],
            "target_length": {"target_chars": TARGET_CHARS, "min_chars": BAND_MIN, "max_chars": BAND_MAX},
            "draft": draft_text,
            "draft_char_count": band["char_count"],
            "draft_sentence_count": len([s for s in re.split(r"[။!?]+", draft_text) if s.strip()]),
            "target_sentence_range": [110, 130],
            "filler_particle_counts": {"ဗျ": draft_text.count("ဗျ"), "မဟုတ်လား": draft_text.count("မဟုတ်လား")},
            "target_chars": TARGET_CHARS,
            "acceptable_length_range": [BAND_MIN, BAND_MAX],
            "draft_in_length_band": band["in_band"],
        }
        return (
            "You are the owner's taste judge. Score the draft 0-10 against the taste profile and return a defect list. "
            "Never discard the draft.\n"
            "TASTE PROFILE (verbatim):\n" + TASTE_PROFILE + "\n"
            "SCORING GUIDE:\n" + SCORING_GUIDE + "\n"
            "RULES:\n"
            "- Deduct for a missing named reference ONLY if pack_anchors / the pack provides a named person, year, "
            "institution/place, or what they found. If the pack provides none (anchor fields are \"not in source\"), "
            "do NOT deduct for a missing named reference and do not demand one.\n"
            "- Do NOT deduct for absent humour alone; light humour and occasional slang should be sparse, not forced "
            "into every paragraph.\n"
            "- Deduct for bookish/heavy/dragging sentences, unexplained technical terms, repetition, uncertainty "
            "stated as fact, copied source angle, and facts not supported by pack evidence. Forbidden structure means "
            "copying the source's distinctive angle, example order, or conclusion — NOT following the natural logical "
            "order of the facts (question, mechanism, evidence, deeper mechanism). Never demand reordering a logical "
            "cause-effect chain just to look different from the source.\n"
            "- Return at most 4 defects, ranked by impact: only the defects that most block a score of 7. Merge "
            "related defects into one. Minor polish that would not change the score does not belong in the list. "
            "If filler particles are excessive (see filler_particle_counts; 'ဗျ' over about 12 or repeated "
            "'မဟုတ်လား'), count that as one defect. If draft_sentence_count is under 110, the length fix must "
            "ask for 110-130 sentences by expanding concrete scenes and cause-effect steps, not filler or recap.\n"
            "- You MUST flag a weak hook or slow opening (quote the exact lines), and you MUST flag a total length "
            f"outside {BAND_MIN:,}-{BAND_MAX:,} characters (target about {TARGET_CHARS:,}; the draft is currently "
            f"{band['char_count']:,} characters). If outside the band, add a defect with the exact character count and "
            "a concrete fix.\n"
            "- Judge against the supplied pack anchors, pack uncertainties, forbidden source structure, and target "
            "length. Check the question->answer->deeper-question chain, concrete object/scene for abstract ideas, "
            "cause-effect escalation without repetition, speaking voice against taste rule 4, viewer-inside scenes, and root-cause "
            "reveal + reframe ending.\n"
            "- For every defect give quote (exact quoted line), rule (which taste rule or check failed), and fix "
            "(concrete fix instruction, not a full rewrite).\n"
            "Write human-readable text in Burmese (Myanmar Unicode). Return JSON only, no markdown, with exactly this "
            'shape: {"score":0,"defects":[{"quote":"exact quoted line","rule":"rule or check failed",'
            '"fix":"concrete fix instruction"}],"strengths":["..."],"summary_my":"..."}\n'
            "INPUT (JSON):\n" + json.dumps(block, ensure_ascii=False)
        )

    @staticmethod
    def _revision_prompt(card: dict[str, Any], research: dict[str, Any], draft_text: str,
                         judgement_record: dict[str, Any]) -> str:
        pack = research.get("pack") if isinstance(research.get("pack"), dict) else {}
        judgement_data = (judgement_record.get("data") if isinstance(judgement_record.get("data"), dict)
                          else judgement_record)
        band = check_length_band(draft_text)
        block = {
            "draft": draft_text,
            "judge": judgement_data,
            "score": judgement_record.get("score"),
            "defects": judgement_record.get("defects") or [],
            "strengths": judgement_record.get("strengths") or [],
            "pack": pack,
            "pack_anchors": _pack_anchors(pack),
            "pack_named_references": _named_references(pack),
            "pack_uncertainties": pack.get("uncertainties") if isinstance(pack.get("uncertainties"), list) else [],
            "forbidden_source_structure": pack.get("forbidden") if isinstance(pack.get("forbidden"), list) else [],
            "target_length": {"target_chars": TARGET_CHARS, "min_chars": BAND_MIN, "max_chars": BAND_MAX},
            "draft_char_count": band["char_count"],
            "target_chars": TARGET_CHARS,
            "acceptable_length_range": [BAND_MIN, BAND_MAX],
            "draft_in_length_band": band["in_band"],
        }
        raw_judge_note = (
            "- The taste judge output was not valid JSON. Its raw text is in judge.raw_text; use that raw advice as "
            "guidance and fix the issues it describes.\n"
            if judgement_data.get("parse_failed") else ""
        )
        return (
            SCRIPT_PROMPT +
            "\n--- TASK 017 TASTE REVISION ---\n"
            "TASTE PROFILE (verbatim):\n" + TASTE_PROFILE + "\n"
            "Revise the script below using the taste judge's defect list as targeted advice only.\n"
            "Rules:\n"
            "- Fix every defect, but preserve the listed strengths and keep good lines, style, structure, and "
            "cause-effect chain unchanged wherever they work.\n"
            "- Do not rewrite the whole script from scratch; make targeted edits only. Never auto-regenerate the "
            "draft from scratch.\n"
            f"- The current draft is {band['char_count']:,} characters. The revised script MUST be inside the "
            f"{BAND_MIN:,}-{BAND_MAX:,} character band (about {TARGET_CHARS:,} characters) AND 110-130 sentences, "
            "most of them 5-10 words and none over about 18 words. Never let a revision shrink below the band: "
            "if fixing a defect removes text, replace it with concrete scenes, examples, or cause-effect steps "
            "from the pack. Before finishing, count your sentences; if under 110, expand — never with filler, "
            "recap, or repeated limitations.\n"
            "- Use ONLY pack facts and pack_anchors. Never invent a named reference, person, year, institution, "
            "place, number, study, or finding to raise the score. If a field is \"not in source\", never add or "
            "guess it. Do not add facts absent from the pack evidence.\n"
            "- Pack uncertainties must never be stated as fact. Respect forbidden source structure: never copy the "
            "source's distinctive angle, example order, or conclusion. But following the natural logical order of "
            "the facts is not copying — do not move a layer out of its logical place just to look different, and "
            "never break the cause-effect chain the viewer is following.\n"
            "- Fix bookish, formal, heavy, or dragging sentences so the voice matches taste profile rule 4 "
            "exactly (thinking-aloud connectors, spoken endings, rare ဗျ, no formal ပါတယ်, rhetorical "
            "questions, natural English loanwords, sparse humour). No other reference may colour register, "
            "humour, or particles. Keep short/medium sentences. Keep "
            "technical terms but immediately follow each with a plain everyday image/example. "
            "Show abstract ideas as concrete object/scene; use concrete anchors everywhere the pack provides them.\n"
            + raw_judge_note +
            "- Return narration text only, no markdown or JSON wrapper.\n"
            "INPUT (JSON):\n" + json.dumps(block, ensure_ascii=False)
        )

    # ---------- view / send ----------

    @classmethod
    def _version_summary(cls, version: dict[str, Any], recommended_id: str | None = None) -> dict[str, Any]:
        summary = dict(version)
        if recommended_id is not None:
            summary["recommended"] = version.get("id") == recommended_id
        return summary

    @staticmethod
    def _judgement_summary(judgement: dict[str, Any] | None) -> dict[str, Any] | None:
        if not isinstance(judgement, dict):
            return None
        return dict(judgement)

    def view(self, version_id: str | None = None) -> dict[str, Any]:
        card = self.chosen_card()
        base_estimate = self.estimate("full")
        if not card:
            return {
                "idea_id": None, "chosen": None, "can_run": False, "can_resume": False,
                "resume_step": None, "can_next_round": False, "can_send": False,
                "missing_research": False, "message_my": NO_CHAMPION_MY,
                "research_version_id": None, "research_version_used": None,
                "estimate": base_estimate,
                "estimated_cost_usd": base_estimate.get("estimated_cost_usd", 0.0),
                "actual_cost_usd": 0.0, "total_cost_usd": 0.0,
                "progress": {
                    "state": "idle", "running": False, "step": "", "step_label_my": "",
                    "message_my": NO_CHAMPION_MY, "judge_calls": 0, "max_judge_calls": MAX_JUDGE_CALLS,
                    "revisions_done": 0, "max_revisions": MAX_REVISIONS, "target_score": TARGET_SCORE,
                    "best_score": None, "target_reached": False,
                    "error_my": "", "error_reason_my": "", "error_detail": "", "updated_at": utc_now(),
                },
                "current_run": None, "current_version": None, "selected_version": None,
                "draft": None, "judge": None, "current_judgement": None, "judgements": [],
                "revision": None, "draft_version": None, "revision_version": None,
                "versions": [], "max_rounds": MAX_ROUNDS, "max_revisions": MAX_REVISIONS,
                "rounds_completed": 0, "target_score": TARGET_SCORE, "target_reached": False,
                "target_not_reached": False, "target_note_my": "",
                "best_score": None, "recommended_version_id": None, "recommended_version": None,
                "max_judge_calls": MAX_JUDGE_CALLS,
                "sent_job_id": None, "sent_version_id": None, "sent_run_id": None,
                "sent_research_version_id": None,
                "error_my": "", "error_reason_my": "", "error_detail": "",
            }
        idea_id = self.idea_id(card)
        document = self.store.load(idea_id)
        self.recover_stale(idea_id, document)
        research = self.latest_research(idea_id)
        versions_all = [item for item in document.get("versions", []) if isinstance(item, dict)]
        versions = [item for item in versions_all if item.get("kind") in ("draft", "revision")]
        judgements_all = [item for item in document.get("judgements", []) if isinstance(item, dict)]
        runs = [item for item in document.get("runs", []) if isinstance(item, dict)]
        current_run: dict[str, Any] | None = None
        current_id = document.get("current_run_id")
        if current_id:
            current_run = next((item for item in runs if item.get("id") == current_id), None)
        if current_run is None and runs:
            current_run = runs[-1]
        selected_version = None
        if version_id:
            selected_version = next((item for item in versions_all if item.get("id") == version_id), None)
            if selected_version is None:
                raise FileNotFoundError(version_id)
        progress = document.get("progress") if isinstance(document.get("progress"), dict) else {
            "state": "idle", "running": False, "step": "", "step_label_my": "",
            "message_my": IDLE_MESSAGE_MY, "error_my": "", "error_reason_my": "", "error_detail": "",
            "updated_at": utc_now(),
        }
        missing_research = False  # research optional since feeling-first writing
        if missing_research:
            progress = {
                **progress, "state": "idle", "running": False, "step": "", "step_label_my": "",
                "message_my": MISSING_RESEARCH_MY, "error_my": "", "error_reason_my": "", "error_detail": "",
                "updated_at": utc_now(),
            }
        running = bool(progress.get("running"))
        latest_version = versions[-1] if versions else None
        recommended_version = self._recommended_version(document)
        recommended_id = recommended_version.get("id") if recommended_version else None
        scoped_versions = [v for v in versions if current_run and v.get("run_id") == current_run.get("id")]
        best_score = self._best_score(scoped_versions or versions)
        completed = bool(current_run and current_run.get("status") == "complete")
        target_reached = bool(best_score is not None and best_score >= TARGET_SCORE)
        target_not_reached = bool(completed and not target_reached)
        if target_reached:
            target_note_my = "Target score 7/10 ရပါပြီ။ အမြင့်ဆုံး version ကို အကြံပြုထားပါသည်။"
        elif target_not_reached:
            target_note_my = (
                "Target score 7/10 မရသေးပါ။ ပြင်ဆင်မှု အများဆုံး ၂ ကြိမ် ပြည့်သွားပါပြီ။ "
                "အမြင့်ဆုံး version ကို အကြံပြုထားပါသည်။"
            )
        else:
            target_note_my = ""
        if completed and target_note_my:
            progress = {**progress, "message_my": target_note_my,
                        "best_score": best_score, "target_reached": target_reached,
                        "recommended_version_id": recommended_id}
        current_version = None
        if current_run and current_run.get("current_version_id"):
            current_version = next((item for item in versions
                                    if item.get("id") == current_run.get("current_version_id")), None)
        if current_version is None:
            current_version = latest_version
        draft_version = None
        if current_run and current_run.get("draft_version_id"):
            draft_version = next((item for item in versions
                                  if item.get("id") == current_run.get("draft_version_id")), None)
        if draft_version is None:
            draft_version = next((item for item in reversed(versions) if item.get("kind") == "draft"), None)
        revision_version = None
        if current_run and current_run.get("current_version_id"):
            revision_version = next((item for item in versions
                                     if item.get("id") == current_run.get("current_version_id")
                                     and item.get("kind") == "revision"), None)
        if revision_version is None:
            revision_version = next((item for item in reversed(versions) if item.get("kind") == "revision"), None)
        current_judgement = None
        if current_run:
            current_judgement = self._find_judgement(document, current_run.get("last_judgement_id"))
        if current_judgement is None and judgements_all:
            current_judgement = judgements_all[-1]
        selected_judgement = None
        if selected_version is not None:
            selected_judgement = next(
                (item for item in reversed(judgements_all)
                 if item.get("target_version_id") == selected_version.get("id")), None)
        plan = self.resume_plan(current_run)
        can_resume = bool(plan) and not running and not missing_research
        can_run = bool(not running)
        can_send = bool(not running and versions)
        error_my = str((current_run or {}).get("error_my") or ("" if missing_research else document.get("error_my") or ""))
        error_reason_my = str((current_run or {}).get("error_reason_my") or
                              ("" if missing_research else document.get("error_reason_my") or ""))
        error_detail = str((current_run or {}).get("error_detail") or
                           ("" if missing_research else document.get("error_detail") or ""))
        if missing_research:
            error_my = error_reason_my = error_detail = ""
        research_id = None if missing_research else (
            (current_run or {}).get("research_version_id") or (research or {}).get("id"))
        actual_cost = float((current_run or {}).get("actual_cost_usd") or 0.0)
        total_cost = float((current_run or {}).get("total_cost_usd") or actual_cost)
        complete_rounds = [int(item.get("round") or 1) for item in runs if item.get("status") == "complete"]
        version_summaries = [self._version_summary(item, recommended_id) for item in reversed(versions)]
        judgement_summaries = [self._judgement_summary(item) for item in reversed(judgements_all)]
        return {
            "idea_id": idea_id,
            "chosen": card,
            "can_run": bool(can_run),
            "can_resume": bool(can_resume),
            "resume_step": plan,
            "can_next_round": False,
            "can_send": bool(can_send),
            "missing_research": missing_research,
            "message_my": "",
            "research_version_id": research_id,
            "research_version_used": research_id,
            "estimate": base_estimate,
            "estimated_cost_usd": base_estimate.get("estimated_cost_usd", 0.0),
            "actual_cost_usd": actual_cost,
            "total_cost_usd": total_cost,
            "progress": progress,
            "current_run": current_run,
            "current_version": self._version_summary(current_version, recommended_id) if current_version else None,
            "selected_version": (self._version_summary(selected_version, recommended_id)
                                 if selected_version else None),
            "selected_judgement": self._judgement_summary(selected_judgement),
            "draft": self._version_summary(draft_version, recommended_id) if draft_version else None,
            "judge": self._judgement_summary(current_judgement),
            "current_judgement": self._judgement_summary(current_judgement),
            "judgements": judgement_summaries,
            "revision": self._version_summary(revision_version, recommended_id) if revision_version else None,
            "draft_version": self._version_summary(draft_version, recommended_id) if draft_version else None,
            "revision_version": (self._version_summary(revision_version, recommended_id)
                                 if revision_version else None),
            "versions": version_summaries,
            "max_rounds": MAX_ROUNDS,
            "max_revisions": MAX_REVISIONS,
            "rounds_completed": max(complete_rounds) if complete_rounds else 0,
            "target_score": TARGET_SCORE,
            "target_reached": target_reached,
            "target_not_reached": target_not_reached,
            "target_note_my": target_note_my,
            "best_score": best_score,
            "recommended_version_id": recommended_id,
            "recommended_version": (self._version_summary(recommended_version, recommended_id)
                                    if recommended_version else None),
            "max_judge_calls": MAX_JUDGE_CALLS,
            "sent_job_id": document.get("sent_job_id"),
            "sent_version_id": document.get("sent_version_id"),
            "sent_run_id": document.get("sent_run_id"),
            "sent_research_version_id": document.get("sent_research_version_id"),
            "error_my": error_my,
            "error_reason_my": error_reason_my,
            "error_detail": error_detail,
        }

    def script_for_send(self, version_id: str | None = None) -> dict[str, Any]:
        """Return any saved version for one-click sending, defaulting to the recommended one."""
        card = self.chosen_card()
        if not card:
            raise ScriptStageError(NO_CHAMPION_MY)
        idea_id = self.idea_id(card)
        document = self.store.load(idea_id)
        runs = [item for item in document.get("runs", []) if isinstance(item, dict)]
        version: dict[str, Any] | None = None
        run: dict[str, Any] | None = None
        if version_id is not None:
            version = next((item for item in document.get("versions", [])
                            if isinstance(item, dict) and item.get("id") == version_id), None)
            if not version or not str(version.get("text") or "").strip():
                raise ScriptStageError("ပို့ရန် script version ကို မတွေ့ပါ။")
        else:
            version = self._recommended_version(document)
            if not version or not str(version.get("text") or "").strip():
                raise ScriptStageError("ပို့ရန် script မရှိသေးပါ။")
        run_id = version.get("run_id")
        run = next((item for item in runs
                    if item.get("id") == run_id or item.get("run_id") == run_id), None)
        research_id = (
            version.get("research_version_id")
            or (run or {}).get("research_version_id")
            or document.get("research_version_id")
        )
        return {
            "idea_id": idea_id,
            "run_id": (run or {}).get("id") or version.get("run_id"),
            "version_id": version.get("id"),
            "kind": version.get("kind") or "script",
            "label_my": version.get("label_my") or version.get("kind") or "Script",
            "research_version_id": research_id,
            "score": version.get("score"),
            "text": str(version["text"]),
            "title": _clean(card.get("title_my")) or "ကိုယ်ပိုင်ဇာတ်လမ်း",
        }

    def final_script(self) -> dict[str, Any]:
        return self.script_for_send(None)

    def mark_sent(self, idea_id: str, job_id: str, run_id: str | None = None,
                  version_id: str | None = None, research_version_id: str | None = None) -> None:
        document = self.store.load(idea_id)
        document["sent_job_id"] = job_id
        if version_id is not None:
            document["sent_version_id"] = version_id
        if run_id is not None:
            document["sent_run_id"] = run_id
        if research_version_id is not None:
            document["sent_research_version_id"] = research_version_id
        document["updated_at"] = utc_now()
        runs = [item for item in document.get("runs", []) if isinstance(item, dict)]
        target = None
        if run_id:
            target = next((item for item in runs if item.get("id") == run_id), None)
        if target is None and version_id is not None:
            for run in reversed(runs):
                ids = [run.get("draft_version_id"), run.get("current_version_id"),
                       *(run.get("revision_version_ids") or [])]
                if version_id in ids:
                    target = run
                    break
        if target is None:
            target = next((item for item in reversed(runs)
                           if item.get("status") == "complete"), None)
        if target is not None:
            target["sent_job_id"] = job_id
            if version_id is not None:
                target["sent_version_id"] = version_id
            if research_version_id is not None:
                target["sent_research_version_id"] = research_version_id
        self.store.save(document)
