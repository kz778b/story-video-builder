from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any

from .costs import CostLedger
from .jobs import atomic_write
from .llm import LLM, sanitize_error
from .settings import cost_usage_path

EXA_SEARCH_URL = "https://api.exa.ai/search"
MAX_PAGE_CHARS = 20000
MAX_PAGES = 5
RESULTS_PER_QUERY = 3
RESEARCH_STALE_SECONDS = 10 * 60
RUN_ESTIMATE_CEILING_USD = 0.05
STEPS = ("questions", "search", "pack", "outline")
STEP_LABELS_MY = {
    "questions": "မေးခွန်းထုတ်",
    "search": "web ရှာ",
    "pack": "pack ဆောက်",
    "outline": "outline ဆွဲ",
    "done": "ပြီးပါပြီ",
}
IDLE_MESSAGE_MY = "အဆင်သင့်ပါ။"
NO_CHAMPION_MY = "Champion မရွေးရသေးပါ။ Champion တစ်ခု အရင်ရွေးပါ။"
MISSING_EXA_MY = "EXA_API_KEY မတွေ့ပါ။ .env ထဲတွင် EXA_API_KEY ထည့်ပါ။"

_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "was", "were", "are",
    "has", "have", "had", "not", "but", "you", "your", "they", "their", "them",
    "into", "onto", "about", "than", "then", "when", "where", "which", "who",
    "how", "why", "what", "its", "his", "her", "our", "out", "also", "can",
    "could", "would", "should", "may", "might", "will", "did", "does", "done",
    "more", "most", "some", "such", "very", "just", "only", "over", "under",
    "between", "during", "after", "before", "because", "while", "each", "other",
    "these", "those", "there", "here", "been", "being", "both", "same", "own",
}


class ResearchPackError(RuntimeError):
    pass


class StepError(ResearchPackError):
    def __init__(self, step: str, message_my: str, detail: str = ""):
        super().__init__(message_my)
        self.step = step
        self.message_my = message_my
        self.detail = detail


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _has_ascii_words(text: Any) -> bool:
    return bool(re.search(r"[A-Za-z]{3,}", str(text or "")))


def _tokens(text: Any) -> set[str]:
    words = re.findall(r"[a-z0-9]{3,}", str(text or "").lower())
    return {word for word in words if word not in _STOPWORDS}


def _supported_by(fact: str, source_text: str) -> bool:
    """Conservative support check for English evidence.

    Burmese facts cannot be compared token-by-token with English pages, so
    they are left to the pack model's own instructions. For English text the
    claimed source must contain at least half of the fact's content words.
    """
    if not _has_ascii_words(fact):
        return True
    fact_tokens = _tokens(fact)
    if not fact_tokens:
        return True
    source_tokens = _tokens(source_text)
    if not source_tokens:
        return True
    return len(fact_tokens & source_tokens) / len(fact_tokens) >= 0.5


def _extract_json(text: Any) -> Any:
    raw = str(text or "").strip()
    raw = re.sub(r"^\s*```(?:json|JSON)?\s*", "", raw)
    raw = re.sub(r"\s*```\s*$", "", raw)
    candidates = [raw]
    for opening, closing in (("{", "}"), ("[", "]")):
        start, end = raw.find(opening), raw.rfind(closing)
        if start != -1 and end > start:
            candidates.append(raw[start:end + 1])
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


def _text_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = _clean(value)
        return [text] if text else []
    if isinstance(value, dict):
        for key in ("items", "list", "claims", "evidence", "facts", "questions"):
            if isinstance(value.get(key), list):
                return _text_list(value[key])
        text = _clean(_pick(value, "text", "claim", "fact", "reason", "question", "statement", default=""))
        return [text] if text else []
    if isinstance(value, list):
        output: list[str] = []
        for item in value:
            if isinstance(item, str):
                text = _clean(item)
            elif isinstance(item, dict):
                text = _clean(_pick(item, "text", "claim", "fact", "reason", "question", "statement", "summary", default=""))
            else:
                text = ""
            if text and text not in output:
                output.append(text)
        return output
    return []


def _int_value(value: Any) -> int:
    try:
        return max(int(float(str(value).replace(",", ""))), 0)
    except (TypeError, ValueError):
        return 0


def parse_questions(text: Any) -> list[str]:
    data = _extract_json(text)
    if isinstance(data, dict):
        for key in ("questions", "research_questions", "search_questions", "queries", "items"):
            if key in data:
                data = data[key]
                break
        else:
            data = [data]
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise ValueError("မေးခွန်း စာရင်း မမှန်ပါ")
    questions: list[str] = []
    for item in data:
        if isinstance(item, str):
            question = _clean(item)
        elif isinstance(item, dict):
            question = _clean(_pick(item, "question", "query", "text", "search_question", default=""))
        else:
            question = ""
        if question and question not in questions:
            questions.append(question)
    if not questions:
        raise ValueError("မေးခွန်း မရရှိပါ")
    return questions[:5]


