import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse
from urllib.request import Request, urlopen

from ..jobs import JobStore
from ..llm import LLM
from ..llm import sanitize_error
from ..settings import settings

SCOUT_ANGLES = ["folklore and local beliefs", "haunted or strange places", "unsolved historical mysteries", "medical oddities", "old news and public records", "regional and ethnic traditions", "pagoda and temple legends", "what really happened behind a belief"]
LABELS = {"documented_fact", "folklore", "uncertain"}
EXCLUDED_STORIES = ["Dhammayangyi", "Dhammazedi bell", "Maung Paukkyaing", "Min Maha Giri", "Four Puppets", "Hairy Family", "U Saw trial"]
FLAGGED_HOST_PARTS = ("youtube.", "youtu.be", "slideshare.", "homework", "coursehero.", "quora.", "fandom.")
PREFERRED_SUFFIXES = (".edu", ".gov", ".org")
PREFERRED_HOST_PARTS = ("archive", "museum", "library", "journal", "reuters", "apnews", "bbc.")


def _source_quality(domain: str) -> tuple[str, list[str]]:
    lowered = domain.lower()
    if any(part in lowered for part in FLAGGED_HOST_PARTS): return "flagged", ["low_authority_or_content_farm"]
    if lowered.endswith(PREFERRED_SUFFIXES) or any(part in lowered for part in PREFERRED_HOST_PARTS): return "preferred", []
    return "standard", []


def _resolve_redirect(url: str, timeout_seconds: float = 8) -> str:
    host = (urlparse(url).hostname or "").lower()
    if "vertexaisearch" not in host: return url
    query_url = parse_qs(urlparse(url).query).get("url", [None])[0]
    if query_url and urlparse(query_url).scheme in {"http", "https"}: return unquote(query_url)
    try:
        request = Request(url, method="HEAD", headers={"User-Agent": "StoryVideoBuilder/1.0"})
        with urlopen(request, timeout=timeout_seconds) as response: return response.geturl()
    except Exception: return url


def _normalize_sources(sources: list[dict[str, str]]) -> list[dict[str, Any]]:
    normalized, seen = [], set()
    for source in sources:
        raw_url = str(source.get("url", ""))
        if not raw_url: continue
        resolved = _resolve_redirect(raw_url)
        parsed = urlparse(resolved)
        domain = (parsed.netloc or "").lower().split("@")[-1].split(":")[0]
        if not domain or resolved in seen: continue
        seen.add(resolved)
        quality, flags = _source_quality(domain)
        normalized.append({"title": str(source.get("title") or domain), "url": resolved, "domain": domain, "quality": quality, "flags": flags})
    normalized.sort(key=lambda item: {"preferred": 0, "standard": 1, "flagged": 2}[item["quality"]])
    return normalized


def _empty_candidate() -> dict[str, Any]:
    return {"title": "", "burmese_summary": "", "key_facts": [], "concrete_specifics": {"place": "", "period": "", "objects": [], "people_roles": []}, "unexplained_or_contradictory": "", "documented_vs_legend": "", "open_questions": [], "narrative_hook": "", "label": "uncertain"}


def _stub_candidate(angle: str, index: int) -> dict[str, Any]:
    candidate = _empty_candidate()
    candidate.update({"title": f"{angle.title()} — စမ်းသပ်ရလဒ် {index}", "burmese_summary": f"{angle} အတွက် offline stub ရလဒ်ဖြစ်ပါသည်။", "documented_vs_legend": "စမ်းသပ်ဒေတာဖြစ်ပြီး အတည်ပြုမထားပါ။", "narrative_hook": "အထောက်အထားမပြည့်စုံသေးသော မေးခွန်းတစ်ခု။"})
    return candidate


def _normalize_claims(facts: Any, source_count: int, max_facts: int) -> list[dict[str, Any]]:
    if not isinstance(facts, list): facts = [facts] if facts else []
    claims = []
    for item in facts[:max_facts]:
        if isinstance(item, dict): claim, requested = str(item.get("claim") or item.get("fact") or ""), item.get("evidence_status") or item.get("provenance")
        else: claim, requested = str(item), None
        if claim: claims.append({"claim": claim, "evidence_status": "supported" if requested == "supported" and source_count > 0 else "memory_only", "verification_note": "" if requested == "supported" and source_count > 0 else "verify before use"})
    return claims


def _normalize_candidate(candidate: Any, source_count: int, config: dict[str, Any], unverified: bool) -> dict[str, Any]:
    base = _empty_candidate()
    if isinstance(candidate, dict):
        base.update({key: value for key, value in candidate.items() if key in base})
        base["burmese_summary"] = str(base.get("burmese_summary", ""))[:int(config.get("research", {}).get("summary_max_chars", 400))]
        base["key_facts"] = _normalize_claims(candidate.get("key_facts", []), source_count, int(config.get("research", {}).get("max_key_facts", 3)))
    base["label"] = base.get("label") if base.get("label") in LABELS else "uncertain"
    if unverified:
        base["label"], base["unverified"] = "uncertain", True
        for fact in base["key_facts"]: fact.update(evidence_status="memory_only", verification_note="verify before use")
    return base


