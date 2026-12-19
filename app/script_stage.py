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

STEPS = ("draft", "critique", "revision")
STEP_LABELS_MY = {
    "draft": "မူကြမ်း ရေး",
    "critique": "စစ်ဆေး",
    "revision": "ပြင်ဆင်",
    "done": "ပြီးပါပြီ",
}
STEP_MESSAGES_MY = {
    "draft": "မူကြမ်း ရေးနေသည်…",
    "critique": "စစ်ဆေးနေသည်…",
    "revision": "ပြင်ဆင်နေသည်…",
}
IDLE_MESSAGE_MY = "အဆင်သင့်ပါ။"
NO_CHAMPION_MY = "Champion မရွေးရသေးပါ။ Champion တစ်ခု အရင်ရွေးပါ။"
MISSING_RESEARCH_MY = (
    "ဒီ idea အတွက် ပြီးမြောက်သော research pack နှင့် outline မရှိသေးပါ။ "
    "Research ကို အရင်လုပ်ပါ။"
)
MAX_ROUNDS = 2
TARGET_CHARS = 11000
BAND_MIN = 9500
BAND_MAX = 12500
SCRIPT_MAX_OUTPUT_TOKENS = 24000
CRITIQUE_MAX_OUTPUT_TOKENS = 24000
STRUCTURED_REASONING_MAX_TOKENS = 8000
DEFAULT_THINKING_BUDGET = 512
SCRIPT_STALE_SECONDS = 10 * 60
ESTIMATE_FALLBACK_USD = 0.15

_PLAN_ASSUMPTIONS: dict[str, tuple[tuple[str, int, int], ...]] = {
    "full": (("draft", 8000, 12000), ("critique", 16000, 4000), ("revision", 20000, 12000)),
    "next_round": (("critique", 16000, 4000), ("revision", 20000, 12000)),
    "draft": (("draft", 8000, 12000), ("critique", 16000, 4000), ("revision", 20000, 12000)),
    "critique": (("critique", 16000, 4000), ("revision", 20000, 12000)),
    "revision": (("revision", 20000, 12000),),
}

CATEGORY_FIELDS = (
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

_ALIASES: dict[str, tuple[str, ...]] = {
    "weak_hook": ("weak_hook", "hook", "opening", "slow_opening", "weak_opening", "hook_issues",
                  "weak_hook_issues", "weak_hooks", "slow_openings"),
    "repetition_drag": ("repetition_drag", "repetition", "drag", "pacing", "repeat", "repetition_issues",
                        "escalation", "non_escalation", "sections_that_repeat",
                        "repetition_or_drag", "repeat_drag"),
    "unsupported_facts": ("unsupported_facts", "unsupported_claims", "facts_not_supported", "unsupported",
                          "evidence_issues", "fact_issues", "unsupported_fact_issues",
                          "facts_not_in_pack", "not_supported_by_pack", "claims_not_supported"),
    "uncertainty_as_fact": ("uncertainty_as_fact", "uncertainties_as_fact", "uncertainty_claims",
                            "uncertainty_issues", "uncertainty", "uncertainty_stated_as_fact",
                            "uncertainties_stated_as_fact"),
    "forbidden_copied": ("forbidden_copied", "forbidden", "forbidden_structure", "copied_structure",
                         "source_copy", "forbidden_issues", "forbidden_copy",
                         "forbidden_structure_copied", "copied_forbidden"),
    "length_problems": ("length_problems", "length", "section_lengths", "length_issues", "lengths",
                        "section_length_problems", "length_problems_per_section"),
    "bookish_phrasing": ("bookish_phrasing", "bookish", "bookish_sentences", "bookish_language",
                         "formal_phrasing", "formal_sentences", "essay_like_phrasing",
                         "bookish_or_formal_phrasing", "stiff_phrasing"),
    "unexplained_terms": ("unexplained_terms", "unexplained_technical_terms", "technical_terms",
                          "technical_jargon", "jargon", "unexplained_jargon", "term_explanations",
                          "missing_term_explanations", "unexplained_concepts"),
    "lack_of_lightness": ("lack_of_lightness", "lightness", "too_heavy", "heavy_tone",
                          "lack_of_humour", "lack_of_humor", "missing_lightness", "no_humour",
                          "no_humor", "humour_and_slang", "humor_and_slang"),
    "missing_named_reference": ("missing_named_reference", "missing_named_references",
                                "missing_reference", "missing_references", "missing_citation",
                                "missing_citations", "unnamed_research", "missing_researcher",
                                "named_references", "missing_source_reference"),
}
_KEY_TO_FIELD = {alias: field for field, aliases in _ALIASES.items() for alias in aliases}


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
        return _clean(_pick(value, "text", "problem", "issue", "summary", "message", "fix", default=""))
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
    """Check the Task 016 length band (9,500-12,500 characters around 11,000)."""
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


def _area_for(raw: Any) -> str:
    key = str(raw or "").strip()
    key = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key)
    key = re.sub(r"[\s\-/]+", "_", key.lower())
    return _KEY_TO_FIELD.get(key, "")


def _normalize_issue(item: Any, default_area: str) -> list[dict[str, str]]:
    if item is None:
        return []
    if isinstance(item, str):
        text = _clean(item)
        return [{"area": default_area, "problem": text, "evidence": "", "fix": ""}] if text else []
    if isinstance(item, list):
        output: list[dict[str, str]] = []
        for sub in item:
            output.extend(_normalize_issue(sub, default_area))
        return output
    if not isinstance(item, dict):
        return []
    for key in ("issues", "problems", "items", "findings", "examples", "details"):
        nested = item.get(key)
        if isinstance(nested, (list, dict)):
            return _normalize_issue(nested, default_area)
    area_raw = _pick(item, "area", "category", "section", "field", "type", default="")
    area = _area_for(area_raw) or default_area
    problem = _pick(item, "problem", "issue", "description", "text", "message", "detail",
                    "finding", "summary", "quote", "line", default="")
    evidence = _pick(item, "evidence", "quote", "quoted_line", "line", "lines", "excerpt",
                     "example", "example_lines", "location", default="")
    fix = _pick(item, "fix", "instruction", "suggestion", "recommendation", "action", "change",
                "how_to_fix", "concrete_fix", "revision_instruction", default="")
    problem_text = _as_text(problem)
    evidence_text = _as_text(evidence)
    fix_text = _as_text(fix)
    if not (problem_text or evidence_text or fix_text):
        return []
    if not problem_text and evidence_text:
        problem_text = evidence_text
    return [{"area": area, "problem": problem_text, "evidence": evidence_text, "fix": fix_text}]


