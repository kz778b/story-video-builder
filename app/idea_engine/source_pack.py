import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..llm import LLM
from .store import IdeaStore

INGREDIENT_KINDS = {"surprising_fact", "human_scene", "number", "twist", "myanmar_angle"}
PACK_FIELDS = ("text_my", "kind", "source_title", "source_url")
USER_AGENT = "StoryVideoBuilder/1.0 (open-source source pack; contact not required)"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


class SourcePackError(RuntimeError):
    pass


class SourcePackStore:
    def __init__(self, base: Path):
        self.base = Path(base)
        self.packs = self.base / "packs"
        self.cache = self.base / "source-cache"
        self.packs.mkdir(parents=True, exist_ok=True)
        self.cache.mkdir(parents=True, exist_ok=True)

    def path(self, idea_id: str) -> Path:
        if not isinstance(idea_id, str) or not idea_id or Path(idea_id).name != idea_id:
            raise FileNotFoundError(idea_id)
        path = self.packs / f"{idea_id}.json"
        if not path.is_file():
            raise FileNotFoundError(idea_id)
        return path

    def get(self, idea_id: str) -> dict[str, Any]:
        with self.path(idea_id).open("r", encoding="utf-8") as handle:
            return json.load(handle)

    def save(self, pack: dict[str, Any]) -> dict[str, Any]:
        path = self.packs / f"{pack['idea_id']}.json"
        temp = path.with_name(f".{path.name}.tmp")
        temp.write_text(json.dumps(pack, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temp.replace(path)
        return pack

    def cached(self, source: str, query: str) -> Any | None:
        key = hashlib.sha256(f"{source}\0{query}".encode("utf-8")).hexdigest()
        path = self.cache / f"{key}.json"
        if not path.is_file():
            return None
        try:
            with path.open("r", encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError, UnicodeDecodeError):
            return None

    def cache_value(self, source: str, query: str, value: Any) -> None:
        key = hashlib.sha256(f"{source}\0{query}".encode("utf-8")).hexdigest()
        path = self.cache / f"{key}.json"
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def log_usage(self, job_id: str, record: dict[str, Any]) -> None:
        path = self.base / "source-pack-usage.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({**record, "source_pack_id": job_id}, ensure_ascii=False) + "\n")


class OpenSourceFetcher:
    def __init__(self, store: SourcePackStore, opener: Callable[..., Any] | None = None):
        self.store = store
        self.opener = opener or urllib.request.urlopen
        self.contributed: set[str] = set()
        self.errors: dict[str, str] = {}
        self.status: dict[str, dict[str, Any]] = {}

    def _get(self, source: str, query: str, url: str) -> Any:
        cached = self.store.cached(source, query)
        if cached is not None:
            self.contributed.add(source)
            self.status[source] = {"status": "cached", "rows": len(cached) if isinstance(cached, list) else None}
            return cached
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json, application/xml, text/xml"})
        try:
            with self.opener(request, timeout=10) as response:
                if getattr(response, "status", 200) == 429:
                    self.errors[source] = "HTTP 429 Too Many Requests"
                    self.status[source] = {"status": "rate_limited", "http_status": 429, "rows": 0}
                    return []
                raw = response.read(1_500_000)
            content_type = str(getattr(response, "headers", {}).get("Content-Type", ""))
            value = json.loads(raw.decode("utf-8")) if "json" in content_type or raw.lstrip().startswith((b"{", b"[")) else raw.decode("utf-8", "replace")
            self.store.cache_value(source, query, value)
            self.contributed.add(source)
            self.status[source] = {"status": "ok", "http_status": int(getattr(response, "status", 200)), "rows": len(value) if isinstance(value, list) else None}
            return value
        except urllib.error.HTTPError as exc:
            detail = f"HTTP {exc.code} {exc.reason}"
            self.errors[source] = detail
            self.status[source] = {"status": "error", "http_status": exc.code, "error": detail, "rows": 0}
            return []
        except Exception as exc:
            detail = f"{type(exc).__name__}: {str(exc)[:160]}"
            self.errors[source] = detail
            self.status[source] = {"status": "error", "error": detail, "rows": 0}
            return []

    def semantic_scholar(self, query: str) -> list[dict[str, str]]:
        url = "https://api.semanticscholar.org/graph/v1/paper/search?" + urllib.parse.urlencode({"query": query, "limit": 4, "fields": "title,abstract,year,venue,openAccessPdf,url"})
        data = self._get("semantic_scholar", query, url)
        rows = data.get("data", []) if isinstance(data, dict) else []
        return [{"source": "semantic_scholar", "title": _clean(row.get("title")), "abstract": _clean(row.get("abstract")), "year": str(row.get("year") or ""), "url": _clean((row.get("openAccessPdf") or {}).get("url") or row.get("url"))} for row in rows if isinstance(row, dict) and _clean(row.get("title"))]

    def pubmed(self, query: str) -> list[dict[str, str]]:
        search_url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?" + urllib.parse.urlencode({"db": "pubmed", "term": query, "retmode": "json", "retmax": 4})
        found = self._get("pubmed-search", query, search_url)
        ids = found.get("esearchresult", {}).get("idlist", []) if isinstance(found, dict) else []
        if not ids:
            return []
        fetch_query = query + "|" + ",".join(ids)
        xml = self._get("pubmed", fetch_query, "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?" + urllib.parse.urlencode({"db": "pubmed", "id": ",".join(ids), "retmode": "xml"}))
        try:
            root = ET.fromstring(xml) if isinstance(xml, str) else None
        except ET.ParseError:
            return []
        rows = []
        for article in root.findall(".//PubmedArticle") if root is not None else []:
            title = _clean("".join(article.findtext(".//ArticleTitle", default="")))
            abstract = _clean(" ".join(node.text or "" for node in article.findall(".//AbstractText")))
            pmid = _clean(article.findtext(".//PMID", default=""))
            rows.append({"source": "pubmed", "title": title, "abstract": abstract, "year": "", "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"})
        if rows:
            self.contributed.add("pubmed")
        return rows

    def arxiv(self, query: str) -> list[dict[str, str]]:
        url = "https://export.arxiv.org/api/query?" + urllib.parse.urlencode({"search_query": f"all:{query}", "start": 0, "max_results": 4})
        xml = self._get("arxiv", query, url)
        try:
            root = ET.fromstring(xml) if isinstance(xml, str) else None
        except ET.ParseError:
            return []
        rows = []
        for entry in root.findall("{http://www.w3.org/2005/Atom}entry") if root is not None else []:
            title = _clean(entry.findtext("{http://www.w3.org/2005/Atom}title", default=""))
            abstract = _clean(entry.findtext("{http://www.w3.org/2005/Atom}summary", default=""))
            link = next((item.attrib.get("href", "") for item in entry.findall("{http://www.w3.org/2005/Atom}link") if item.attrib.get("rel") == "alternate"), "")
            rows.append({"source": "arxiv", "title": title, "abstract": abstract, "year": "", "url": link})
        return rows

    def wikipedia(self, query: str) -> list[dict[str, str]]:
        rows: list[dict[str, str]] = []
        for language in ("en", "my"):
            url = f"https://{language}.wikipedia.org/w/api.php?" + urllib.parse.urlencode({"action": "query", "list": "search", "srsearch": query, "srlimit": 2, "format": "json", "utf8": 1})
            data = self._get(f"wikipedia-{language}", query, url)
            hits = data.get("query", {}).get("search", []) if isinstance(data, dict) else []
            for hit in hits[:2]:
                title = _clean(hit.get("title"))
                summary_url = f"https://{language}.wikipedia.org/api/rest_v1/page/summary/{urllib.parse.quote(title)}"
                summary = self._get(f"wikipedia-summary-{language}", title, summary_url)
                if isinstance(summary, dict) and title:
                    rows.append({"source": "wikipedia", "title": title, "abstract": _clean(summary.get("extract")), "year": "", "url": _clean(summary.get("content_urls", {}).get("desktop", {}).get("page"))})
        if rows:
            self.contributed.add("wikipedia")
        return rows

    def gather(self, queries: list[str]) -> list[dict[str, str]]:
        records: list[dict[str, str]] = []
        for query in queries[:5]:
            for fetch in (self.semantic_scholar, self.pubmed, self.arxiv, self.wikipedia):
                records.extend(fetch(query))
        return records


def _stub_queries(idea: dict[str, Any]) -> list[str]:
    return ["why people repeat fearful behavior psychology", "famous experiment fear and habit", "surprising statistics about decision making", "Myanmar daily life comparison"]


def _validate_ingredients(values: Any) -> list[dict[str, str]]:
    if isinstance(values, dict):
        values = values.get("ingredients")
    if not isinstance(values, list):
        raise SourcePackError("ပါဝင်ပစ္စည်းများ၏ ပုံစံ မမှန်ကန်ပါ။")
    output = []
    for value in values:
        if not isinstance(value, dict) or any(not isinstance(value.get(field), str) or not value[field].strip() for field in PACK_FIELDS) or value["kind"] not in INGREDIENT_KINDS:
            raise SourcePackError("ပါဝင်ပစ္စည်းအချက်အလက် မပြည့်စုံပါ။")
        output.append({field: value[field].strip() for field in PACK_FIELDS})
    if not output:
        raise SourcePackError("ပါဝင်ပစ္စည်း မရရှိပါ။")
    return output[:20]


class SourcePackEngine:
    def __init__(self, idea_store: IdeaStore, pack_store: SourcePackStore, config: dict[str, Any], provider: Any = None, fetcher: OpenSourceFetcher | None = None):
        self.idea_store, self.pack_store, self.config, self.provider = idea_store, pack_store, config, provider
        self.fetcher = fetcher or OpenSourceFetcher(pack_store)

    def _idea(self, idea_id: str) -> dict[str, Any]:
        _, idea = self.idea_store.find_idea(idea_id)
        return idea

    def build(self, idea_id: str) -> dict[str, Any]:
        idea = self._idea(idea_id)
        old = None
        try:
            old = self.pack_store.get(idea_id)
        except FileNotFoundError:
            pass
        if self.config.get("stub_mode", True):
            queries = _stub_queries(idea)
            records = [{"source": "semantic_scholar", "title": "Fear and habit", "abstract": "People can repeat actions that reduce uncertainty.", "url": "https://example.org/fear-habit"}, {"source": "wikipedia", "title": "Decision making", "abstract": "Small choices can be shaped by context and emotion.", "url": "https://en.wikipedia.org/wiki/Decision-making"}]
            ingredients = [{"text_my": "ကြောက်စိတ်ကို လျှော့ချဖို့ လူတစ်ယောက်က မလိုချင်တဲ့အလုပ်ကိုတောင် ထပ်လုပ်မိနိုင်တယ်။", "kind": "human_scene", "source_title": "Fear and habit", "source_url": "https://example.org/fear-habit"}, {"text_my": "ဆုံးဖြတ်ချက်သေးသေးလေးတွေမှာ အခြေအနေနဲ့ စိတ်ခံစားချက်က အဖြေကို ပြောင်းလဲနိုင်တယ်။", "kind": "surprising_fact", "source_title": "Decision making", "source_url": "https://en.wikipedia.org/wiki/Decision-making"}]
            metadata = {"mode": "stub", "sources_contributed": ["semantic_scholar", "wikipedia"], "source_errors": {}}
        else:
            llm = LLM(self.pack_store, config=self.config, provider=self.provider)
            query_prompt = f"Turn this Burmese idea into 3-5 short English research queries covering different angles. Return JSON {{\"queries\":[\"...\"]}}. IDEA: {idea.get('title_my')} {idea.get('hook_my')} {idea.get('angle_my')}"
            query_result = llm.generate("source-pack", "source_pack_queries", query_prompt, grounded=False, json_mode=True, job_type="bulk", max_output_tokens=1200, thinking_budget=0)
            try:
                queries = json.loads(query_result.text).get("queries", [])
                queries = [item.strip() for item in queries if isinstance(item, str) and item.strip()][:5]
                if not 3 <= len(queries) <= 5:
                    raise ValueError
            except (ValueError, TypeError, json.JSONDecodeError):
                repair = llm.generate("source-pack", "source_pack_queries_repair", query_prompt + " Return valid JSON only.", grounded=False, json_mode=True, job_type="bulk", max_output_tokens=1200, thinking_budget=0)
                try:
                    queries = [item.strip() for item in json.loads(repair.text).get("queries", []) if isinstance(item, str) and item.strip()][:5]
                except (ValueError, TypeError, json.JSONDecodeError) as exc:
                    raise SourcePackError("ရှာဖွေရန် မေးခွန်းများ မဖန်တီးနိုင်ပါ။") from exc
            records = self.fetcher.gather(queries)
            model_only = not records
            material = json.dumps(records[:30], ensure_ascii=False)[:50000]
            idea_context = json.dumps({key: idea.get(key, "") for key in ("title_my", "hook_my", "angle_my")}, ensure_ascii=False)
            extract_prompt = f"Extract 12-20 concrete Burmese ingredients from these source notes. Preserve strange specific details; do not smooth them into generic statements. No fact-checking. Return JSON with ingredients, each with text_my, kind (surprising_fact|human_scene|number|twist|myanmar_angle), source_title, source_url."
            if model_only:
                extract_prompt += f" All sources were unavailable, so use only this chosen idea as creative context and mark source_title as 'Chosen idea' and source_url as 'idea-only'. Generate useful concrete human scenes, numbers only when framed as an idea, twists, and Myanmar angles rather than refusing. IDEA: {idea_context}"
            else:
                extract_prompt += f" NOTES: {material}"
            result = llm.generate("source-pack", "source_pack_extract", extract_prompt, grounded=False, json_mode=True, job_type="bulk", max_output_tokens=7000, thinking_budget=0)
            try:
                ingredients = _validate_ingredients(json.loads(result.text))
            except (SourcePackError, ValueError, TypeError, json.JSONDecodeError):
                repair = llm.generate("source-pack", "source_pack_extract_repair", extract_prompt + " Return valid JSON only.", grounded=False, json_mode=True, job_type="bulk", max_output_tokens=7000, thinking_budget=0)
                try:
                    ingredients = _validate_ingredients(json.loads(repair.text))
                except (SourcePackError, ValueError, TypeError, json.JSONDecodeError) as exc:
                    raise SourcePackError("ပါဝင်ပစ္စည်းများ မဖန်တီးနိုင်ပါ။") from exc
            metadata = {"mode": "live", "model_only": model_only, "sources_contributed": sorted(self.fetcher.contributed), "source_errors": self.fetcher.errors, "source_status": getattr(self.fetcher, "status", {})}
        prior = {item.get("text_my"): bool(item.get("selected")) for item in (old or {}).get("ingredients", []) if isinstance(item, dict)}
        for ingredient in ingredients:
            ingredient["selected"] = prior.get(ingredient["text_my"], False)
        pack = {"idea_id": idea_id, "created_at": (old or {}).get("created_at", _now()), "updated_at": _now(), "idea": {key: idea.get(key, "") for key in ("id", "title_my", "hook_my", "angle_my")}, "queries": queries, "metadata": metadata, "ingredients": ingredients, "selection_preserved": bool(old)}
        return self.pack_store.save(pack)

    def select(self, idea_id: str, selected_ids: list[int] | None = None, selected_texts: list[str] | None = None) -> dict[str, Any]:
        pack = self.pack_store.get(idea_id)
        selected_ids = selected_ids or []
        selected_texts = set(selected_texts or [])
        for index, ingredient in enumerate(pack.get("ingredients", [])):
            ingredient["selected"] = index in selected_ids or ingredient.get("text_my") in selected_texts
        pack["updated_at"] = _now()
        return self.pack_store.save(pack)