def _parse_response(text: str, angle: str, sources: list[dict[str, str]], grounding_used: bool, source_count: int, unverified: bool, config: dict[str, Any] | None = None) -> dict[str, Any]:
    config = config or settings(); payload: dict[str, Any] = {}
    try:
        cleaned = text.strip()
        if cleaned.startswith("```"): cleaned = cleaned.split("\n", 1)[1].rsplit("```", 1)[0]
        payload = json.loads(cleaned)
    except (json.JSONDecodeError, IndexError): payload = {}
    raw_candidates = payload.get("candidates", [])
    if not isinstance(raw_candidates, list): raw_candidates = []
    candidates = [_normalize_candidate(item, source_count, config, unverified) for item in raw_candidates[:int(config.get("research", {}).get("max_candidates", 3))]]
    return {"angle": angle, "candidates": candidates, "source_urls": [item["url"] for item in sources], "source_details": sources, "grounding_used": grounding_used, "source_count": source_count, "unverified": unverified}


def _stub_scout(angle: str, topic: str | None) -> dict[str, Any]:
    candidates = [_stub_candidate(angle, index) for index in range(1, 4)]
    return {"angle": angle, "title": candidates[0]["title"], "burmese_summary": candidates[0]["burmese_summary"], "key_facts": [], "candidates": candidates, "source_urls": [], "source_details": [], "label": "uncertain", "grounding_used": False, "source_count": 0, "unverified": True, "grounding_status": "unavailable: stub_mode is enabled", "topic": topic or ""}


def _search_prompt(angle: str, job: dict[str, Any], strict: bool = False) -> str:
    topic = job["input"].get("topic") or "မြန်မာနိုင်ငံနှင့် ဒေသတွင်း ဇာတ်လမ်းများ"; exclusion = ", ".join(EXCLUDED_STORIES)
    return f"""Search first in Burmese and English for obscure, local, regional, documented-but-little-told cases about {angle}. Topic: {topic}. Genres: {', '.join(job.get('input', {}).get('genres') or []) or '(infer from the script)'}. {('Do not answer without at least one source.' if strict else '')}
Avoid famous retold stories such as {exclusion} and anything similar. Prefer academic, museum, archive, book, government, or established-news sources. Return plain-text research notes, not JSON and not a life lesson. For each of up to 3 candidates give the title, concrete place/period/objects/people roles, what the source says, the unexplained contradiction, documented versus legend, open questions, and a narrative hook. Do not invent URLs; use the search tool's sources."""


def _convert_prompt(notes: str, angle: str, config: dict[str, Any]) -> str:
    return f"""Convert these research notes for angle '{angle}' into JSON only. Do not search. Preserve uncertainty and never invent sources. Return at most {config.get('research', {}).get('max_candidates', 3)} candidates and at most {config.get('research', {}).get('max_key_facts', 3)} key facts per candidate; Burmese summaries max {config.get('research', {}).get('summary_max_chars', 400)} characters. Each fact must be marked supported or memory_only; memory_only dates, names, figures, quotations require verify before use. No moral or life lesson.
Schema: {{\"candidates\":[{{\"title\":\"\",\"burmese_summary\":\"\",\"key_facts\":[{{\"claim\":\"\",\"evidence_status\":\"supported|memory_only\"}}],\"concrete_specifics\":{{\"place\":\"\",\"period\":\"\",\"objects\":[],\"people_roles\":[]}},\"unexplained_or_contradictory\":\"\",\"documented_vs_legend\":\"\",\"open_questions\":[],\"narrative_hook\":\"\",\"label\":\"documented_fact|folklore|uncertain\"}}]}}
NOTES:\n{notes}"""