def _issues_from_value(value: Any, default_area: str) -> list[dict[str, str]]:
    if value is None:
        return []
    if isinstance(value, list):
        output: list[dict[str, str]] = []
        for item in value:
            output.extend(_normalize_issue(item, default_area))
        return output
    return _normalize_issue(value, default_area)


def parse_critique(text: Any) -> dict[str, Any]:
    """Parse structured critique JSON tolerantly (fenced, list or alternate keys)."""
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("Critique ဗလာဖြစ်နေပါသည်။")
    data = _extract_json(raw)
    if isinstance(data, list):
        data = {"issues": data}
    if isinstance(data, dict):
        for wrapper in ("critique", "result", "data", "advice", "review", "feedback"):
            value = data.get(wrapper)
            if isinstance(value, (dict, list)):
                data = value
                break
        if isinstance(data, list):
            data = {"issues": data}
    if not isinstance(data, dict):
        raise ValueError("Critique ပုံစံ မမှန်ပါ")

    categorized: dict[str, list[dict[str, str]]] = {field: [] for field in CATEGORY_FIELDS}
    for key, value in data.items():
        field = _area_for(key)
        if field:
            categorized[field].extend(_issues_from_value(value, field))

    standalone: list[dict[str, str]] = []
    for key, value in data.items():
        lowered = re.sub(r"[\s\-]+", "_", str(key).strip().lower())
        if lowered in ("issues", "problems", "findings", "items", "critique_items", "suggestions",
                       "notes", "review_items"):
            standalone.extend(_issues_from_value(value, "general"))

    all_issues: list[dict[str, str]] = []
    seen: set[tuple[str, str, str, str]] = set()

    def add(issue: dict[str, str], include_category: bool) -> None:
        issue = {**issue, "area": _area_for(issue.get("area")) or issue.get("area") or "general"}
        marker = (issue["area"], issue["problem"], issue["evidence"], issue["fix"])
        if marker in seen:
            return
        seen.add(marker)
        all_issues.append(issue)
        if include_category and issue["area"] in categorized:
            if issue not in categorized[issue["area"]]:
                categorized[issue["area"]].append(issue)

    for field in CATEGORY_FIELDS:
        for issue in categorized[field]:
            add(issue, False)
    for issue in standalone:
        add(issue, True)

    fixes_field: list[str] = []
    for key in ("fixes", "fix_instructions", "instructions", "revision_instructions", "actions"):
        if key in data:
            fixes_field.extend(_text_list(data[key]))
    if fixes_field:
        missing = [issue for issue in all_issues if not issue.get("fix")]
        if len(fixes_field) == len(missing):
            for issue, fix in zip(missing, fixes_field):
                issue["fix"] = fix

    fixes: list[str] = []
    for issue in all_issues:
        fix = issue.get("fix")
        if fix and fix not in fixes:
            fixes.append(fix)
    for fix in fixes_field:
        if fix and fix not in fixes:
            fixes.append(fix)

    summary = _as_text(_pick(data, "summary_my", "summary", "overall", "overview", "comment",
                             "general_comment", default=""))
    if not summary:
        problems = [issue["problem"] for issue in all_issues if issue.get("problem")]
        summary = " · ".join(problems[:3]) if problems else "စစ်ဆေးချက် ပြီးပါပြီ။"

    strengths: list[str] = []
    for key in ("strengths", "good", "fine", "ok_areas", "works", "positives", "keep"):
        if key in data:
            for item in _text_list(data[key]):
                if item not in strengths:
                    strengths.append(item)

    result: dict[str, Any] = {
        "summary_my": summary,
        "issues": all_issues,
        "fixes": fixes,
        "strengths": strengths,
        "raw_text": raw,
    }
    for field in CATEGORY_FIELDS:
        result[field] = categorized[field]
    return result


def fallback_critique(raw_text: Any, error: Any) -> dict[str, Any]:
    """Keep unparsable critique text so revision can still proceed."""
    raw = str(raw_text or "")
    return {
        "summary_my": (
            "Critique ကို JSON ပုံစံအဖြစ် ဖတ်၍မရပါ။ မူရင်း critique စာသားကို သိမ်းထားပြီး "
            "ပြင်ဆင်မှုကို ဆက်လုပ်ပါမည်။"
        ),
        "issues": [],
        "fixes": [],
        "strengths": [],
        "weak_hook": [],
        "repetition_drag": [],
        "unsupported_facts": [],
        "uncertainty_as_fact": [],
        "forbidden_copied": [],
        "length_problems": [],
        "bookish_phrasing": [],
        "unexplained_terms": [],
        "lack_of_lightness": [],
        "missing_named_reference": [],
        "raw_text": raw,
        "parse_failed": True,
        "parse_error": sanitize_error(str(error)),
    }


def apply_length_critique(critique_data: dict[str, Any], draft_text: str) -> dict[str, Any]:
    """Flag an out-of-band total length even if the model omitted it."""
    band = check_length_band(draft_text)
    critique_data["draft_char_count"] = band["char_count"]
    critique_data["length_in_band"] = band["in_band"]
    if band["in_band"]:
        return critique_data
    existing = critique_data.get("length_problems")
    existing = existing if isinstance(existing, list) else []

    def already_flagged(item: Any) -> bool:
        if not isinstance(item, dict):
            return False
        text = " ".join(str(item.get(key, "")) for key in ("problem", "evidence", "fix"))
        return (f"{band['char_count']:,}" in text or "9,500" in text or "12,500" in text
                or str(band["char_count"]) in text)

    if not any(already_flagged(item) for item in existing):
        issue = {
            "area": "length_problems",
            "problem": (
                f"စုစုပေါင်း စာလုံးရေ {band['char_count']:,} သည် သတ်မှတ် band "
                f"{band['min_chars']:,}-{band['max_chars']:,} ပြင်ပဖြစ်သည်။"
            ),
            "evidence": f"စုစုပေါင်း စာလုံးရေ {band['char_count']:,}",
            "fix": (
                f"စုစုပေါင်း စာလုံးရေ {TARGET_CHARS:,} ခန့် "
                f"({band['min_chars']:,}-{band['max_chars']:,}) ဖြစ်အောင် ဖြတ်တောက်/ဖြည့်စွက်ပါ။"
            ),
        }
        existing.append(issue)
        critique_data["length_problems"] = existing
        issues = critique_data.get("issues")
        issues = issues if isinstance(issues, list) else []
        issues.append(issue)
        critique_data["issues"] = issues
        fixes = critique_data.get("fixes")
        fixes = fixes if isinstance(fixes, list) else []
        if issue["fix"] not in fixes:
            fixes.append(issue["fix"])
        critique_data["fixes"] = fixes
    return critique_data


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
    """Return only evidence items where the source actually supplied a named detail."""
    references: list[dict[str, str]] = []
    evidence = pack.get("evidence") if isinstance(pack.get("evidence"), list) else []
    for item in evidence:
        if not isinstance(item, dict):
            continue
        fields = {
            key: _clean(item.get(key))
            for key in ("named_people", "year", "institution_or_place", "what_they_found")
        }
        if any(value and value.lower() != NOT_IN_SOURCE for value in fields.values()):
            references.append({"fact": _clean(item.get("fact")), **fields})
    return references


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


