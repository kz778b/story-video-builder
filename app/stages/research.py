import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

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


def _stub_scout(angle: str, topic: str | None) -> dict[str, Any]:
    return {
        "angle": angle,
        "title": f"{angle.title()} — စမ်းသပ်ရလဒ်",
        "burmese_summary": f"{angle} အတွက် offline stub ရလဒ်ဖြစ်ပါသည်။",
        "key_facts": [],
        "source_urls": [],
        "label": "uncertain",
        "grounding": "unavailable: stub_mode is enabled",
        "topic": topic or "",
    }


def _parse_response(text: str, angle: str, sources: list[dict[str, str]], grounding: str) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    try:
        cleaned = text.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.split("\n", 1)[1].rsplit("```", 1)[0]
        payload = json.loads(cleaned)
    except (json.JSONDecodeError, IndexError):
        payload = {}
    label = payload.get("label") if payload.get("label") in LABELS else "uncertain"
    facts = payload.get("key_facts", [])
    if not isinstance(facts, list):
        facts = [str(facts)] if facts else []
    return {
        "angle": angle,
        "title": str(payload.get("title", "")),
        "burmese_summary": str(payload.get("burmese_summary", "")),
        "key_facts": [str(item) for item in facts],
        # Only URLs returned as Gemini grounding metadata are accepted.
        "source_urls": [item["url"] for item in sources],
        "source_details": sources,
        "label": label,
        "grounding": grounding,
    }


def _prompt(angle: str, job: dict[str, Any]) -> str:
    topic = job["input"].get("topic") or "မြန်မာနိုင်ငံနှင့် ဒေသတွင်း ဇာတ်လမ်းများ"
    return f"""You are a careful research scout. Search in both Burmese and English using Google Search grounding if available.
Research angle: {angle}
Selected genres: {', '.join(job['input']['genres'])}
Topic: {topic}

Return JSON only with exactly these fields:
{{"title":"...", "burmese_summary":"...", "key_facts":["..."], "label":"documented_fact|folklore|uncertain"}}

Write the summary in Burmese Unicode. Do not invent facts or citations. Distinguish documented facts from folklore. If evidence is weak, use uncertain. Do not put URLs in the JSON; source URLs will be collected only from grounding metadata.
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
                "data": {"topic": topic or "", "scouts": scouts,
                         "grounding": "unavailable: stub_mode is enabled"}}

    store = JobStore()
    llm = LLM(store, config=config)
    concurrency = max(1, int(config.get("research", {}).get("concurrency", 3)))

    def scout(index: int, angle: str) -> tuple[int, dict[str, Any]]:
        try:
            result = llm.generate(job["id"], f"research_scout_{index + 1}", _prompt(angle, job), grounded=True)
            grounding = "available" if result.grounding_available else f"unavailable: {result.grounding_error or 'provider did not return grounding'}"
            return index, _parse_response(result.text, angle, result.sources, grounding)
        except Exception as exc:
            return index, {"angle": angle, "title": "", "burmese_summary": "", "key_facts": [],
                           "source_urls": [], "label": "uncertain",
                           "grounding": f"scout failed: {type(exc).__name__}"}

    results: list[dict[str, Any] | None] = [None] * len(angles)
    with ThreadPoolExecutor(max_workers=min(concurrency, len(angles))) as executor:
        futures = [executor.submit(scout, index, angle) for index, angle in enumerate(angles)]
        for future in as_completed(futures):
            index, result = future.result()
            results[index] = result
    scouts = [result for result in results if result is not None]
    grounded_count = sum(item["grounding"] == "available" for item in scouts)
    if grounded_count:
        grounding_summary = f"Google Search grounding available for {grounded_count}/{len(scouts)} scouts."
    else:
        grounding_summary = "Google Search grounding unavailable; results may be empty or uncertain."
    return {"stage": "research", "status": "completed", "stub": False,
            "summary": f"Research completed with {len(scouts)} scouts. {grounding_summary}",
            "data": {"topic": topic or "", "scouts": scouts, "grounding": grounding_summary}}