def run_scout(job: dict[str, Any], index: int, angle: str, config: dict[str, Any], store: JobStore, llm: LLM) -> dict[str, Any]:
    try:
        scout_started = time.monotonic()
        first = llm.generate(job["id"], f"research_scout_{index + 1}_search", _search_prompt(angle, job), grounded=True, max_output_tokens=int(config.get("research", {}).get("grounded_max_output_tokens", 8192)), thinking_budget=0, timeout_seconds=float(config.get("research", {}).get("grounded_timeout_seconds", 240)), retry_empty=True)
        if not first.text or not first.sources:
            first = llm.generate(job["id"], f"research_scout_{index + 1}_search_strict", _search_prompt(angle, job, True), grounded=True, max_output_tokens=int(config.get("research", {}).get("grounded_max_output_tokens", 8192)) * 2, thinking_budget=0, timeout_seconds=float(config.get("research", {}).get("grounded_timeout_seconds", 240)), retry_empty=True)
        sources = _normalize_sources(first.sources); unverified = not sources
        converted = llm.generate(job["id"], f"research_scout_{index + 1}_convert", _convert_prompt(first.text, angle, config), grounded=False, json_mode=True, max_output_tokens=int(config.get("research", {}).get("conversion_max_output_tokens", 8192)), thinking_budget=0, timeout_seconds=float(config.get("research", {}).get("conversion_timeout_seconds", 120)), retry_empty=True)
        # JSON mode does not guarantee valid JSON; retry the conversion once before
        # marking this scout failed.  Never turn malformed live output into demo data.
        for conversion_attempt in range(2):
            try:
                json.loads(converted.text.strip().split("\n", 1)[1].rsplit("```", 1)[0] if converted.text.strip().startswith("```") else converted.text.strip())
                break
            except (json.JSONDecodeError, IndexError):
                if conversion_attempt == 1:
                    raise RuntimeError("သုတေသန JSON မမှန်ကန်ပါ။ နှစ်ကြိမ်ကြိုးစားပြီးနောက် ရပ်လိုက်ပါသည်။")
                converted = llm.generate(job["id"], f"research_scout_{index + 1}_convert_retry", _convert_prompt(first.text, angle, config), grounded=False, json_mode=True, max_output_tokens=int(config.get("research", {}).get("conversion_max_output_tokens", 8192)) * 2, thinking_budget=0, timeout_seconds=float(config.get("research", {}).get("conversion_timeout_seconds", 120)), retry_empty=True)
        parsed = _parse_response(converted.text, angle, sources, bool(sources), len(sources), unverified, config); parsed.update(grounding_status="used" if sources else "unavailable_or_no_citations", notes=first.text, elapsed_seconds=round(time.monotonic() - scout_started, 3))
        store.save_partial_research(job["id"], index, parsed)
        return parsed
    except Exception as exc:
        error_message = getattr(exc, "safe_message", None) or sanitize_error(str(exc))
        failed = {"angle": angle, "candidates": [], "source_urls": [], "source_details": [], "grounding_used": False, "source_count": 0, "unverified": True, "grounding_status": f"scout failed: {type(exc).__name__}", "error_type": type(exc).__name__, "error_message": error_message, "elapsed_seconds": round(time.monotonic() - scout_started, 3)}
        try:
            store.save_partial_research(job["id"], index, failed)
        except Exception:
            pass
        return failed

def run(job: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    config = settings(); max_scouts = max(1, min(len(SCOUT_ANGLES), int(config.get("max_scouts", 8)))); angles = SCOUT_ANGLES[:max_scouts]; topic = job["input"].get("topic")
    if config.get("stub_mode", True):
        scouts = [_stub_scout(angle, topic) for angle in angles]
        return {"stage": "research", "status": "completed", "stub": True, "summary": f"Offline stub research completed with {len(scouts)} scouts; no web search was used.", "data": {"topic": topic or "", "excluded_famous_stories": EXCLUDED_STORIES, "scouts": scouts, "grounding_used": False, "source_count": 0}}
    store = config.get("_job_store") or JobStore(); llm = LLM(store, config=config); concurrency = max(1, int(config.get("research", {}).get("concurrency", 2)))
    store_state = store.load(job["id"]); store_state["progress"] = {"current": 0, "total": len(angles), "message": "research scouts starting"}; store.save(store_state)
    def scout(index: int, angle: str) -> tuple[int, dict[str, Any]]:
        current = store.load(job["id"])
        if current.get("cancel_requested"):
            return index, {"angle": angle, "candidates": [], "source_urls": [], "source_details": [], "grounding_used": False, "source_count": 0, "unverified": True, "grounding_status": "cancelled"}
        parsed = run_scout(job, index, angle, config, store, llm)
        state = store.load(job["id"]); progress = state.get("progress", {}); progress.update({"current": progress.get("current", 0) + 1, "total": len(angles), "message": f"scout {progress.get('current', 0) + 1}/{len(angles)} finished"}); state["progress"] = progress; store.save(state)
        return index, parsed
    results: list[dict[str, Any] | None] = [None] * len(angles)
    with ThreadPoolExecutor(max_workers=min(concurrency, len(angles))) as executor:
        for future in as_completed([executor.submit(scout, i, angle) for i, angle in enumerate(angles)]):
            index, result = future.result(); results[index] = result
    scouts = [result for result in results if result is not None]; used_count = sum(bool(item["grounding_used"]) for item in scouts); source_count = sum(int(item["source_count"]) for item in scouts)
    summary = f"Research completed with {len(scouts)} scouts. Grounding actually used for {used_count}/{len(scouts)} scouts; {source_count} real sources returned."
    return {"stage": "research", "status": "completed", "stub": False, "summary": summary, "data": {"topic": topic or "", "excluded_famous_stories": EXCLUDED_STORIES, "scouts": scouts, "grounding_used": used_count > 0, "source_count": source_count, "grounding_summary": summary}}
