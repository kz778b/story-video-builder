import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse
from urllib.request import Request, urlopen

from ..jobs import JobStore
from ..llm import LLM
from ..settings import settings

SCOUT_ANGLES = [
    "folklore and local beliefs",
    "haunted or strange places",
    "unsolved historical mysteries",
    "medical oddities",
    "old news and public records",
    "regional and ethnic traditions",
    "pagoda and temple legends",
    "what really happened behind a belief",
]
LABELS = {"documented_fact", "folklore", "uncertain"}
EXCLUDED_STORIES = [
    "Dhammayangyi", "Dhammazedi bell", "Maung Paukkyaing", "Min Maha Giri",
    "Four Puppets", "Hairy Family", "U Saw trial",
]
FLAGGED_HOST_PARTS = ("youtube.", "youtu.be", "slideshare.", "homework", "coursehero.", "quora.", "fandom.")
PREFERRED_SUFFIXES = (".edu", ".gov", ".org")
PREFERRED_HOST_PARTS = ("archive", "museum", "library", "journal", "reuters", "apnews", "bbc.")


def _source_quality(domain: str) -> tuple[str, list[str]]:
    lowered = domain.lower()
    if any(part in lowered for part in FLAGGED_HOST_PARTS):
        return "flagged", ["low_authority_or_content_farm"]
    if lowered.endswith(PREFERRED_SUFFIXES) or any(part in lowered for part in PREFERRED_HOST_PARTS):
        return "preferred", []
    return "standard", []


def _resolve_redirect(url: str, timeout_seconds: float = 8) -> str:
    host = (urlparse(url).hostname or "").lower()
    if "vertexaisearch" not in host:
        return url
    query_url = parse_qs(urlparse(url).query).get("url", [None])[0]
    if query_url and urlparse(query_url).scheme in {"http", "https"}:
        return unquote(query_url)
    try:
        request = Request(url, method="HEAD", headers={"User-Agent": "StoryVideoBuilder/1.0"})
        with urlopen(request, timeout=timeout_seconds) as response:
            return response.geturl()
    except Exception:
        return url