def parse_pack(text: Any) -> dict[str, Any]:
    data = _extract_json(text)
    if isinstance(data, list):
        data = next((item for item in data if isinstance(item, dict)), None)
    if isinstance(data, dict):
        for key in ("pack", "research_pack", "result", "data"):
            if isinstance(data.get(key), dict):
                data = data[key]
                break
    if not isinstance(data, dict):
        raise ValueError("Research pack ပုံစံ မမှန်ပါ")

    evidence_raw = _pick(data, "evidence", "evidence_items", "facts", "supporting_evidence", "key_evidence", default=[])
    evidence: list[dict[str, str]] = []
    for item in evidence_raw if isinstance(evidence_raw, list) else [evidence_raw]:
        if isinstance(item, str):
            fact, why, source = _clean(item), "", ""
        elif isinstance(item, dict):
            fact = _clean(_pick(item, "fact", "claim", "text", "statement", "summary", "finding", default=""))
            why = _clean(_pick(item, "why_it_matters", "why", "importance", "relevance", "significance", default=""))
            source = _clean(_pick(item, "source", "url", "source_url", "citation", "link", "source_id", default=""))
        else:
            continue
        if fact:
            evidence.append({"fact": fact, "why_it_matters": why, "source": source})

    layers_raw = _pick(data, "layers", "layer_map", "layer_questions", "structure", default=[])
    layers: list[dict[str, Any]] = []
    for item in layers_raw if isinstance(layers_raw, list) else [layers_raw]:
        if isinstance(item, str):
            question, uses = _clean(item), []
        elif isinstance(item, dict):
            question = _clean(_pick(item, "question", "layer_question", "title", "prompt", default=""))
            uses = _text_list(_pick(item, "evidence", "evidence_items", "answers", "uses", "facts", default=[]))
        else:
            continue
        if question:
            layers.append({"question": question, "evidence": uses})

    pack = {
        "main_question": _clean(_pick(data, "main_question", "question", "big_question", "central_question", default="")),
        "assumed_answer": _clean(_pick(data, "assumed_answer", "viewer_assumed_answer", "assumption", "assumed_view", default="")),
        "mechanism": _clean(_pick(data, "mechanism", "real_mechanism", "named_mechanism", "explanation", default="")),
        "evidence": evidence,
        "layers": layers,
        "myanmar_connection": _clean(_pick(data, "myanmar_connection", "myanmar_link", "myanmar_angle", "myanmar", default="")) or "none found",
        "uncertainties": _text_list(_pick(data, "uncertainties", "caveats", "doubts", "unsupported_claims", "limitations", default=[])),
        "forbidden": _text_list(_pick(data, "forbidden", "forbidden_source_usage", "avoid", "do_not_copy", default=[])),
    }
    if not any((pack["main_question"], pack["assumed_answer"], pack["mechanism"], evidence)):
        raise ValueError("Research pack မပြည့်စုံပါ")
    return pack


def parse_outline(text: Any) -> dict[str, Any]:
    data = _extract_json(text)
    if isinstance(data, list):
        data = next((item for item in data if isinstance(item, dict)), None)
    if isinstance(data, dict):
        for key in ("outline", "result", "data"):
            if isinstance(data.get(key), dict):
                data = data[key]
                break
    if not isinstance(data, dict):
        raise ValueError("Outline ပုံစံ မမှန်ပါ")

    sections_raw = _pick(data, "sections", "section_list", "outline_sections", "body", "structure", default=[])
    sections: list[dict[str, Any]] = []
    for item in sections_raw if isinstance(sections_raw, list) else [sections_raw]:
        if isinstance(item, str):
            question, evidence, turn, chars = _clean(item), "", "", 0
        elif isinstance(item, dict):
            question = _clean(_pick(item, "question", "section_question", "title", "prompt", default=""))
            evidence = _pick(item, "evidence", "evidence_used", "uses", "facts", "content", default="")
            if isinstance(evidence, list):
                evidence = " · ".join(_text_list(evidence))
            else:
                evidence = _clean(evidence)
            turn = _clean(_pick(item, "turn", "next_turn", "transition", "handoff", default=""))
            chars = _int_value(_pick(item, "target_chars", "target_length", "characters", "length", "chars", default=0))
        else:
            continue
        if question:
            sections.append({"question": question, "evidence": evidence, "turn": turn, "target_chars": chars})

    total_target = 11000
    missing = [section for section in sections if section["target_chars"] <= 0]
    if missing:
        assigned = sum(section["target_chars"] for section in sections)
        share = max(round(max(total_target - assigned, 500 * len(missing)) / len(missing)), 300)
        for section in missing:
            section["target_chars"] = share

    outline = {
        "hook_scene": _clean(_pick(data, "hook_scene", "hook", "opening_scene", "opening", "hook_scene_my", default="")),
        "big_question": _clean(_pick(data, "big_question", "main_question", "central_question", "question", default="")),
        "sections": sections,
        "mid_turn": _clean(_pick(data, "mid_turn", "mid_video_turn", "midpoint_turn", "turn", default="")),
        "ending_takeaway": _clean(_pick(data, "ending_takeaway", "ending", "takeaway", "final_takeaway", default="")),
        "target_chars": sum(section["target_chars"] for section in sections),
    }
    if not any((outline["hook_scene"], outline["big_question"], sections, outline["ending_takeaway"])):
        raise ValueError("Outline မပြည့်စုံပါ")
    return outline