def _stub_critique() -> dict[str, Any]:
    issue = {
        "area": "repetition_drag",
        "problem": "အလယ်ပိုင်းတွင် ထပ်ခါတလဲလဲ ရှင်းလင်းချက် အနည်းငယ်ရှိသည်။",
        "evidence": "",
        "fix": "ထပ်နေသော စာကြောင်းများကို ချုံ့ပြီး အသစ်သော ဥပမာတစ်ခု ထည့်ပါ။",
    }
    return {
        "summary_my": "ဖွဲ့စည်းပုံနှင့် အရှည် ကောင်းမွန်ပါသည်။ အချို့နေရာ ထပ်နေမှုကို အနည်းငယ် ချုံ့ရန် လိုပါသည်။",
        "weak_hook": [],
        "repetition_drag": [issue],
        "unsupported_facts": [],
        "uncertainty_as_fact": [],
        "forbidden_copied": [],
        "length_problems": [],
        "fixes": [issue["fix"]],
        "strengths": ["အစပိုင်း hook နှင့် အဆုံးသတ်က ရှင်းလင်းပါသည်။"],
        "issues": [issue],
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

    def estimate(self, plan: str = "full") -> dict[str, Any]:
        plan = plan if plan in _PLAN_ASSUMPTIONS else "full"
        assumptions = _PLAN_ASSUMPTIONS[plan]
        roles = self.config.get("roles") if isinstance(self.config.get("roles"), dict) else {}
        prices = ((self.config.get("openrouter") or {}).get("prices", {})
                  if isinstance(self.config.get("openrouter"), dict) else {})
        base = {
            "plan": plan,
            "model_calls": len(assumptions),
            "roles": {role: roles.get(role) for role, _, _ in assumptions},
            "assumptions": [
                {"role": role, "input_tokens": input_tokens, "output_tokens": output_tokens}
                for role, input_tokens, output_tokens in assumptions
            ],
        }
        if self.config.get("stub_mode", True):
            return {**base, "estimated_cost_usd": 0.0, "mode": "stub"}
        total = 0.0
        for role, input_tokens, output_tokens in assumptions:
            model = roles.get(role)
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
        return bool(run.get("draft_version_id") or run.get("critique_id") or run.get("revision_version_id")
                    or run.get("base_version_id"))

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

    def _find_critique(self, document: dict[str, Any], critique_id: Any) -> dict[str, Any] | None:
        if not critique_id:
            return None
        for critique in document.get("critiques", []):
            if isinstance(critique, dict) and critique.get("id") == critique_id:
                return critique
        return None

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
        if not isinstance(run, dict):
            document["error_my"] = ""
            document["error_reason_my"] = ""
            document["error_detail"] = ""
            document["progress"] = {
                **progress, "running": False, "state": "stale", "error_my": "", "error_reason_my": "",
                "error_detail": "", "message_my": "အရင် script run ပြတ်တောက်သွားပါသည်။ ပြန်စနိုင်ပါပြီ။",
                "updated_at": utc_now(),
            }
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
        document["progress"] = {
            **progress, "running": False, "state": "stale", "error_my": "", "error_reason_my": "",
            "error_detail": "", "message_my": "အရင် script run ပြတ်တောက်သွားပါသည်။ ပြန်စနိုင်ပါပြီ။",
            "updated_at": utc_now(),
        }
        document["updated_at"] = utc_now()
        self.store.save(document)
        return True

    # ---------- lifecycle ----------

    def _begin_document_common(self, document: dict[str, Any], idea_id: str, card: dict[str, Any],
                               research: dict[str, Any], progress: dict[str, Any]) -> None:
        document.setdefault("idea_id", idea_id)
        document.setdefault("created_at", utc_now())
        document.setdefault("versions", [])
        document.setdefault("critiques", [])
        document.setdefault("runs", [])
        document["champion"] = card
        document["research_version_id"] = research.get("id")
        document["updated_at"] = utc_now()
        document["error_my"] = ""
        document["error_reason_my"] = ""
        document["error_detail"] = ""
        document["progress"] = {
            "state": "running", "running": True, "run_id": progress.get("run_id"),
            "version_id": progress.get("run_id"), "round": progress.get("round", 1),
            "step": progress.get("step"), "step_label_my": STEP_LABELS_MY.get(progress.get("step"), ""),
            "message_my": progress.get("message_my") or STEP_MESSAGES_MY.get(progress.get("step"), ""),
            "error_my": "", "error_reason_my": "", "error_detail": "",
            "updated_at": utc_now(), **{k: v for k, v in progress.items()
                                        if k not in ("step", "message_my", "run_id", "round")},
        }

    def _new_run(self, document: dict[str, Any], idea_id: str, run_id: str, *, round_no: int,
                 research_id: str, prior_cost: float, estimate_plan: str, **extra: Any) -> dict[str, Any]:
        run = {
            "id": run_id,
            "run_id": run_id,
            "seq": len(document.get("runs", [])) + 1,
            "round": round_no,
            "created_at": utc_now(),
            "finished_at": None,
            "status": "running",
            "failed_step": None,
            "mode": "stub" if self.config.get("stub_mode", True) else "live",
            "resumed_from": None,
            "resume_from": "full",
            "based_on_run_id": None,
            "research_version_id": research_id,
            "base_version_id": None,
            "draft_version_id": None,
            "critique_id": None,
            "critique_target_version_id": None,
            "revision_version_id": None,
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
            research = self.latest_research(idea_id)
            if not research:
                raise ScriptStageError(MISSING_RESEARCH_MY)
            runs = document.get("runs") if isinstance(document.get("runs"), list) else []
            latest = runs[-1] if runs and isinstance(runs[-1], dict) else None
            if latest and latest.get("status") == "complete":
                if int(latest.get("round") or 1) < MAX_ROUNDS:
                    raise ScriptStageError(
                        "Script ရှိပြီးသားဖြစ်ပါသည်။ 'နောက်တစ်ကြိမ် စစ်ဆေးပြင်ဆင်မယ်' ကို နှိပ်ပါ။"
                    )
                raise ScriptStageError("စစ်ဆေးပြင်ဆင်မှု အများဆုံး ၂ ကြိမ် ပြည့်သွားပါပြီ။")
            if latest and latest.get("status") in ("running", "partial", "failed"):
                if self.resume_plan(latest):
                    raise ScriptStageError("မပြီးသေးသော script run ရှိပါသည်။ 'ပြန်စမယ်' ကို နှိပ်ပါ။")
                raise ScriptStageError("မပြီးဆုံးသေးသော script run ရှိပါသည်။ ပြီးအောင်စောင့်ပါ။")
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
            run_id = f"script:{idea_id}:{stamp}"
            run = self._new_run(document, idea_id, run_id, round_no=1, research_id=str(research.get("id")),
                                prior_cost=self._prior_cost(runs), estimate_plan="full")
            document["current_run_id"] = run_id
            self._begin_document_common(document, idea_id, card, research, {
                "run_id": run_id, "round": 1, "step": "draft", "message_my": STEP_MESSAGES_MY["draft"],
            })
            self.store.save(document)
        return idea_id, run_id

    def run(self) -> dict[str, Any]:
        idea_id, run_id = self.begin()
        self.execute(idea_id, run_id)
        return self.view()

    @staticmethod
    def _next_step(run: dict[str, Any]) -> str | None:
        round_no = int(run.get("round") or 1)
        if round_no >= 2:
            if not run.get("critique_id"):
                return "critique"
            if not run.get("revision_version_id"):
                return "revision"
            return None
        if not run.get("draft_version_id"):
            return "draft"
        if not run.get("critique_id"):
            return "critique"
        if not run.get("revision_version_id"):
            return "revision"
        return None

    @staticmethod
    def resume_plan(run: dict[str, Any] | None) -> str | None:
        """Return the step a failed/partial run can resume from, if any."""
        if not isinstance(run, dict) or run.get("status") == "complete":
            return None
        plan = ScriptStageService._next_step(run)
        if plan is None:
            return None
        if int(run.get("round") or 1) >= 2:
            if not run.get("base_version_id"):
                return None
            if plan == "critique" and not run.get("base_version_id"):
                return None
        else:
            if plan == "critique" and not run.get("draft_version_id"):
                return None
            if plan == "revision" and not (run.get("draft_version_id") and run.get("critique_id")):
                return None
        return plan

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
                raise ScriptStageError(MISSING_RESEARCH_MY)
            if plan in ("critique", "revision"):
                target_id = (source.get("base_version_id") if int(source.get("round") or 1) >= 2
                             else source.get("draft_version_id"))
                if not self._find_script_version(document, target_id):
                    raise ScriptStageError("ပြန်အသုံးပြုမည့် script version ကို မတွေ့ပါ။")
            if plan == "revision" and not self._find_critique(document, source.get("critique_id")):
                raise ScriptStageError("ပြန်အသုံးပြုမည့် critique ကို မတွေ့ပါ။")
            runs = document.get("runs") if isinstance(document.get("runs"), list) else []
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
            new_id = f"script:{idea_id}:{stamp}"
            round_no = int(source.get("round") or 1)
            run = self._new_run(
                document, idea_id, new_id, round_no=round_no,
                research_id=str(source.get("research_version_id") or research.get("id")),
                prior_cost=self._prior_cost(runs), estimate_plan=plan,
                resumed_from=source.get("id"), resume_from=plan,
                based_on_run_id=source.get("based_on_run_id"),
                base_version_id=source.get("base_version_id"),
                draft_version_id=source.get("draft_version_id"),
                critique_id=source.get("critique_id"),
                critique_target_version_id=source.get("critique_target_version_id"),
                revision_version_id=source.get("revision_version_id"),
            )
            document["current_run_id"] = new_id
            self._begin_document_common(document, idea_id, card, research, {
                "run_id": new_id, "round": round_no, "step": plan,
                "message_my": f"{STEP_MESSAGES_MY.get(plan, 'ပြန်လုပ်နေသည်…')}",
            })
            self.store.save(document)
        return idea_id, new_id

    def resume(self, run_id: str | None = None) -> dict[str, Any]:
        idea_id, new_run_id = self.begin_resume(run_id)
        self.execute(idea_id, new_run_id)
        return self.view()

    def begin_next_round(self) -> tuple[str, str]:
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
            runs = [item for item in document.get("runs", []) if isinstance(item, dict)]
            if not runs:
                raise ScriptStageError("ပြီးဆုံးသော script မရှိသေးပါ။")
            latest = runs[-1]
            if latest.get("status") != "complete":
                raise ScriptStageError("လက်ရှိ run မပြီးသေးပါ။ ပြီးအောင်စောင့်ပါ သို့မဟုတ် resume ကို နှိပ်ပါ။")
            if int(latest.get("round") or 1) >= MAX_ROUNDS or any(int(r.get("round") or 1) >= MAX_ROUNDS for r in runs):
                raise ScriptStageError("စစ်ဆေးပြင်ဆင်မှု အများဆုံး ၂ ကြိမ် ပြည့်သွားပါပြီ။")
            base_id = latest.get("revision_version_id") or latest.get("draft_version_id")
            if not self._find_script_version(document, base_id):
                raise ScriptStageError("နောက်တစ်ကြိမ် စစ်ဆေးရန် script version မရှိပါ။")
            research = (self._research_version(idea_id, latest.get("research_version_id"))
                        or self.latest_research(idea_id))
            if not research:
                raise ScriptStageError(MISSING_RESEARCH_MY)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
            new_id = f"script:{idea_id}:{stamp}"
            run = self._new_run(
                document, idea_id, new_id, round_no=2,
                research_id=str(latest.get("research_version_id") or research.get("id")),
                prior_cost=self._prior_cost(runs), estimate_plan="next_round",
                based_on_run_id=latest.get("id"), base_version_id=base_id,
            )
            document["current_run_id"] = new_id
            self._begin_document_common(document, idea_id, card, research, {
                "run_id": new_id, "round": 2, "step": "critique", "message_my": STEP_MESSAGES_MY["critique"],
            })
            self.store.save(document)
        return idea_id, new_id

    def next_round(self) -> dict[str, Any]:
        idea_id, run_id = self.begin_next_round()
        self.execute(idea_id, run_id)
        return self.view()

    # ---------- execution ----------

    def _save_progress(self, document: dict[str, Any], run: dict[str, Any], step: str,
                       message: str | None = None) -> None:
        document["progress"] = {
            **document.get("progress", {}), "running": True, "state": "running",
            "run_id": run["id"], "version_id": run["id"], "round": run.get("round", 1),
            "step": step, "step_label_my": STEP_LABELS_MY.get(step, step),
            "message_my": message or STEP_MESSAGES_MY.get(step, ""),
            "error_my": "", "error_reason_my": "", "error_detail": "",
            "updated_at": utc_now(),
        }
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
                step = self._next_step(run) or "draft"
                raise StepError(step, MISSING_RESEARCH_MY, "Missing complete research version for script run.")
            if self.config.get("stub_mode", True):
                self._stub_steps(document, run, card, research)
            else:
                self._live_steps(document, run, card, research)
            run["status"] = "complete"
            run["finished_at"] = utc_now()
            run["failed_step"] = None
            run["error_my"] = ""
            run["error_reason_my"] = ""
            run["error_detail"] = ""
            document["error_my"] = ""
            document["error_reason_my"] = ""
            document["error_detail"] = ""
            document["progress"] = {
                **document.get("progress", {}), "running": False, "state": "complete",
                "run_id": run["id"], "version_id": run["id"], "round": run.get("round", 1),
                "step": "done", "step_label_my": STEP_LABELS_MY["done"],
                "error_my": "", "error_reason_my": "", "error_detail": "",
                "message_my": "ပြီးပါပြီ။ Script မူကြမ်းနှင့် ပြင်ဆင်ပြီးသား script ကို ဖတ်နိုင်ပါပြီ။",
                "updated_at": utc_now(),
            }
            self.store.save(document)
        except StepError as exc:
            record = failure_record(exc.step, exc.message_my, detail=exc.detail, reason_my=exc.reason_my,
                                    call=exc.call)
            run["failed_step"] = exc.step
            run["error_my"] = exc.message_my
            run["error_reason_my"] = record["reason_my"]
            run["error_detail"] = record["detail"]
            run.setdefault("failures", []).append(record)
            if exc.call:
                run.setdefault("failed_calls", []).append(exc.call)
            run["status"] = "partial" if self._has_content(run) else "failed"
            run["finished_at"] = utc_now()
            document["error_my"] = exc.message_my
            document["error_reason_my"] = record["reason_my"]
            document["error_detail"] = record["detail"]
            document["progress"] = {
                **document.get("progress", {}), "state": run["status"], "running": False,
                "run_id": run["id"], "version_id": run["id"], "round": run.get("round", 1),
                "step": exc.step, "step_label_my": STEP_LABELS_MY.get(exc.step, exc.step),
                "message_my": exc.message_my, "error_my": exc.message_my,
                "error_reason_my": record["reason_my"], "error_detail": record["detail"],
                "updated_at": utc_now(),
            }
            self.store.save(document)
        except Exception as exc:
            step = self._next_step(run) or str((document.get("progress") or {}).get("step") or "draft")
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
            document["error_my"] = message
            document["error_reason_my"] = record["reason_my"]
            document["error_detail"] = record["detail"]
            document["progress"] = {
                **document.get("progress", {}), "state": run["status"], "running": False,
                "run_id": run["id"], "version_id": run["id"], "round": run.get("round", 1),
                "step": step, "step_label_my": STEP_LABELS_MY.get(step, step),
                "message_my": message, "error_my": message,
                "error_reason_my": record["reason_my"], "error_detail": record["detail"],
                "updated_at": utc_now(),
            }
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
        versions = [item for item in document.get("versions", [])
                    if isinstance(item, dict) and item.get("kind") in ("draft", "revision")]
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
        }
        document.setdefault("versions", []).append(version)
        document["current_version_id"] = version["id"]
        document["updated_at"] = utc_now()
        return version

    @staticmethod
    def _target_version_id(run: dict[str, Any]) -> Any:
        if int(run.get("round") or 1) >= 2:
            return run.get("base_version_id")
        return run.get("draft_version_id")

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
            elif step == "critique":
                self._critique_step(document, run, card, research, llm, run_id)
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
        self.store.save(document)

    def _critique_step(self, document: dict[str, Any], run: dict[str, Any], card: dict[str, Any],
                       research: dict[str, Any], llm: LLM, run_id: str) -> None:
        target_id = self._target_version_id(run)
        target = self._find_script_version(document, target_id)
        if not target:
            raise StepError("critique", "စစ်ဆေးရန် script မရှိပါ။", "Missing script version for critique.")
        prompt = self._critique_prompt(card, research, str(target.get("text") or ""))
        try:
            result = llm.generate(
                run_id, "script_critique", prompt, grounded=False, json_mode=True,
                job_type="critique", retry_empty=True, timeout_seconds=self.call_timeout,
                max_output_tokens=self.critique_max_output_tokens,
                reasoning_max_tokens=self.reasoning_max_tokens,
            )
        except Exception as exc:
            raise StepError("critique", "Script စစ်ဆေး၍ မရပါ။", sanitize_error(str(exc)),
                            call=self._failure_call("critique", exc)) from exc
        record = self._call_record("critique", result, self.call_timeout)
        run.setdefault("model_calls", []).append(record)
        try:
            critique_data = parse_critique(result.text)
        except Exception as exc:
            # Unparsable critique is still advice: keep the raw text and let
            # revision proceed instead of failing or discarding the draft.
            critique_data = fallback_critique(result.text, exc)
            run.setdefault("warnings", []).append(
                "Critique ကို JSON အဖြစ် ဖတ်၍မရပါ။ မူရင်း critique စာသားကို သိမ်းထားပြီး revision ဆက်လုပ်ခဲ့သည်။"
            )
        critique_data = apply_length_critique(critique_data, str(target.get("text") or ""))
        critique_record = {
            "id": f"critique-{run['id']}",
            "created_at": utc_now(),
            "round": int(run.get("round") or 1),
            "run_id": run.get("run_id"),
            "target_version_id": target_id,
            "target_char_count": target.get("char_count", len(str(target.get("text") or ""))),
            "summary_my": critique_data["summary_my"],
            "data": critique_data,
            "raw_text": critique_data.get("raw_text", str(result.text or "")),
            "parse_failed": bool(critique_data.get("parse_failed")),
        }
        document.setdefault("critiques", []).append(critique_record)
        run["critique_id"] = critique_record["id"]
        run["critique_target_version_id"] = target_id
        self.store.save(document)

    def _revision_step(self, document: dict[str, Any], run: dict[str, Any], card: dict[str, Any],
                       research: dict[str, Any], llm: LLM, run_id: str) -> None:
        target_id = self._target_version_id(run)
        target = self._find_script_version(document, target_id)
        critique_record = self._find_critique(document, run.get("critique_id"))
        if not target:
            raise StepError("revision", "ပြင်ဆင်ရန် script မရှိပါ။", "Missing draft script for revision.")
        if not critique_record:
            raise StepError("revision", "ပြင်ဆင်ရန် critique မရှိပါ။", "Missing critique for revision.")
        prompt = self._revision_prompt(card, research, str(target.get("text") or ""), critique_record)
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
        run["revision_version_id"] = version["id"]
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
                text = _stub_narration(card, outline, round_no=int(run.get("round") or 1),
                                       revision_no=0)
                version = self._create_script_version(document, run, "draft", text)
                run["draft_version_id"] = version["id"]
            elif step == "critique":
                target_id = self._target_version_id(run)
                target = self._find_script_version(document, target_id)
                if not target:
                    raise StepError("critique", "စစ်ဆေးရန် script မရှိပါ။", "Missing script version for critique.")
                critique_data = _stub_critique()
                critique_record = {
                    "id": f"critique-{run['id']}",
                    "created_at": utc_now(),
                    "round": int(run.get("round") or 1),
                    "run_id": run.get("run_id"),
                    "target_version_id": target_id,
                    "target_char_count": target.get("char_count", len(str(target.get("text") or ""))),
                    "summary_my": critique_data["summary_my"],
                    "data": critique_data,
                    "raw_text": "",
                }
                document.setdefault("critiques", []).append(critique_record)
                run["critique_id"] = critique_record["id"]
                run["critique_target_version_id"] = target_id
            else:
                target = self._find_script_version(document, self._target_version_id(run))
                if not target or not self._find_critique(document, run.get("critique_id")):
                    raise StepError("revision", "ပြင်ဆင်ရန် အချက်အလက် မပြည့်စုံပါ။",
                                    "Missing draft or critique for stub revision.")
                text = _stub_narration(card, outline, round_no=int(run.get("round") or 1),
                                       revision_no=self._next_version_number(document))
                version = self._create_script_version(document, run, "revision", text)
                run["revision_version_id"] = version["id"]
            self.store.save(document)

    # ---------- prompts ----------

    @staticmethod
    def _draft_prompt(card: dict[str, Any], research: dict[str, Any]) -> str:
        pack = research.get("pack") if isinstance(research.get("pack"), dict) else {}
        outline = research.get("outline") if isinstance(research.get("outline"), dict) else {}
        block = {
            "champion_card": _card_info(card), "outline": outline, "pack": pack,
            "pack_named_references": _named_references(pack),
        }
        return (
            SCRIPT_PROMPT +
            "\n--- TASK 016 DRAFT ---\n"
            "Write ONE complete Burmese narration script for this idea using the outline and research pack below.\n"
            "Rules for this draft, in addition to the style rules above:\n"
            f"- Follow the outline's sections, turns, and target lengths. Total about {TARGET_CHARS:,} Burmese characters "
            f"(acceptable range {BAND_MIN:,} to {BAND_MAX:,} characters).\n"
            "- Use ONLY facts in the pack evidence. Never invent numbers, dates, names, events, studies, or quotes.\n"
            "- Use the pack's named references where it provides them: when an evidence item has named_people, year, "
            "institution_or_place, or what_they_found other than \"not in source\", name that person, institution and "
            "year and say what they found in the narration. If a field is \"not in source\", do not add or guess it.\n"
            "- Claims listed under uncertainties must NOT be stated as fact. Where a number conflicts, use the sourced "
            "range from the pack evidence or say it is uncertain.\n"
            "- Respect the forbidden list: build our own story, angle, and example order; never copy the source's "
            "structure.\n"
            "- The hook must put the viewer inside a concrete scene in the first 30 seconds. Ask the big question within "
            "the first minute.\n"
            "- Include the outlined mid-turn and ending takeaway as outlined. No moral lecture and no CTA.\n"
            "- Write natural spoken Burmese like telling a friend in a tea shop, with light humour and occasional slang "
            "in the TBH Labs style, used sparsely and only where it fits, never forced into every paragraph. Avoid "
            "bookish or formal phrasing; if a sentence sounds like an essay, say it shorter and more plainly.\n"
            "- Explain every technical term in plain Burmese with an everyday example the viewer can picture. Do not "
            "leave a term unexplained and do not define it like a dictionary.\n"
            "- Plain spoken Burmese narration, second person where natural. Return narration text only, no markdown or "
            "JSON wrapper.\n"
            "INPUT (JSON):\n" + json.dumps(block, ensure_ascii=False)
        )

    @staticmethod
    def _critique_prompt(card: dict[str, Any], research: dict[str, Any], draft_text: str) -> str:
        pack = research.get("pack") if isinstance(research.get("pack"), dict) else {}
        outline = research.get("outline") if isinstance(research.get("outline"), dict) else {}
        band = check_length_band(draft_text)
        block = {
            "champion_card": _card_info(card), "outline": outline, "pack": pack, "draft": draft_text,
            "pack_named_references": _named_references(pack),
            "draft_char_count": band["char_count"],
            "target_chars": TARGET_CHARS,
            "acceptable_length_range": [BAND_MIN, BAND_MAX],
            "draft_in_length_band": band["in_band"],
        }
        return (
            "You are a script editor giving structured advice for revision, NOT a pass/fail gate. Never discard the draft.\n"
            "Read the draft, the research pack, and the outline. Check only these areas:\n"
            "- weak_hook: weak hook or slow opening (with the exact lines)\n"
            "- repetition_drag: sections that repeat, drag, or do not escalate\n"
            "- unsupported_facts: facts not supported by pack evidence (quote the line)\n"
            "- uncertainty_as_fact: uncertainty claims stated as fact\n"
            "- forbidden_copied: forbidden structure or angle copied\n"
            f"- length_problems: length problems per section against the outline's target_chars, AND the total draft "
            f"length against the {BAND_MIN:,}-{BAND_MAX:,} character band (the draft is currently "
            f"{band['char_count']:,} characters). If the total is outside that band, you MUST add a length_problems "
            "issue with the exact character count and a concrete fix instruction.\n"
            "- bookish_phrasing: bookish or formal sentences that would not be said aloud in a tea shop (quote the exact "
            "sentence)\n"
            "- unexplained_terms: technical terms left unexplained or without a plain everyday example (quote the term)\n"
            "- lack_of_lightness: stretches that feel too heavy or lecture-like, with no light humour and no natural "
            "slang. Light humour and occasional slang like TBH Labs should be sparse, not forced into every paragraph, "
            "so flag only where lightness is genuinely missing.\n"
            "- missing_named_reference: flag ONLY when pack_named_references lists a named reference (named person, "
            "year, institution/place, or what they found; never a \"not in source\" field) that the draft omitted. If "
            "pack_named_references is empty, or the draft already uses the provided reference, return an empty list "
            "and do not demand any named reference.\n"
            "For every issue give a concrete fix instruction (what to change, not a full rewrite). If an area is fine, "
            "return an empty list for it and briefly say so in strengths.\n"
            "Write human-readable text in Burmese (Myanmar Unicode). Return JSON only, no markdown, with exactly this shape:\n"
            '{"summary_my":"...","weak_hook":[{"problem":"...","evidence":"exact quoted line","fix":"..."}],'
            '"repetition_drag":[{"problem":"...","evidence":"...","fix":"..."}],'
            '"unsupported_facts":[{"problem":"...","evidence":"exact quoted line","fix":"..."}],'
            '"uncertainty_as_fact":[{"problem":"...","evidence":"...","fix":"..."}],'
            '"forbidden_copied":[{"problem":"...","evidence":"...","fix":"..."}],'
            '"length_problems":[{"problem":"...","evidence":"...","fix":"..."}],'
            '"bookish_phrasing":[{"problem":"...","evidence":"exact quoted line","fix":"..."}],'
            '"unexplained_terms":[{"problem":"...","evidence":"exact quoted term","fix":"..."}],'
            '"lack_of_lightness":[{"problem":"...","evidence":"...","fix":"..."}],'
            '"missing_named_reference":[{"problem":"...","evidence":"...","fix":"..."}],'
            '"strengths":["..."]}\n'
            "INPUT (JSON):\n" + json.dumps(block, ensure_ascii=False)
        )

    @staticmethod
    def _revision_prompt(card: dict[str, Any], research: dict[str, Any], draft_text: str,
                         critique_record: dict[str, Any]) -> str:
        pack = research.get("pack") if isinstance(research.get("pack"), dict) else {}
        critique_data = (critique_record.get("data") if isinstance(critique_record.get("data"), dict)
                         else critique_record)
        band = check_length_band(draft_text)
        block = {
            "draft": draft_text, "critique": critique_data, "pack": pack,
            "pack_named_references": _named_references(pack),
            "draft_char_count": band["char_count"],
            "target_chars": TARGET_CHARS,
            "acceptable_length_range": [BAND_MIN, BAND_MAX],
            "draft_in_length_band": band["in_band"],
        }
        raw_critique_note = (
            "- The critique was not valid JSON. Its raw text is in critique.raw_text; use that raw critique "
            "as advice and fix the issues it describes.\n"
            if critique_data.get("parse_failed") else ""
        )
        return (
            SCRIPT_PROMPT +
            "\n--- TASK 016 TARGETED REVISION ---\n"
            "Revise the draft script below using the critique as targeted advice only.\n"
            "Rules:\n"
            "- Fix every critiqued issue, but keep everything else unchanged: same style rules from above, same "
            "structure, and keep good lines and style unchanged.\n"
            "- Do not rewrite the whole script from scratch; make targeted edits only.\n"
            f"- The current draft is {band['char_count']:,} characters. "
            f"The revised script MUST be inside the {BAND_MIN:,}-{BAND_MAX:,} character band "
            f"(about {TARGET_CHARS:,} characters). If the draft is outside the band or the critique flags a length "
            "problem, fix the length; otherwise keep the same length band.\n"
            "- Do not add facts that are not in the pack evidence. Claims listed under uncertainties must stay uncertain. "
            "Respect the forbidden list.\n"
            "- Use the pack's named references where it provides them: when pack_named_references has a person, year, "
            "institution/place, or finding, name it in the narration. If a field is \"not in source\", never add or "
            "guess a name, year, institution, place, or finding.\n"
            "- Fix any bookish or formal wording, unexplained technical terms, or missing lightness flagged in the "
            "critique: use natural spoken Burmese with light humour and occasional slang in the TBH Labs style, kept "
            "sparse and not forced into every paragraph, and explain technical terms with a plain everyday example.\n"
            + raw_critique_note +
            "- Return narration text only, no markdown or JSON wrapper.\n"
            "INPUT (JSON):\n" + json.dumps(block, ensure_ascii=False)
        )

    # ---------- view / send ----------

    @staticmethod
    def _version_summary(version: dict[str, Any]) -> dict[str, Any]:
        return dict(version)

    @staticmethod
    def _critique_summary(critique: dict[str, Any] | None) -> dict[str, Any] | None:
        if not isinstance(critique, dict):
            return None
        return dict(critique)

    def view(self, version_id: str | None = None) -> dict[str, Any]:
        card = self.chosen_card()
        base_estimate = self.estimate("full")
        next_estimate = self.estimate("next_round")
        if not card:
            return {
                "idea_id": None, "chosen": None, "can_run": False, "can_resume": False,
                "resume_step": None, "can_next_round": False, "can_send": False,
                "missing_research": False, "message_my": NO_CHAMPION_MY,
                "research_version_id": None, "research_version_used": None,
                "estimate": base_estimate, "next_round_estimate": next_estimate,
                "estimated_cost_usd": base_estimate.get("estimated_cost_usd", 0.0),
                "actual_cost_usd": 0.0, "total_cost_usd": 0.0,
                "progress": {"state": "idle", "running": False, "step": "", "step_label_my": "",
                             "message_my": NO_CHAMPION_MY, "error_my": "", "error_reason_my": "",
                             "error_detail": "", "updated_at": utc_now()},
                "current_run": None, "current_version": None, "selected_version": None,
                "draft": None, "critique": None, "revision": None,
                "draft_version": None, "revision_version": None,
                "versions": [], "critiques": [], "max_rounds": MAX_ROUNDS, "rounds_completed": 0,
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
        critiques_all = [item for item in document.get("critiques", []) if isinstance(item, dict)]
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
        missing_research = research is None
        if missing_research:
            progress = {
                **progress, "state": "idle", "running": False, "step": "", "step_label_my": "",
                "message_my": MISSING_RESEARCH_MY, "error_my": "", "error_reason_my": "", "error_detail": "",
                "updated_at": utc_now(),
            }
        running = bool(progress.get("running"))
        latest_version = versions[-1] if versions else None
        current_version = None
        if current_run and current_run.get("revision_version_id"):
            current_version = next((item for item in versions
                                    if item.get("id") == current_run.get("revision_version_id")), None)
        if current_version is None:
            current_version = latest_version
        draft_version = None
        if current_run and current_run.get("draft_version_id"):
            draft_version = next((item for item in versions
                                  if item.get("id") == current_run.get("draft_version_id")), None)
        if draft_version is None:
            draft_version = next((item for item in reversed(versions) if item.get("kind") == "draft"), None)
        revision_version = None
        if current_run and current_run.get("revision_version_id"):
            revision_version = next((item for item in versions
                                     if item.get("id") == current_run.get("revision_version_id")), None)
        if revision_version is None:
            revision_version = next((item for item in reversed(versions) if item.get("kind") == "revision"), None)
        critique_record = None
        if current_run:
            critique_record = self._find_critique(document, current_run.get("critique_id"))
        if critique_record is None and critiques_all:
            critique_record = critiques_all[-1]
        plan = self.resume_plan(current_run)
        can_resume = bool(plan) and not running and not missing_research
        latest_complete = current_run is not None and current_run.get("status") == "complete"
        complete_rounds = [int(item.get("round") or 1) for item in runs if item.get("status") == "complete"]
        rounds_completed = max(complete_rounds) if complete_rounds else 0
        has_round_two = any(int(item.get("round") or 1) >= 2 for item in runs)
        can_next_round = (not running and not missing_research and latest_complete
                          and int(current_run.get("round") or 1) < MAX_ROUNDS and not has_round_two)
        can_run = (not running and not missing_research and not runs)
        sendable_run = next((item for item in reversed(runs)
                             if item.get("status") == "complete" and item.get("revision_version_id")), None)
        can_send = bool(not running and not missing_research and sendable_run
                        and self._find_script_version(document, sendable_run.get("revision_version_id")))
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
        return {
            "idea_id": idea_id,
            "chosen": card,
            "can_run": bool(can_run),
            "can_resume": bool(can_resume),
            "resume_step": plan,
            "can_next_round": bool(can_next_round),
            "can_send": bool(can_send),
            "missing_research": missing_research,
            "message_my": MISSING_RESEARCH_MY if missing_research else "",
            "research_version_id": research_id,
            "research_version_used": research_id,
            "estimate": base_estimate,
            "next_round_estimate": next_estimate,
            "estimated_cost_usd": base_estimate.get("estimated_cost_usd", 0.0),
            "actual_cost_usd": actual_cost,
            "total_cost_usd": total_cost,
            "progress": progress,
            "current_run": current_run,
            "current_version": current_version,
            "selected_version": selected_version,
            "draft": draft_version,
            "critique": self._critique_summary(critique_record),
            "revision": revision_version,
            "draft_version": draft_version,
            "revision_version": revision_version,
            "versions": [self._version_summary(item) for item in reversed(versions)],
            "critiques": [self._critique_summary(item) for item in reversed(critiques_all)],
            "max_rounds": MAX_ROUNDS,
            "rounds_completed": rounds_completed,
            "sent_job_id": document.get("sent_job_id"),
            "sent_version_id": document.get("sent_version_id"),
            "sent_run_id": document.get("sent_run_id"),
            "sent_research_version_id": document.get("sent_research_version_id"),
            "error_my": error_my,
            "error_reason_my": error_reason_my,
            "error_detail": error_detail,
        }

    def script_for_send(self, version_id: str | None = None) -> dict[str, Any]:
        """Return any saved version for one-click sending, or the final revision by default."""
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
            run_id = version.get("run_id")
            run = next((item for item in runs
                        if item.get("id") == run_id or item.get("run_id") == run_id), None)
        else:
            for candidate_run in reversed(runs):
                if candidate_run.get("status") != "complete" or not candidate_run.get("revision_version_id"):
                    continue
                candidate_version = self._find_script_version(document, candidate_run.get("revision_version_id"))
                if candidate_version and str(candidate_version.get("text") or "").strip():
                    version = candidate_version
                    run = candidate_run
                    break
            if version is None:
                raise ScriptStageError("ပို့ရန် ပြီးဆုံးသော revised script မရှိသေးပါ။")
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
        if target is None:
            target = next((item for item in reversed(runs)
                           if item.get("status") == "complete" and item.get("revision_version_id")), None)
        if target is not None:
            target["sent_job_id"] = job_id
            if version_id is not None:
                target["sent_version_id"] = version_id
            if research_version_id is not None:
                target["sent_research_version_id"] = research_version_id
        self.store.save(document)