def _normalize_sources(sources: list[dict[str, str]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for source in sources:
        raw_url = str(source.get("url", ""))
        if not raw_url:
            continue
        resolved = _resolve_redirect(raw_url)
        parsed = urlparse(resolved)
        domain = (parsed.netloc or "").lower().split("@")[-1].split(":")[0]
        if not domain or resolved in seen:
            continue
        seen.add(resolved)
        quality, flags = _source_quality(domain)
        normalized.append({"title": str(source.get("title") or domain), "url": resolved,
                           "domain": domain, "quality": quality, "flags": flags})
    normalized.sort(key=lambda item: {"preferred": 0, "standard": 1, "flagged": 2}[item["quality"]])
    return normalized


def _empty_candidate() -> dict[str, Any]:
    return {"title": "", "burmese_summary": "", "key_facts": [],
            "concrete_specifics": {"place": "", "period": "", "objects": [], "people_roles": []},
            "unexplained_or_contradictory": "", "documented_vs_legend": "",
            "open_questions": [], "narrative_hook": "", "label": "uncertain"}


def _stub_candidate(angle: str, index: int) -> dict[str, Any]:
    candidate = _empty_candidate()
    candidate.update({"title": f"{angle.title()} — စမ်းသပ်ရလဒ် {index}",
                      "burmese_summary": f"{angle} အတွက် offline stub ရလဒ်ဖြစ်ပါသည်။",
                      "documented_vs_legend": "စမ်းသပ်ဒေတာဖြစ်ပြီး အတည်ပြုမထားပါ။",
                      "narrative_hook": "အထောက်အထားမပြည့်စုံသေးသော မေးခွန်းတစ်ခု။"})
    return candidate


def _normalize_claims(facts: Any, source_count: int) -> list[dict[str, Any]]:
    if not isinstance(facts, list):
        facts = [facts] if facts else []
    claims: list[dict[str, Any]] = []
    for item in facts:
        if isinstance(item, dict):
            claim = str(item.get("claim") or item.get("fact") or "")
            requested = item.get("evidence_status") or item.get("provenance")
        else:
            claim, requested = str(item), None
        if not claim:
            continue
        supported = requested == "supported" and source_count > 0
        claims.append({"claim": claim, "evidence_status": "supported" if supported else "memory_only",
                       "verification_note": "" if supported else "verify before use"})
    return claims


def _normalize_candidate(candidate: Any, source_count: int) -> dict[str, Any]:
    base = _empty_candidate()
    if isinstance(candidate, dict):
        base.update({key: value for key, value in candidate.items() if key in base})
        base["key_facts"] = _normalize_claims(candidate.get("key_facts", []), source_count)
    base["label"] = base.get("label") if base.get("label") in LABELS else "uncertain"
    return base


def _parse_response(text: str, angle: str, sources: list[dict[str, str]], grounding_used: bool,
                    source_count: int, unverified: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    try:
        cleaned = text.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.split("\n", 1)[1].rsplit("```", 1)[0]
        payload = json.loads(cleaned)
    except (json.JSONDecodeError, IndexError):
        payload = {}
    raw_candidates = payload.get("candidates", [])
    if not isinstance(raw_candidates, list):
        raw_candidates = []
    if not raw_candidates and any(key in payload for key in ("title", "burmese_summary", "key_facts")):
        raw_candidates = [payload]
    candidates = [_normalize_candidate(item, source_count) for item in raw_candidates[:5]]
    for candidate in candidates:
        if unverified:
            candidate["label"] = "uncertain"
            candidate["unverified"] = True
            for fact in candidate["key_facts"]:
                fact["evidence_status"] = "memory_only"
                fact["verification_note"] = "verify before use"
    return {"angle": angle, "candidates": candidates,
            "source_urls": [item["url"] for item in sources], "source_details": sources,
            "grounding_used": grounding_used, "source_count": source_count,
            "unverified": unverified}


def _stub_scout(angle: str, topic: str | None) -> dict[str, Any]:
    candidates = [_stub_candidate(angle, index) for index in range(1, 6)]
    return {"angle": angle, "title": candidates[0]["title"], "burmese_summary": candidates[0]["burmese_summary"],
            "key_facts": [], "candidates": candidates, "source_urls": [], "source_details": [],
            "label": "uncertain", "grounding_used": False, "source_count": 0,
            "unverified": True, "grounding_status": "unavailable: stub_mode is enabled", "topic": topic or ""}


def _prompt(angle: str, job: dict[str, Any], strict: bool = False) -> str:
    topic = job["input"].get("topic") or "မြန်မာနိုင်ငံနှင့် ဒေသတွင်း ဇာတ်လမ်းများ"
    exclusion = ", ".join(EXCLUDED_STORIES)
    strict_line = "Search first and do not answer until you have at least one real source." if strict else "Use search-first research."
    return f"""You are a careful research scout. Search in both Burmese and English using Google Search grounding. {strict_line}
Research angle: {angle}
Selected genres: {', '.join(job['input']['genres'])}
Topic: {topic}
Avoid famous, repeatedly retold stories, including {exclusion}, and anything similar. Prefer obscure local or regional cases that are documented but little told.
Do not moralize and do not add a life lesson.

Return JSON only with exactly this shape:
{{"candidates":[{{"title":"...", "burmese_summary":"...", "key_facts":[{{"claim":"...", "evidence_status":"supported|memory_only"}}], "concrete_specifics":{{"place":"...", "period":"...", "objects":["..."], "people_roles":["..."]}}, "unexplained_or_contradictory":"...", "documented_vs_legend":"...", "open_questions":["..."], "narrative_hook":"...", "label":"documented_fact|folklore|uncertain"}}]}}

Return up to 5 candidates. Write summaries in Burmese Unicode. Every key fact must be marked supported only when backed by a source returned by grounding; otherwise use memory_only. Never invent URLs or citations. Dates, names, figures, and quotations marked memory_only must be treated as "verify before use". Include concrete specifics, the unexplained/contradictory element, documented versus legend, open questions, and the strongest narrative hook for every candidate. No life lesson.
"""


def run(job: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    config = settings()
    max_scouts = max(1, min(len(SCOUT_ANGLES), int(config.get("max_scouts", 8))))
    angles = SCOUT_ANGLES[:max_scouts]
    topic = job["input"].get("topic")
    if config.get("stub_mode", True):
        scouts = [_stub_scout(angle, topic) for angle in angles]
        return {"stage": "research", "status": "completed", "stub": True,
                "summary": f"Offline stub research completed with {len(scouts)} scouts; no web search was used.",
                "data": {"topic": topic or "", "excluded_famous_stories": EXCLUDED_STORIES,
                         "scouts": scouts, "grounding_used": False, "source_count": 0}}

    store = JobStore()
    llm = LLM(store, config=config)
    concurrency = max(1, int(config.get("research", {}).get("concurrency", 3)))

    def scout(index: int, angle: str) -> tuple[int, dict[str, Any]]:
        try:
            first = llm.generate(job["id"], f"research_scout_{index + 1}", _prompt(angle, job), grounded=True)
            result = first
            if not first.sources:
                result = llm.generate(job["id"], f"research_scout_{index + 1}_strict", _prompt(angle, job, strict=True), grounded=True)
            sources = _normalize_sources(result.sources)
            unverified = not sources
            parsed = _parse_response(result.text, angle, sources, bool(sources), len(sources), unverified)
            parsed["grounding_status"] = "used" if sources else "unavailable_or_no_citations"
            return index, parsed
        except Exception as exc:
            return index, {"angle": angle, "candidates": [], "source_urls": [], "source_details": [],
                           "grounding_used": False, "source_count": 0, "unverified": True,
                           "grounding_status": f"scout failed: {type(exc).__name__}"}

    results: list[dict[str, Any] | None] = [None] * len(angles)
    with ThreadPoolExecutor(max_workers=min(concurrency, len(angles))) as executor:
        futures = [executor.submit(scout, index, angle) for index, angle in enumerate(angles)]
        for future in as_completed(futures):
            index, result = future.result()
            results[index] = result
    scouts = [result for result in results if result is not None]
    used_count = sum(bool(item["grounding_used"]) for item in scouts)
    source_count = sum(int(item["source_count"]) for item in scouts)
    grounding_summary = f"Grounding actually used for {used_count}/{len(scouts)} scouts; {source_count} real sources returned."
    return {"stage": "research", "status": "completed", "stub": False,
            "summary": f"Research completed with {len(scouts)} scouts. {grounding_summary}",
            "data": {"topic": topic or "", "excluded_famous_stories": EXCLUDED_STORIES,
                     "scouts": scouts, "grounding_used": used_count > 0, "source_count": source_count,
                     "grounding_summary": grounding_summary}}