def outline_number_warnings(outline: dict[str, Any], pack: dict[str, Any]) -> list[str]:
    """Flag numbers in the outline that never appeared in the research pack."""
    def numbers(value: Any) -> set[str]:
        return set(re.findall(r"\d[\d,\.]*", json.dumps(value, ensure_ascii=False)))

    pack_numbers = numbers(pack)
    outline_text = {
        "hook_scene": outline.get("hook_scene", ""),
        "big_question": outline.get("big_question", ""),
        "sections": [
            {"question": item.get("question", ""), "evidence": item.get("evidence", ""), "turn": item.get("turn", "")}
            for item in outline.get("sections", [])
        ],
        "mid_turn": outline.get("mid_turn", ""),
        "ending_takeaway": outline.get("ending_takeaway", ""),
    }
    return [f"Outline ထဲတွင် pack မပါသော ဂဏန်း: {value}" for value in sorted(numbers(outline_text) - pack_numbers)]


def apply_evidence_guard(pack: dict[str, Any], seeds: list[dict[str, Any]], pages: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    """Move unsupported or unverifiable evidence into uncertainties."""
    seed_text = _seed_text(seeds)
    page_texts = {str(page.get("url")): str(page.get("text") or "") for page in pages if page.get("url")}
    all_texts = [seed_text, *page_texts.values()]
    kept: list[dict[str, str]] = []
    moved: list[str] = []
    for item in pack.get("evidence", []):
        fact = _clean(item.get("fact"))
        source = _clean(item.get("source"))
        if not fact:
            continue
        if not source:
            if not _supported_by(fact, "\n".join(all_texts)):
                moved.append(f"{fact} — ရင်းမြစ် မထောက်ပံ့ပါ။")
                continue
            source = "seed" if seed_text else next(iter(page_texts), "")
        if source != "seed" and source not in page_texts:
            moved.append(f"{fact} — ရင်းမြစ် မတွေ့ပါ။")
            continue
        source_text = seed_text if source == "seed" else page_texts.get(source, "")
        if not _supported_by(fact, source_text):
            moved.append(f"{fact} — ရင်းမြစ်က မထောက်ပံ့ပါ။")
            continue
        kept.append({**item, "fact": fact, "source": source})
    pack["evidence"] = kept
    uncertainties = list(pack.get("uncertainties") or [])
    for text in moved:
        if text not in uncertainties:
            uncertainties.append(text)
    pack["uncertainties"] = uncertainties
    return pack, moved


def _seed_text(seeds: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for seed in seeds:
        for key in ("question", "assumed_answer", "mechanism", "impact", "source_title"):
            value = _clean(seed.get(key))
            if value:
                parts.append(value)
        facts = seed.get("key_facts")
        if isinstance(facts, list):
            parts.extend(_clean(item) for item in facts if _clean(item))
    return "\n".join(parts)


class ExaClient:
    """Direct Exa search client. Never sends or logs the API key."""

    def __init__(self, api_key: str | None, *, opener: Any = None, timeout_seconds: float = 30,
                 stub_mode: bool = False, results_per_query: int = RESULTS_PER_QUERY,
                 max_page_chars: int = MAX_PAGE_CHARS):
        self.api_key = api_key
        self.opener = opener or urllib.request.urlopen
        self.timeout_seconds = timeout_seconds
        self.stub_mode = stub_mode
        self.results_per_query = results_per_query
        self.max_page_chars = max_page_chars

    def _stub(self, query: str) -> list[dict[str, str]]:
        import hashlib
        digest = hashlib.sha1(query.encode("utf-8")).hexdigest()[:10]
        return [{
            "title": f"Offline stub source for: {query[:60]}",
            "url": f"https://example.org/research/{digest}",
            "text": f"Offline stub page text for the research question: {query}",
            "question": query,
        }]

    def search(self, query: str) -> list[dict[str, Any]]:
        if self.stub_mode:
            return self._stub(query)
        if not self.api_key:
            raise ResearchPackError(MISSING_EXA_MY)
        body = {
            "query": query,
            "numResults": self.results_per_query,
            "contents": {"text": {"maxCharacters": self.max_page_chars}},
        }
        request = urllib.request.Request(
            EXA_SEARCH_URL,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"x-api-key": self.api_key, "Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with self.opener(request, timeout=self.timeout_seconds) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise ResearchPackError(f"Web ရှာဖွေမှု မအောင်မြင်ပါ (Exa HTTP {exc.code})။") from exc
        except Exception as exc:
            raise ResearchPackError("Web ရှာဖွေမှု မအောင်မြင်ပါ (Exa)။") from exc
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ResearchPackError("Web ရှာဖွေမှု အဖြေကို ဖတ်၍ မရပါ။") from exc
        if isinstance(data, dict) and data.get("error"):
            raise ResearchPackError("Web ရှာဖွေမှု မအောင်မြင်ပါ (Exa error)။")
        results = data.get("results") if isinstance(data, dict) else data
        if not isinstance(results, list):
            return []
        pages: list[dict[str, Any]] = []
        for item in results:
            if not isinstance(item, dict):
                continue
            url = _clean(item.get("url"))
            text = str(item.get("text") or "")[: self.max_page_chars]
            if not url or not text.strip():
                continue
            pages.append({
                "title": _clean(item.get("title")) or url,
                "url": url,
                "text": text,
                "question": query,
            })
        return pages


class ResearchPackStore:
    def __init__(self, base: Path):
        self.base = Path(base) / "research"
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
                handle.write(json.dumps({**record, "research_run_id": job_id}, ensure_ascii=False) + "\n")


class ResearchPackService:
    def __init__(self, ideas_base: Path, config: dict[str, Any], *, champion_service: Any = None,
                 seed_bank: Any = None, provider: Any = None, exa_client: ExaClient | None = None,
                 ledger: CostLedger | None = None):
        self.config = config
        self.store = ResearchPackStore(ideas_base)
        self.champion_service = champion_service
        self.seed_bank = seed_bank
        self.provider = provider
        exa_config = config.get("exa") if isinstance(config.get("exa"), dict) else {}
        self.max_page_chars = int(exa_config.get("max_page_chars", MAX_PAGE_CHARS))
        self.max_pages = int(exa_config.get("max_pages", MAX_PAGES))
        self.exa = exa_client or ExaClient(
            config.get("exa_api_key"),
            timeout_seconds=float(exa_config.get("timeout_seconds", 30)),
            stub_mode=bool(config.get("stub_mode", True)),
            results_per_query=int(exa_config.get("results_per_query", RESULTS_PER_QUERY)),
            max_page_chars=self.max_page_chars,
        )
        self.ledger = ledger or CostLedger(config.get("cost_usage_path") or cost_usage_path())
        self._locks_guard = Lock()
        self._locks: dict[str, Lock] = {}

    # ---------- chosen champion / seeds ----------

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

    def _seed_records(self, card: dict[str, Any]) -> list[dict[str, Any]]:
        wanted = {str(item) for item in card.get("source_seed_ids") or [] if str(item)}
        if not wanted or self.seed_bank is None:
            return []
        try:
            seeds = self.seed_bank.seeds().get("seeds", [])
        except Exception:
            return []
        return [seed for seed in seeds if isinstance(seed, dict) and str(seed.get("source_video_id")) in wanted]

    def _seed_payload(self, seeds: list[dict[str, Any]]) -> list[dict[str, Any]]:
        fields = ("source_video_id", "source_channel", "source_title", "question", "assumed_answer", "mechanism", "impact", "key_facts")
        return [{key: seed.get(key) for key in fields if seed.get(key) is not None} for seed in seeds]

    # ---------- estimate / cost ----------

    def estimate(self) -> dict[str, Any]:
        if self.config.get("stub_mode", True):
            return {"estimated_cost_usd": 0.0, "ceiling_usd": RUN_ESTIMATE_CEILING_USD,
                    "model_calls": 3, "exa_searches_min": 3, "exa_searches_max": 5, "mode": "stub"}
        roles = self.config.get("roles") if isinstance(self.config.get("roles"), dict) else {}
        prices = (self.config.get("openrouter") or {}).get("prices", {}) if isinstance(self.config.get("openrouter"), dict) else {}
        assumptions = (
            ("research", 2000, 500),
            ("research", 30000, 4000),
            ("outline", 8000, 4000),
        )
        total = 0.0
        for role, input_tokens, output_tokens in assumptions:
            model = roles.get(role)
            price = prices.get(model) if model else None
            if isinstance(price, dict):
                total += input_tokens * float(price.get("prompt", 0)) + output_tokens * float(price.get("completion", 0))
        if total <= 0:
            total = RUN_ESTIMATE_CEILING_USD
        return {"estimated_cost_usd": round(min(total, RUN_ESTIMATE_CEILING_USD), 6),
                "ceiling_usd": RUN_ESTIMATE_CEILING_USD, "model_calls": 3,
                "exa_searches_min": 3, "exa_searches_max": 5, "mode": "live"}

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
            age = RESEARCH_STALE_SECONDS + 1
        return age <= RESEARCH_STALE_SECONDS

    def recover_stale(self, idea_id: str, document: dict[str, Any] | None = None) -> bool:
        document = document or self.store.load(idea_id)
        progress = document.get("progress") if isinstance(document.get("progress"), dict) else {}
        if not progress.get("running") or self._is_running(document):
            return False
        version_id = str(progress.get("version_id") or "")
        version = next((item for item in document.get("versions", []) if isinstance(item, dict) and item.get("id") == version_id), None)
        if isinstance(version, dict) and version.get("status") == "running":
            version["status"] = "partial" if self._has_content(version) else "failed"
            step = str(progress.get("step") or "")
            if step in STEPS:
                version["failed_step"] = step
            version["finished_at"] = utc_now()
            failures = version.setdefault("failures", [])
            message = "အရင် research run ပြတ်တောက်သွားပါသည်။"
            if not any(isinstance(item, dict) and item.get("message_my") == message for item in failures):
                failures.append({"step": step, "message_my": message, "detail": ""})
            version["actual_cost_usd"] = self._actual_cost(str(version.get("run_id") or ""))
        document["progress"] = {
            **progress, "running": False, "state": "stale", "error_my": "",
            "message_my": "အရင် research run ပြတ်တောက်သွားပါသည်။ ပြန်စနိုင်ပါပြီ။",
            "updated_at": utc_now(),
        }
        document["updated_at"] = utc_now()
        self.store.save(document)
        return True

    @staticmethod
    def _has_content(version: dict[str, Any]) -> bool:
        return bool(version.get("questions") or version.get("pages") or version.get("pack") or version.get("outline"))

    # ---------- run lifecycle ----------

    def begin(self) -> tuple[str, str]:
        card = self.chosen_card()
        if not card:
            raise ResearchPackError(NO_CHAMPION_MY)
        if not self.config.get("stub_mode", True) and not self.config.get("exa_api_key"):
            raise ResearchPackError(MISSING_EXA_MY)
        idea_id = self.idea_id(card)
        with self._lock(idea_id):
            document = self.store.load(idea_id)
            if (document.get("progress") or {}).get("running"):
                if self._is_running(document):
                    raise ResearchPackError("Research လုပ်ဆောင်နေဆဲဖြစ်ပါသည်။ ပြီးအောင်စောင့်ပါ။")
                self.recover_stale(idea_id, document)
                document = self.store.load(idea_id)
            versions = document.setdefault("versions", [])
            version = {
                "id": f"v{len(versions) + 1}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')}",
                "run_id": f"research:{idea_id}:{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')}",
                "created_at": utc_now(), "finished_at": None, "status": "running", "failed_step": None,
                "mode": "stub" if self.config.get("stub_mode", True) else "live",
                "questions": [], "pages": [], "seed_facts": self._seed_payload(self._seed_records(card)),
                "pack": None, "outline": None, "outline_warnings": [], "failures": [], "warnings": [],
                "seed_only": False, "estimated_cost_usd": self.estimate()["estimated_cost_usd"],
                "actual_cost_usd": 0.0, "model_calls": [],
            }
            document["idea_id"] = idea_id
            document["champion"] = card
            document["estimate"] = self.estimate()
            document["current_version_id"] = version["id"]
            document["error_my"] = ""
            document["updated_at"] = utc_now()
            document["progress"] = {
                "state": "running", "running": True, "step": "questions",
                "step_label_my": STEP_LABELS_MY["questions"], "version_id": version["id"],
                "message_my": "Research စတင်နေသည်…", "error_my": "",
                "questions_count": 0, "search_total": 0, "search_index": 0, "pages_kept": 0,
                "updated_at": utc_now(),
            }
            versions.append(version)
            self.store.save(document)
        return idea_id, version["id"]

    def run(self) -> dict[str, Any]:
        idea_id, version_id = self.begin()
        self.execute(idea_id, version_id)
        return self.view()

    def execute(self, idea_id: str, version_id: str) -> None:
        document = self.store.load(idea_id)
        version = self._find_version(document, version_id)
        card = document.get("champion") or self.chosen_card() or {}
        seeds = self._seed_records(card)
        try:
            if self.config.get("stub_mode", True):
                self._stub_steps(document, version, card, seeds)
            else:
                self._live_steps(document, version, card, seeds)
            version["status"] = "complete"
            version["finished_at"] = utc_now()
            document["progress"] = {
                **document.get("progress", {}), "state": "complete", "running": False,
                "step": "done", "step_label_my": STEP_LABELS_MY["done"], "error_my": "",
                "message_my": "ပြီးပါပြီ။ Research pack နှင့် outline ကို ဖတ်နိုင်ပါပြီ။",
                "pages_kept": len(version.get("pages", [])), "updated_at": utc_now(),
            }
        except StepError as exc:
            version["failed_step"] = exc.step
            version.setdefault("failures", []).append({"step": exc.step, "message_my": exc.message_my, "detail": exc.detail})
            version["status"] = "partial" if self._has_content(version) else "failed"
            version["finished_at"] = utc_now()
            document["progress"] = {
                **document.get("progress", {}), "state": version["status"], "running": False,
                "step": exc.step, "step_label_my": STEP_LABELS_MY.get(exc.step, exc.step),
                "message_my": exc.message_my, "error_my": exc.message_my,
                "pages_kept": len(version.get("pages", [])), "updated_at": utc_now(),
            }
        except Exception as exc:
            message = "Research လုပ်ဆောင်မှု မအောင်မြင်ပါ။ ထပ်ကြိုးစားပါ။"
            version["failed_step"] = str((document.get("progress") or {}).get("step") or "questions")
            version.setdefault("failures", []).append({"step": version["failed_step"], "message_my": message,
                                                       "detail": sanitize_error(str(exc))})
            version["status"] = "partial" if self._has_content(version) else "failed"
            version["finished_at"] = utc_now()
            document["progress"] = {
                **document.get("progress", {}), "state": version["status"], "running": False,
                "step": version["failed_step"], "step_label_my": STEP_LABELS_MY.get(version["failed_step"], version["failed_step"]),
                "message_my": message, "error_my": message,
                "pages_kept": len(version.get("pages", [])), "updated_at": utc_now(),
            }
        finally:
            version["actual_cost_usd"] = self._actual_cost(str(version.get("run_id") or ""))
            document["updated_at"] = utc_now()
            document["current_version_id"] = version_id
            self.store.save(document)

    @staticmethod
    def _find_version(document: dict[str, Any], version_id: str) -> dict[str, Any]:
        for version in document.get("versions", []):
            if isinstance(version, dict) and version.get("id") == version_id:
                return version
        raise ResearchPackError("Research version မတွေ့ပါ။")

    def _save_progress(self, document: dict[str, Any], version: dict[str, Any], **updates: Any) -> None:
        document["progress"] = {
            **document.get("progress", {}), "running": True, "state": "running",
            "version_id": version["id"], "updated_at": utc_now(), **updates,
        }
        document["updated_at"] = utc_now()
        self.store.save(document)

    def _llm(self) -> LLM:
        config = {**self.config, "retry": {"max_attempts": 1, "backoff_seconds": 0}}
        return LLM(self.store, config=config, provider=self.provider)

    # ---------- live steps ----------

    def _live_steps(self, document: dict[str, Any], version: dict[str, Any], card: dict[str, Any],
                    seeds: list[dict[str, Any]]) -> None:
        llm = self._llm()
        run_id = str(version["run_id"])

        self._save_progress(document, version, step="questions", step_label_my=STEP_LABELS_MY["questions"],
                            message_my="မေးခွန်းများ ထုတ်နေသည်…", questions_count=0)
        try:
            result = llm.generate(run_id, "research_questions", self._questions_prompt(card, seeds),
                                  json_mode=True, job_type="research", retry_empty=False,
                                  timeout_seconds=180, max_output_tokens=2000)
            questions = self._ensure_question_count(parse_questions(result.text), card)
        except Exception as exc:
            raise StepError("questions", "မေးခွန်းများ ထုတ်၍ မရပါ။", sanitize_error(str(exc))) from exc
        version["questions"] = questions
        version["model_calls"].append(self._call_record("research", result))
        self._save_progress(document, version, step="search", step_label_my=STEP_LABELS_MY["search"],
                            message_my="Web ရှာနေသည်…", questions_count=len(questions),
                            search_total=len(questions), search_index=0, pages_kept=0)

        collected: list[list[dict[str, Any]]] = []
        failures: list[dict[str, str]] = []
        for index, question in enumerate(questions, start=1):
            try:
                results = self.exa.search(question)
            except ResearchPackError as exc:
                failures.append({"step": "search", "message_my": str(exc), "detail": ""})
                results = []
            except Exception as exc:
                failures.append({"step": "search", "message_my": "Web ရှာဖွေမှု မအောင်မြင်ပါ။",
                                 "detail": sanitize_error(str(exc))})
                results = []
            collected.append(results if isinstance(results, list) else [])
            self._save_progress(document, version, step="search", step_label_my=STEP_LABELS_MY["search"],
                                message_my="Web ရှာနေသည်…", questions_count=len(questions),
                                search_total=len(questions), search_index=index, pages_kept=0)

        pages = self._keep_best_pages(collected)
        version["pages"] = pages
        version["seed_only"] = not pages
        version["failures"].extend(failures)
        self._save_progress(document, version, step="pack", step_label_my=STEP_LABELS_MY["pack"],
                            message_my="Research pack ဆောက်နေသည်…", questions_count=len(questions),
                            search_total=len(questions), search_index=len(questions), pages_kept=len(pages))

        try:
            result = llm.generate(run_id, "research_pack", self._pack_prompt(card, seeds, pages),
                                  json_mode=True, job_type="research", retry_empty=False,
                                  timeout_seconds=180, max_output_tokens=5000)
            pack = parse_pack(result.text)
        except Exception as exc:
            raise StepError("pack", "Research pack ဆောက်၍ မရပါ။", sanitize_error(str(exc))) from exc
        pack, moved = apply_evidence_guard(pack, seeds, pages)
        version["pack"] = pack
        version["warnings"].extend(moved)
        version["model_calls"].append(self._call_record("research", result))
        self._save_progress(document, version, step="outline", step_label_my=STEP_LABELS_MY["outline"],
                            message_my="Outline ဆွဲနေသည်…", pages_kept=len(pages))

        try:
            result = llm.generate(run_id, "research_outline", self._outline_prompt(pack),
                                  json_mode=True, job_type="outline", retry_empty=False,
                                  timeout_seconds=180, max_output_tokens=5000)
            outline = parse_outline(result.text)
        except Exception as exc:
            raise StepError("outline", "Outline ဆွဲ၍ မရပါ။", sanitize_error(str(exc))) from exc
        version["outline"] = outline
        version["outline_warnings"] = outline_number_warnings(outline, pack)
        version["model_calls"].append(self._call_record("outline", result))

    @staticmethod
    def _call_record(role: str, result: Any) -> dict[str, Any]:
        return {"role": role, "model": getattr(result, "model", ""), "route": getattr(result, "route", ""),
                "input_tokens": getattr(result, "input_tokens", 0), "output_tokens": getattr(result, "output_tokens", 0),
                "cost_usd": getattr(result, "cost_usd", 0.0)}

    @staticmethod
    def _ensure_question_count(questions: list[str], card: dict[str, Any]) -> list[str]:
        """Keep 3-5 searches even when the model returns fewer questions."""
        fallbacks = [
            f"{_clean(card.get('mechanism'))} evidence peer reviewed study",
            f"{_clean(card.get('title_my'))} primary source research",
            f"{_clean(card.get('concrete_example'))} measured data institutional report",
        ]
        for question in fallbacks:
            if len(questions) >= 3:
                break
            if question and question not in questions:
                questions.append(question)
        return questions[:5]

    def _keep_best_pages(self, collected: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
        """Round-robin by result rank so no single question fills every slot."""
        pages: list[dict[str, Any]] = []
        seen: set[str] = set()
        deepest = max((len(results) for results in collected), default=0)
        for rank in range(deepest):
            for results in collected:
                if rank >= len(results) or len(pages) >= self.max_pages:
                    continue
                item = results[rank]
                if not isinstance(item, dict):
                    continue
                url = _clean(item.get("url"))
                if not url or url in seen:
                    continue
                text = str(item.get("text") or "")[: self.max_page_chars]
                if not text.strip():
                    continue
                seen.add(url)
                pages.append({
                    "title": _clean(item.get("title")) or url, "url": url, "text": text,
                    "question": _clean(item.get("question")), "chars": len(text),
                })
            if len(pages) >= self.max_pages:
                break
        return pages

    # ---------- prompts ----------

    @staticmethod
    def _questions_prompt(card: dict[str, Any], seeds: list[dict[str, Any]]) -> str:
        return (
            "You plan web research for a Burmese YouTube explainer. Read the champion card and seed facts. "
            "Write 3 to 5 concrete English search questions that would verify or extend the card's mechanism, "
            "its concrete example, and the numbers or claims on the card. Target primary or reputable sources "
            "(peer-reviewed papers, universities, museums, government or institutional reports, established reporting). "
            "Never target listicles, content farms, forums, or SEO blogs. Do not invent facts or numbers. "
            "Return JSON only, no markdown: {\"questions\":[\"...\",\"...\"]}.\n"
            "CHAMPION CARD:\n" + json.dumps(card, ensure_ascii=False) + "\nSEED FACTS:\n" + json.dumps(seeds, ensure_ascii=False)
        )

    @staticmethod
    def _pack_prompt(card: dict[str, Any], seeds: list[dict[str, Any]], pages: list[dict[str, Any]]) -> str:
        page_block = [
            {"title": page.get("title"), "url": page.get("url"), "question": page.get("question"), "text": page.get("text")}
            for page in pages
        ]
        seed_only = not pages
        rule = (
            "Web search failed, so use seed facts only and mark evidence sources as \"seed\". "
            "List the missing verification in uncertainties. "
            if seed_only else ""
        )
        return (
            "You build a research pack for a Burmese YouTube explainer. Use ONLY facts present in the seed records "
            "or the kept pages below. Never invent numbers, dates, names, events, studies, or quotes. "
            "If a claim on the champion card has no support in the sources, list it under uncertainties; never repeat "
            "it as evidence fact. " + rule +
            "Write all human-readable fields in Burmese (Myanmar Unicode); keep proper names, technical terms and URLs "
            "in English where needed. Do not transliterate Burmese. Return JSON only, no markdown, with exactly this shape:\n"
            "{\"main_question\":\"...\",\"assumed_answer\":\"...\",\"mechanism\":\"...\","
            "\"evidence\":[{\"fact\":\"...\",\"why_it_matters\":\"...\",\"source\":\"<page url or seed>\"}],"
            "\"layers\":[{\"question\":\"...\",\"evidence\":[\"...\"]}],"
            "\"myanmar_connection\":\"... or none found\",\"uncertainties\":[\"...\"],\"forbidden\":[\"...\"]}\n"
            "Rules: 3 to 5 evidence items; 4 to 5 layers, each with its question and the evidence item(s) that answer it; "
            "one concrete Myanmar connection or exactly \"none found\"; uncertainties must list unsupported card claims, "
            "conflicting numbers, animal/ex-vivo vs human limits, and missing sources; forbidden must state which source "
            "angle, structure, or examples order must not be copied (facts only, rebuild our own story).\n"
            "CHAMPION CARD:\n" + json.dumps(card, ensure_ascii=False) +
            "\nSEED RECORDS:\n" + json.dumps(seeds, ensure_ascii=False) +
            "\nKEPT PAGES:\n" + json.dumps(page_block, ensure_ascii=False)
        )

    @staticmethod
    def _outline_prompt(pack: dict[str, Any]) -> str:
        return (
            "You write the outline for a ~11,000-character Burmese YouTube explainer. Use ONLY the research pack below; "
            "do not add facts that are absent from it. Write all human-readable fields in Burmese (Myanmar Unicode), "
            "keeping proper names and technical terms in English where needed. Return JSON only, no markdown, with exactly this shape:\n"
            "{\"hook_scene\":\"...\",\"big_question\":\"...\","
            "\"sections\":[{\"question\":\"...\",\"evidence\":\"...\",\"turn\":\"...\",\"target_chars\":0}],"
            "\"mid_turn\":\"...\",\"ending_takeaway\":\"...\"}\n"
            "Rules: the hook scene is the first 30 seconds, concrete, with the viewer inside it. State the big question "
            "within the first minute. Provide 4 to 5 sections matching the pack's layer map; each section states its "
            "question, the evidence it uses, and the turn that opens the next section. Target lengths must sum to about "
            "11,000 characters. The mid-turn is the moment the assumed answer breaks. The ending takeaway is a concrete "
            "before -> after belief, with no moral lecture and no call to action. Never introduce facts absent from the pack.\n"
            "RESEARCH PACK:\n" + json.dumps(pack, ensure_ascii=False)
        )

    # ---------- stub steps ----------

    def _stub_steps(self, document: dict[str, Any], version: dict[str, Any], card: dict[str, Any],
                    seeds: list[dict[str, Any]]) -> None:
        title = _clean(card.get("title_my")) or "Champion အကြံ"
        mechanism = _clean(card.get("mechanism")) or "အကြောင်းရင်းနှင့် အခြေအနေ ဆက်စပ်မှု"
        questions = [
            f"What evidence verifies the mechanism behind {title}?",
            f"What peer-reviewed data supports the concrete example in {title}?",
            "Which measured numbers in this claim conflict across reputable sources?",
        ]
        version["questions"] = questions
        pages = self.exa.search(questions[0]) if not self.config.get("stub_mode", True) else [
            {"title": "Offline stub source", "url": "https://example.org/research/stub",
             "text": "Offline stub page used only for the local stub run.", "question": questions[0],
             "chars": 55},
        ]
        version["pages"] = pages
        version["seed_only"] = not pages
        pack = {
            "main_question": f"{title} မှာ တကယ်ဘာကြောင့် ဖြစ်တာလဲ?",
            "assumed_answer": _clean(card.get("assumed_answer")) or "လူအများ ထင်ထားသည့် အလွယ်အဖြေ။",
            "mechanism": mechanism,
            "evidence": [
                {"fact": "Offline stub fact from the seed record.", "why_it_matters": "Mechanism ကို ရှင်းပြရန်။", "source": "seed"},
                {"fact": "Offline stub page detail.", "why_it_matters": "ဥပမာကို ထောက်ပံ့ရန်။", "source": "https://example.org/research/stub"},
            ],
            "layers": [
                {"question": "ပထမအလွှာ: ဘာကြောင့် ဒီလိုဖြစ်တာလဲ?", "evidence": ["Offline stub fact from the seed record."]},
                {"question": "ဒုတိယအလွှာ: ဘယ်အခြေအနေမှာ ပြောင်းလဲသွားလဲ?", "evidence": ["Offline stub page detail."]},
                {"question": "တတိယအလွှာ: နံပါတ်တွေ ဘာပြနေလဲ?", "evidence": ["Offline stub page detail."]},
                {"question": "စတုတ္ထအလွှာ: ဒါက ဘဝမှာ ဘယ်လိုသက်ရောက်လဲ?", "evidence": ["Offline stub fact from the seed record."]},
            ],
            "myanmar_connection": "none found",
            "uncertainties": ["Offline stub mode ဖြစ်သောကြောင့် ရင်းမြစ်အစစ် မစစ်ဆေးရသေးပါ။"],
            "forbidden": ["မူရင်း ဗီဒီယို၏ အစီအစဉ်နှင့် ဥပမာအစဉ်ကို မကူးယူရ။"],
        }
        version["pack"] = pack
        self._save_progress(document, version, step="outline", step_label_my=STEP_LABELS_MY["outline"],
                            message_my="Outline ဆွဲနေသည်…", questions_count=len(questions),
                            search_total=len(questions), search_index=len(questions), pages_kept=len(pages))
        outline = {
            "hook_scene": f"{title} အကြောင်း ဇာတ်လမ်းတစ်ခုထဲ ပရိသတ်ကို ခေါ်သွားမယ်။",
            "big_question": pack["main_question"],
            "sections": [
                {"question": layer["question"], "evidence": layer["evidence"][0] if layer["evidence"] else "",
                 "turn": "နောက်အလွှာကို ဖွင့်မယ်။", "target_chars": 2750}
                for layer in pack["layers"]
            ],
            "mid_turn": "ပရိသတ် ထင်ထားတဲ့ အဖြေ ဒီနေရာမှာ ကွဲသွားမယ်။",
            "ending_takeaway": "အရင်က ရိုးရိုးထင်ခဲ့ → အခု အကြောင်းရင်းကို မြင်လာမယ်။",
        }
        outline["target_chars"] = sum(section["target_chars"] for section in outline["sections"])
        version["outline"] = outline

    # ---------- view ----------

    def view(self, version_id: str | None = None) -> dict[str, Any]:
        card = self.chosen_card()
        if not card:
            return {"idea_id": None, "chosen": None, "can_run": False, "estimate": self.estimate(),
                    "progress": {"state": "idle", "running": False, "step": "", "message_my": NO_CHAMPION_MY, "error_my": ""},
                    "current_version": None, "versions": [], "seed_only": False, "web_search_failed": False}
        idea_id = self.idea_id(card)
        self.recover_stale(idea_id)
        document = self.store.load(idea_id)
        versions = [item for item in document.get("versions", []) if isinstance(item, dict)]
        if version_id:
            current = next((item for item in versions if item.get("id") == version_id), None)
            if current is None:
                raise FileNotFoundError(version_id)
        else:
            current = next((item for item in versions if item.get("id") == document.get("current_version_id")), None)
            current = current or (versions[-1] if versions else None)
        progress = document.get("progress") if isinstance(document.get("progress"), dict) else {
            "state": "idle", "running": False, "step": "", "message_my": IDLE_MESSAGE_MY, "error_my": ""
        }
        return {
            "idea_id": idea_id, "chosen": card, "can_run": True,
            "estimate": document.get("estimate") or self.estimate(),
            "progress": progress,
            "current_version": current,
            "versions": [self._summary(version) for version in reversed(versions)],
            "seed_only": bool(current and current.get("seed_only")),
            "web_search_failed": bool(current and current.get("seed_only")),
        }

    @staticmethod
    def _summary(version: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": version.get("id"), "created_at": version.get("created_at"), "finished_at": version.get("finished_at"),
            "status": version.get("status"), "failed_step": version.get("failed_step"),
            "mode": version.get("mode"), "seed_only": bool(version.get("seed_only")),
            "actual_cost_usd": version.get("actual_cost_usd", 0.0),
            "questions": len(version.get("questions") or []), "pages": len(version.get("pages") or []),
            "has_pack": bool(version.get("pack")), "has_outline": bool(version.get("outline")),
        }
