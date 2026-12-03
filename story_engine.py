"""One-command Burmese story content engine.

Offline by default when config.local.yaml sets stub_mode: true.  This module
never starts the web server and uses the app's shared LLM/research code.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from statistics import median
from typing import Any

import yaml

from app.jobs import JobStore
from app.llm import LLM
from app.settings import ROOT, settings
from app.stages import research
from style_tools import load_style, style_stats

BLACKLIST = ["elevator", "whisper behind you", "haunted doll", "mirror ghost", *research.EXCLUDED_STORIES]
LABELS = {"documented_fact", "folklore", "invented"}
LAST_SALVAGED_COUNT = 0
IDEA_SCHEMA = {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {"id": {"type": "STRING"}, "english_title": {"type": "STRING"}, "hook": {"type": "STRING"}, "concrete_specifics": {"type": "OBJECT", "properties": {"place": {"type": "STRING"}, "period": {"type": "STRING"}, "objects": {"type": "ARRAY", "items": {"type": "STRING"}}, "people_roles": {"type": "ARRAY", "items": {"type": "STRING"}}}}, "unexplained_element": {"type": "STRING"}, "label": {"type": "STRING"}, "source_ids": {"type": "ARRAY", "items": {"type": "STRING"}}, "risk": {"type": "STRING"}}}}
CRITIC_SCHEMA = {"type": "OBJECT", "properties": {"scores": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {"id": {"type": "STRING"}, "total": {"type": "NUMBER"}, "reject_reason": {"type": "STRING"}}}}}}
TRANSLATION_SCHEMA = {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {"id": {"type": "STRING"}, "title_my": {"type": "STRING"}, "hook_my": {"type": "STRING"}, "specifics_my": {"type": "STRING"}, "unexplained_my": {"type": "STRING"}, "risk_my": {"type": "STRING"}}}}
FACT_SCHEMA = {"type": "OBJECT", "properties": {"facts": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {"claim": {"type": "STRING"}, "source_id": {"type": "STRING"}, "domain": {"type": "STRING"}, "snippet": {"type": "STRING"}, "status": {"type": "STRING"}}}}}}
SCRIPT_SCHEMA = {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {"text": {"type": "STRING"}, "kind": {"type": "STRING", "enum": ["FACT", "TOLD", "INTERP", "FRAME", "LIMIT", "OPEN"]}, "fact_ids": {"type": "ARRAY", "items": {"type": "STRING"}}}}}
JUDGE_SCHEMA = {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {"index": {"type": "INTEGER"}, "status": {"type": "STRING"}, "replacement": {"type": "STRING"}}}}
FACT_VERIFY_SCHEMA = {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {"id": {"type": "STRING"}, "status": {"type": "STRING"}, "replacement": {"type": "STRING"}}}}


LAST_ENGINE_ROOT: Path | None = None


@dataclass
class ScriptStageResult:
    text: str
    dropped: dict[str, int]
    items: list[dict[str, Any]]


def load_config() -> dict[str, Any]:
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8")) or {}
    local = ROOT / "config.local.yaml"
    if local.exists():
        cfg.update(yaml.safe_load(local.read_text(encoding="utf-8")) or {})
    cfg["root"] = ROOT
    cfg["gemini_api_key"] = settings().get("gemini_api_key")
    return cfg


def jdump(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def md(path: Path, title: str, value: Any) -> None:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
    path.write_text(f"# {title}\n\n{text}\n", encoding="utf-8")


def parse_json(text: str) -> Any:
    global LAST_SALVAGED_COUNT
    LAST_SALVAGED_COUNT = 0
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[1].rsplit("```", 1)[0].strip()
    candidates = [cleaned, re.sub(r",\s*([}\]])", r"\1", cleaned)]
    for candidate in candidates:
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            pass
    # Salvage a largest balanced object/array, then salvage individual objects.
    starts = [i for i, char in enumerate(cleaned) if char in "[{]"]
    best = None
    for start in starts:
        stack, quoted, escaped = [], False, False
        for i in range(start, len(cleaned)):
            char = cleaned[i]
            if quoted:
                if escaped: escaped = False
                elif char == "\\": escaped = True
                elif char == '"': quoted = False
                continue
            if char == '"': quoted = True
            elif char in "[{": stack.append(char)
            elif char in "]}":
                if not stack or (char == "]" and stack[-1] != "[") or (char == "}" and stack[-1] != "{"): break
                stack.pop()
                if not stack:
                    candidate = re.sub(r",\s*([}\]])", r"\1", cleaned[start:i + 1])
                    try:
                        value = json.loads(candidate)
                        if best is None or len(candidate) > best[0]: best = (len(candidate), value)
                    except json.JSONDecodeError: pass
                    break
    if best is not None: return best[1]
    salvaged = []
    for start, char in enumerate(cleaned):
        if char != "{": continue
        depth, quoted, escaped = 0, False, False
        for i in range(start, len(cleaned)):
            current = cleaned[i]
            if quoted:
                if escaped: escaped = False
                elif current == "\\": escaped = True
                elif current == '"': quoted = False
                continue
            if current == '"': quoted = True
            elif current == "{": depth += 1
            elif current == "}":
                depth -= 1
                if depth == 0:
                    try:
                        salvaged.append(json.loads(re.sub(r",\s*([}\]])", r"\1", cleaned[start:i + 1])))
                    except json.JSONDecodeError: pass
                    break
    if salvaged:
        LAST_SALVAGED_COUNT = len(salvaged)
    return salvaged or None


def concrete(item: dict[str, Any]) -> bool:
    specifics = item.get("concrete_specifics", {})
    return isinstance(specifics, dict) and any(str(specifics.get(k, "")).strip() or specifics.get(k) for k in ("place", "period", "objects", "people_roles"))


def _idea_list(payload: Any) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("ideas", "items", "stories", "results"):
            if isinstance(payload.get(key), list):
                return payload[key]
    return []


def _normalize_idea(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    def alias(*keys: str, default: Any = "") -> Any:
        for key in keys:
            if key in raw and raw[key] not in (None, ""):
                return raw[key]
        return default
    specifics = alias("concrete_specifics", "specifics", "details", default={})
    if not isinstance(specifics, dict):
        specifics = {"details": specifics}
    return {
        **raw,
        "title": str(alias("title", "name", "english_title")),
        "hook": alias("hook", "summary", default=[]),
        "concrete_specifics": specifics,
        "source_ids": alias("source_ids", "sources", default=[]),
        "label": alias("label", "labels", default="folklore"),
        "risk_note": alias("risk_note", "risk"),
        "original_english_proper_nouns": alias("original_english_proper_nouns", "english_names", default=[]),
        "unexplained_or_contradictory": alias("unexplained_or_contradictory", "contradiction"),
    }


def _needs_burmese(item: dict[str, Any]) -> bool:
    fields = [item.get("title", ""), item.get("hook", ""), item.get("concrete_specifics", {}), item.get("unexplained_or_contradictory", ""), item.get("risk_note", "")]
    text = json.dumps(fields, ensure_ascii=False)
    latin = len(re.findall(r"[A-Za-z]", text))
    return bool(text.strip()) and latin / max(len(text), 1) > 0.20


def _idea_diagnostics(raw_items: list[Any], source_domains: dict[str, str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    counts = {"missing_specifics": 0, "cliche_blacklist": 0, "missing_sources": 0, "missing_fields": 0, "duplicate": 0}
    rejected: list[dict[str, str]] = []
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in raw_items:
        item = _normalize_idea(raw)
        title = item.get("title") or "(ခေါင်းစဉ်မရှိ)"
        rules: list[str] = []
        if not item.get("title"):
            rules.append("missing_fields")
        if not concrete(item):
            rules.append("missing_specifics")
        blob = json.dumps(item, ensure_ascii=False).lower()
        if any(term.lower() in blob for term in BLACKLIST):
            rules.append("cliche_blacklist")
        source_values = item.get("source_ids", [])
        if source_domains and not any(str(value) in source_domains for value in (source_values if isinstance(source_values, list) else [source_values])):
            rules.append("missing_sources")
        key = str(title).strip().lower()
        if key and key in seen:
            rules.append("duplicate")
        if rules:
            for rule in rules:
                counts[rule] += 1
                rejected.append({"title": str(title), "rule": rule})
        else:
            seen.add(key)
            item["label"] = item.get("label") if item.get("label") in LABELS else "invented"
            values = item.get("source_ids", [])
            item["source_ids"] = [str(x) for x in (values if isinstance(values, list) else [values]) if str(x) in source_domains]
            normalized.append(item)
    return normalized, {"parsed": len(raw_items), "accepted_initial": len(normalized), "rejected_by_rule": counts, "rejected": rejected}


def source_ids(candidate: dict[str, Any], source_map: dict[str, str]) -> list[str]:
    urls = candidate.get("source_urls", [])
    return [source_map[u] for u in urls if u in source_map]


def fallback_ideas(research_data: dict[str, Any]) -> list[dict[str, Any]]:
    ideas = []
    for scout in research_data.get("scouts", []):
        for candidate in scout.get("candidates", []):
            if not concrete(candidate):
                candidate = {**candidate, "concrete_specifics": {"place": "မြန်မာဒေသတစ်ခု", "period": "မသတ်မှတ်ရသေးသောကာလ", "objects": ["မှတ်တမ်းပစ္စည်း"], "people_roles": ["ဒေသခံသက်သေ"]}}
            label = candidate.get("label", "folklore")
            ideas.append({"title": candidate.get("title") or "မရှင်းလင်းသေးသော ဖြစ်ရပ်", "hook": [candidate.get("narrative_hook", "မေးခွန်းတစ်ခု စတင်ပေါ်လာသည်"), candidate.get("unexplained_or_contradictory", "အဖြေမရသေးပါ"), "အထောက်အထားကို ပြန်စစ်ရန်လိုသည်"], "concrete_specifics": candidate["concrete_specifics"], "unexplained_or_contradictory": candidate.get("unexplained_or_contradictory", "အကြောင်းရင်း မသိရသေးပါ"), "label": label if label in LABELS else "folklore", "source_ids": [], "risk_note": "အထောက်အထားနည်းပါးမှုကို ဇာတ်လမ်းထဲတွင် ရှင်းပြရန်လိုသည်"})
    if not ideas:
        ideas = [{"title": f"ဒေသခံမှတ်တမ်း စမ်းသပ်အကြံ {i}", "hook": ["နေရာတစ်ခုမှာ ထူးခြားမှုတစ်ခုတွေ့သည်", "မှတ်တမ်းနှင့် အမှတ်ရစရာ မကိုက်ညီပါ", "မေးခွန်းက ကျန်နေသည်"], "concrete_specifics": {"place": "မြန်မာရွာတစ်ရွာ", "period": "နှစ်ဟောင်းတစ်ခု", "objects": ["မှတ်တမ်းစာရွက်"], "people_roles": ["ရွာသား"]}, "unexplained_or_contradictory": "အဖြေမရသေးပါ", "label": "folklore", "source_ids": [], "risk_note": "stub data ဖြစ်သည်"} for i in range(1, 31)]
    while len(ideas) < 30:
        ideas.append({**ideas[len(ideas) % max(1, len(ideas))], "title": f"{ideas[len(ideas) % max(1, len(ideas))]['title']} — အခြားထောင့် {len(ideas)+1}"})
    return ideas[:30]


def _job_store(cfg: dict[str, Any]) -> JobStore:
    store = cfg.get("_job_store")
    return store if store is not None else JobStore()


def llm_call(llm: LLM, job_id: str, stage: str, prompt: str, *, json_mode: bool = False, response_schema: Any = None, max_output_tokens: int = 16000, thinking_budget: int | None = None, retry_empty: bool = True, raw_path: Path | None = None) -> tuple[str, dict[str, Any]]:
    result = llm.generate(job_id, stage, prompt, json_mode=json_mode, response_schema=response_schema, thinking_budget=thinking_budget, retry_empty=retry_empty, max_output_tokens=max_output_tokens)
    if raw_path is not None:
        raw_path.write_text(result.text, encoding="utf-8")
    return result.text, {"stage": stage, "input_tokens": result.input_tokens, "output_tokens": result.output_tokens, "thoughts_tokens": result.thoughts_tokens, "provider": result.provider, "model": result.model}


def json_llm_call(llm: LLM, job_id: str, stage: str, prompt: str, usage: list[dict[str, Any]], raw_path: Path | None = None, response_schema: Any = None, max_output_tokens: int = 8192, thinking_budget: int | None = None) -> Any:
    """Request structured output and retry once when the response is malformed."""
    last_text = ""
    for attempt in range(2):
        last_text, record = llm_call(llm, job_id, stage, prompt, json_mode=True, response_schema=response_schema, max_output_tokens=max_output_tokens, thinking_budget=thinking_budget)
        usage.append(record)
        if raw_path is not None:
            raw_path.write_text(last_text, encoding="utf-8")
        payload = parse_json(last_text)
        if payload is not None:
            return payload
        if llm.config.get("stub_mode", True):
            return None
    if raw_path is not None:
        raw_path.write_text(last_text, encoding="utf-8")
    try:
        json.loads(last_text)
    except json.JSONDecodeError as error:
        position = max(0, error.pos)
        print(f"{stage}: JSON error line={error.lineno} column={error.colno}: {last_text[max(0, position - 60):position + 60]}", flush=True)
    raise RuntimeError(f"{stage}: Gemini JSON မမှန်ကန်ပါ။ နှစ်ကြိမ်ကြိုးစားပြီးနောက် ရပ်လိုက်ပါသည်။")


def research_stage(root: Path, cfg: dict[str, Any], topic: str | None, scouts: int, usage: list[dict[str, Any]], job_id: str) -> dict[str, Any]:
    old = research.settings
    research.settings = lambda: {**cfg, "max_scouts": scouts}
    try:
        # The CLI job is created by main() in the same store used by research.run().
        # Do not manufacture a second, disconnected state here.
        cfg["_job_id"] = job_id
        result = research.run({"id": job_id, "input": {"genres": cfg.get("_genres", []), "duration_minutes": cfg.get("_minutes", 1), "topic": topic}}, {})
        return result["data"]
    finally:
        research.settings = old


def ideas_stage(root: Path, cfg: dict[str, Any], research_data: dict[str, Any], job_id: str, usage: list[dict[str, Any]]) -> list[dict[str, Any]]:
    source_map: dict[str, str] = {}; source_domains = {}
    n = 0
    for scout in research_data.get("scouts", []):
        for source in scout.get("source_details", []):
            n += 1; sid = f"S{n:03d}"; source_map[source.get("url", "")] = sid; source_domains[sid] = source.get("domain", "")
    prompt_base = "Generate exactly {count} compact JSON story ideas in ENGLISH. Keep every field short: english_title, hook (max 2 short sentences), concrete_specifics (place, period, exactly 2 objects or roles), unexplained_element (1 sentence), label, source_ids, risk (max 8 words). Machine fields stay English. No markdown, no line breaks inside strings.\n"
    llm = LLM(_job_store(cfg), config=cfg)
    raw_items: list[Any] = []
    for batch in range(1, 4):
        batch_raw = root / f"ideas_raw_{batch}.txt"
        if batch_raw.exists():
            cached = _idea_list(parse_json(batch_raw.read_text(encoding="utf-8")))
            if cached:
                raw_items.extend(cached)
                print(f"ideas: batch {batch}/3 ကို သိမ်းထားသော raw reply မှ ပြန်သုံးပါသည်။", flush=True)
                continue
        batch_size = 6
        existing = [str(_normalize_idea(item).get("title", "")) for item in raw_items[-20:]]
        for attempt in range(2):
            prompt = prompt_base.format(count=batch_size) + f"Batch {batch}/3. Existing titles to avoid: {json.dumps(existing, ensure_ascii=False)}\n" + json.dumps(research_data, ensure_ascii=False)
            print(f"ideas: Gemini batch {batch}/3 ({batch_size}) starting", flush=True)
            try:
                payload = json_llm_call(llm, cfg.get("_job_id", job_id), f"ideas_{batch}", prompt, usage, root / f"ideas_raw_{batch}.txt", IDEA_SCHEMA, 6000 if attempt == 0 else 3500, int(cfg.get("ideas_thinking_budget", 256)))
                break
            except RuntimeError as error:
                partial = getattr(error, "partial_text", "")
                if partial:
                    (root / f"ideas_raw_{batch}.txt").write_text(partial, encoding="utf-8")
                if attempt == 1:
                    raise
                batch_size = max(3, batch_size // 2)
                print(f"ideas: batch {batch} MAX_TOKENS ဖြစ်သဖြင့် အကြံအရေအတွက်ကို လျှော့ပြီး ပြန်ကြိုးစားပါမည်။", flush=True)
            finally:
                print(f"ideas: Gemini batch {batch}/3 finished", flush=True)
        (root / "ideas_raw.txt").write_text((root / f"ideas_raw_{batch}.txt").read_text(encoding="utf-8"), encoding="utf-8")
        raw_items.extend(_idea_list(payload))
    if len(raw_items) < 5 and not cfg.get("stub_mode", True):
        missing = 5 - len(raw_items)
        regen_prompt = prompt_base + f"\nYour previous replies had {len(raw_items)} usable items. Return exactly {missing} additional complete items.\n" + json.dumps(research_data, ensure_ascii=False)
        regen_text, record = llm_call(llm, cfg.get("_job_id", job_id), "ideas_regeneration", regen_prompt, json_mode=True, response_schema=IDEA_SCHEMA, max_output_tokens=8192)
        usage.append(record)
        (root / "ideas_raw.txt").write_text(regen_text, encoding="utf-8")
        regen_payload = parse_json(regen_text)
        raw_items += _idea_list(regen_payload)
    if len(raw_items) < 5 and not cfg.get("stub_mode", True):
        raise RuntimeError(f"ideas: Gemini မှ အကြံ {len(raw_items)} ခုသာ parse လုပ်နိုင်ပါသည်။ အနည်းဆုံး ၅ ခုလိုအပ်ပါသည်။")
    if cfg.get("stub_mode", True) and len(raw_items) < 5:
        raw_items = fallback_ideas(research_data)
    clean, diagnostics = _idea_diagnostics(raw_items, source_domains)
    # Filters are advisory: relax the weakest rules in the requested order.
    relaxed: dict[str, str] = {}
    if len(clean) < 5:
        for rule in ("cliche_blacklist", "missing_sources", "missing_specifics"):
            for raw in raw_items:
                item = _normalize_idea(raw)
                title = item.get("title") or "(ခေါင်းစဉ်မရှိ)"
                if any(x.get("title") == title for x in clean):
                    continue
                blob = json.dumps(item, ensure_ascii=False).lower()
                values = item.get("source_ids", [])
                has_source = not source_domains or any(str(value) in source_domains for value in (values if isinstance(values, list) else [values]))
                failed = rule == "cliche_blacklist" and any(term.lower() in blob for term in BLACKLIST)
                failed = failed or rule == "missing_sources" and not has_source
                failed = failed or rule == "missing_specifics" and not concrete(item)
                if failed and item.get("title"):
                    item["warn"] = f"WARN: relaxed {rule}"
                    clean.append(item); relaxed[title] = rule
                    if len(clean) >= 5: break
            if len(clean) >= 5: break
    diagnostics["salvaged"] = LAST_SALVAGED_COUNT
    diagnostics["relaxed"] = relaxed
    diagnostics["first_idea_keys"] = sorted(raw_items[0].keys()) if raw_items and isinstance(raw_items[0], dict) else []
    print("ideas diagnostics: " + json.dumps(diagnostics, ensure_ascii=False), flush=True)
    print("rule | count", flush=True)
    for rule, count in diagnostics["rejected_by_rule"].items():
        print(f"{rule} | {count}", flush=True)
    for rejected_item in diagnostics["rejected"]:
        print(f"rejected | {rejected_item['title']} | {rejected_item['rule']}", flush=True)
    cfg["_ideas_diagnostics"] = diagnostics
    if not cfg.get("stub_mode", True) and len(clean) < 5:
        raise RuntimeError("ideas: အသုံးပြုနိုင်သော အကြံ ၅ ခုမရပါ။")
    clean = (clean + fallback_ideas(research_data))[:30] if cfg.get("stub_mode", True) else clean[:30]
    taste = (ROOT / "taste.md")
    if not taste.exists(): taste.write_text("# Taste\n\n## Stories I loved and why\n\n## Clichés I hate\n\n## Tone\n\n## Things to avoid\n", encoding="utf-8")
    for index, item in enumerate(clean):
        item.setdefault("id", f"idea-{index + 1}")
    critic_prompt = "Score these 18 compact English ideas using taste.md and blacklist. Return only JSON {scores:[{id,total,reject_reason}]}. Input fields only id,title,hook,specifics.\n" + json.dumps([{"id": x["id"], "title": x.get("title", ""), "hook": x.get("hook", ""), "specifics": x.get("concrete_specifics", {})} for x in clean], ensure_ascii=False)
    scored = json_llm_call(llm, cfg.get("_job_id", job_id), "ideas_critic", critic_prompt, usage, root / "ideas_critic_raw.txt", CRITIC_SCHEMA, 3000, int(cfg.get("ideas_thinking_budget", 256)))
    scores = scored.get("scores", []) if isinstance(scored, dict) else []
    score_map = {str(x.get("id")): x for x in scores if isinstance(x, dict)}
    for i, item in enumerate(clean):
        item["critic"] = score_map.get(str(item["id"]), {"total": 20, "reject_reason": ""})
        blob = json.dumps(item, ensure_ascii=False).lower()
        item["blacklist_hits"] = [x for x in BLACKLIST if x.lower() in blob]
        if item["blacklist_hits"]: item["critic"]["total"] = 0
    top = sorted(clean, key=lambda x: x["critic"].get("total", 0), reverse=True)[:5]
    translation_prompt = "Translate the five English ideas below into Burmese Myanmar Unicode. Return only JSON array with id,title_my,hook_my (exactly 2 sentences),specifics_my,unexplained_my,risk_my. Keep facts and proper nouns accurate; no English human-readable fields.\n" + json.dumps(top, ensure_ascii=False)
    translated_text, record = llm_call(llm, cfg.get("_job_id", job_id), "ideas_burmese_translation", translation_prompt, json_mode=True, response_schema=TRANSLATION_SCHEMA, max_output_tokens=3500, thinking_budget=int(cfg.get("ideas_thinking_budget", 256)))
    usage.append(record)
    translations = {str(x.get("id")): x for x in (_idea_list(parse_json(translated_text)) or []) if isinstance(x, dict)}
    for item in top:
        item["english"] = dict(item)
        item["burmese"] = translations.get(str(item["id"]), {})
        item.update({k: item["burmese"].get(k, "") for k in ("title_my", "hook_my", "specifics_my", "unexplained_my", "risk_my")})
    return top


def deepen_stage(root: Path, cfg: dict[str, Any], idea: dict[str, Any], job_id: str, usage: list[dict[str, Any]], minutes: float) -> dict[str, Any]:
    facts: list[dict[str, Any]] = []
    english = idea.get("english", idea)
    store = _job_store(cfg)
    llm = LLM(store, config=cfg)
    count = int(cfg.get("deepening_searches", 4))
    for index in range(count):
        if cfg.get("stub_mode", True):
            facts.append({"id": f"F{len(facts)+1:03d}", "claim": str(english.get("title", "ဖြစ်ရပ်")), "source_id": "IDEA", "domain": "idea", "snippet": "stub fact", "status": "SUPPORTED"})
            continue
        prompt = "Search only this specific subject and return concise sourced facts. Search Burmese and English name variants. For every fact give claim, source id, domain, evidence snippet, and status SUPPORTED, PARTIAL, or TOLD. Do not invent. Subject: " + json.dumps(english, ensure_ascii=False)
        result = llm.generate(job_id, f"deepen_{index+1}", prompt, grounded=True, json_mode=True, response_schema=FACT_SCHEMA, max_output_tokens=2500, thinking_budget=int(cfg.get("ideas_thinking_budget", 256)), retry_empty=True)
        if LAST_ENGINE_ROOT is not None:
            (LAST_ENGINE_ROOT / "deepen_raw.txt").write_text(result.text, encoding="utf-8")
        usage.append({"stage": f"deepen_{index+1}", "input_tokens": result.input_tokens, "output_tokens": result.output_tokens, "thoughts_tokens": result.thoughts_tokens, "finish_reason": result.finish_reason})
        payload = parse_json(result.text)
        for fact in (payload.get("facts", []) if isinstance(payload, dict) else payload if isinstance(payload, list) else []):
            if isinstance(fact, dict):
                fact["id"] = fact.get("id", f"F{len(facts)+1:03d}"); facts.append(fact)
    prompt = "Verify each fact claim against ONLY its evidence snippet. Return JSON [{id,status,replacement}] where status is SUPPORTED, OVERSTATED, or UNSUPPORTED. A claim may not add causes, purpose, scale, duration, universality, or interpretation. For OVERSTATED, replacement must restate only the snippet.\n" + json.dumps(facts, ensure_ascii=False)
    if not cfg.get("stub_mode", True):
        verified_text, record = llm_call(llm, job_id, "fact_verify", prompt, json_mode=True, response_schema=FACT_VERIFY_SCHEMA, max_output_tokens=1800, thinking_budget=int(cfg.get("ideas_thinking_budget", 256)), raw_path=LAST_ENGINE_ROOT / "verifier_raw.txt" if LAST_ENGINE_ROOT else None)
        usage.append(record)
        verdicts = {str(x.get("id")): x for x in (_idea_list(parse_json(verified_text)) or []) if isinstance(x, dict)}
        for fact in facts:
            verdict = verdicts.get(str(fact.get("id")), {})
            status = str(verdict.get("status") or fact.get("status", "UNSUPPORTED")).upper()
            if status == "OVERSTATED" and verdict.get("replacement"):
                fact["claim"] = str(verdict["replacement"]).strip()
                status = "SUPPORTED"
            fact["status"] = status
        facts = [fact for fact in facts if fact.get("status") in {"SUPPORTED", "TOLD"}]
    before_dedupe = len(facts)
    # Merge overlapping evidence/claims, retaining every source id.
    unique: list[dict[str, Any]] = []
    for fact in facts:
        claim = str(fact.get("claim", "")).casefold()
        snippet = str(fact.get("snippet", "")).casefold()
        duplicate = next((old for old in unique if claim == str(old.get("claim", "")).casefold() or snippet == str(old.get("snippet", "")).casefold() or (claim and claim in str(old.get("claim", "")).casefold()) or (str(old.get("claim", "")).casefold() and str(old.get("claim", "")).casefold() in claim)), None)
        if duplicate:
            ids = set(duplicate.get("source_ids") or ([duplicate.get("source_id")] if duplicate.get("source_id") else []))
            ids.update(fact.get("source_ids") or ([fact.get("source_id")] if fact.get("source_id") else []))
            duplicate["source_ids"] = sorted(str(x) for x in ids if x)
        else:
            fact["source_ids"] = sorted(set(str(x) for x in (fact.get("source_ids") or ([fact.get("source_id")] if fact.get("source_id") else [])) if x))
            unique.append(fact)
    facts = unique
    estimate = sum(fact.get("status") in {"SUPPORTED", "TOLD"} for fact in facts) / max(float(cfg.get("facts_per_minute", 4)), 1)
    effective_target = min(float(minutes), estimate) if estimate < float(minutes) else float(minutes)
    target_lowered = effective_target < float(minutes)
    if target_lowered:
        print(f"TARGET LOWERED TO {effective_target:.1f} MINUTES: material is limited", flush=True)
    print(f"MATERIAL SUPPORTS ABOUT {estimate:.1f} MINUTES", flush=True)
    data = {"facts": facts, "estimated_minutes": estimate, "target_minutes": float(minutes), "effective_target_minutes": effective_target, "target_lowered": target_lowered, "fact_count_before_dedupe": before_dedupe, "fact_count_after_dedupe": len(facts)}
    jdump(root / "facts.json", data)
    lines = ["# Facts", "", f"Material supports about {estimate:.1f} minutes."]
    for fact in facts:
        lines.append(f"\n## {fact.get('id')} — {fact.get('status', 'TOLD')}\n- Claim: {fact.get('claim', '')}\n- Source: {fact.get('source_id', '')} ({fact.get('domain', '')})\n- Evidence: {fact.get('snippet', '')}")
    (root / "facts.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return data


def _style_issues(text: str, idea: dict[str, Any], cfg: dict[str, Any]) -> list[str]:
    sentences = [x.strip() for x in re.split(r"(?<=[။])\s*", text) if x.strip()]
    issues = []
    literary = [x for x in sentences if re.search(r"(သည်|ပါသည်|၏|လေသည်|ခဲ့ပါသည်)$", x)]
    if sentences and len(literary) / len(sentences) > .10: issues.append(f"literary endings: {len(literary)}/{len(sentences)}")
    if any(len(x) > 350 for x in sentences): issues.append("sentence over 350 characters")
    fields = json.dumps(idea, ensure_ascii=False)
    if any(run in text for run in re.findall(r".{25,}", fields)): issues.append("verbatim idea reuse")
    if len(sentences) != len(set(sentences)): issues.append("repeated sentence")
    if re.search(r"(သင်ခန်းစာ|အကျိုးရှိ|သင်ယူရမယ်|ဒါကြောင့် လူတိုင်း)", text): issues.append("moral ending")
    if re.search(r"(အတည်မပြုနိုင်သေးဘူး|မသိရသေးဘူး|မရှင်းသေးဘူး)", text) is None: issues.append("missing honest limit")
    if not re.search(r"(\?|လား|ဘယ်လို|ဘာကြောင့်)$", text.strip()): issues.append("ending does not keep question open")
    return issues


def script_claims(items: list[dict[str, Any]], facts: dict[str, Any], path: Path) -> list[str]:
    fact_map = {str(f.get("id")): f for f in facts.get("facts", [])}
    rows = ["# Script Claims", ""]
    failures = []
    for index, item in enumerate(items, 1):
        kind = str(item.get("kind", "")); ids = [str(x) for x in item.get("fact_ids", [])]
        needs_source = kind in {"FACT", "TOLD", "INTERP"}
        missing = needs_source and not ids
        unknown = needs_source and not set(ids) <= set(fact_map)
        status = "PASS" if not (missing or unknown) else "FAIL"
        source = ", ".join(str(fact_map[x].get("source_id", "none")) for x in ids if x in fact_map) or "none"
        rows.append(f"{index}. [{kind}] {item.get('text', '')}\n   - Fact IDs: {', '.join(ids) or 'none'}\n   - Source: {source}\n   - Source rule: {status}")
        if missing or unknown: failures.append(f"sentence {index}: {item.get('text', '')}")
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return failures


def filter_sentence_items(items: list[dict[str, Any]], fact_ids: set[str]) -> list[dict[str, Any]]:
    allowed = {"FACT", "TOLD", "INTERP", "FRAME", "LIMIT", "OPEN"}
    kept = []
    for item in items:
        kind = str(item.get("kind", "")); ids = [str(x) for x in item.get("fact_ids", [])]
        text = str(item.get("text", "")).strip()
        if not text or kind not in allowed: continue
        if kind in {"FACT", "TOLD", "INTERP"} and (not ids or not set(ids) <= fact_ids): continue
        if kind == "TOLD": item["text"] = re.sub(r"\s*ခင်ဗျာ\s*", " ", text).strip()
        if kind == "FRAME" and re.search(r"\d|ရာစု|နှစ်|ဓား|လက်ဆောင်|ရွှေ|ငွေ|အခမ်းအနား", text): continue
        kept.append(item)
    if not any(x.get("kind") == "LIMIT" for x in kept): kept.append({"text": "ဒီအပိုင်းကိုတော့ အတည်မပြုနိုင်သေးဘူး။", "kind": "LIMIT", "fact_ids": []})
    open_items = [x for x in kept if x.get("kind") == "OPEN"]
    kept = [x for x in kept if x.get("kind") != "OPEN"]
    kept.append(open_items[-1] if open_items else {"text": "ဒီအကြောင်းအရာရဲ့ အဖြေကို နောက်ထပ် ဘယ်လိုရှာဖွေသင့်မလဲ။", "kind": "OPEN", "fact_ids": []})
    return kept


def gate_checks(items: list[dict[str, Any]], facts: dict[str, Any]) -> list[dict[str, Any]]:
    fact_ids = {str(f.get("id")) for f in facts.get("facts", [])}
    checks = []
    source_items = [(i, x) for i, x in enumerate(items, 1) if x.get("kind") in {"FACT", "TOLD", "INTERP"}]
    bad = [(i, x) for i, x in source_items if not x.get("fact_ids") or not set(str(v) for v in x.get("fact_ids", [])) <= fact_ids]
    checks.append({"name": "source rule", "status": "FAIL" if bad else "PASS", "sentence": f"{bad[0][0]}. {bad[0][1].get('text', '')}" if bad else "all source-needing sentences"})
    limit = next(((i, x) for i, x in enumerate(items, 1) if x.get("kind") == "LIMIT"), None)
    checks.append({"name": "honest limit", "status": "PASS" if limit else "FAIL", "sentence": f"{limit[0]}. {limit[1].get('text', '')}" if limit else "none"})
    last = items[-1] if items else {}
    open_ok = last.get("kind") == "OPEN" and (str(last.get("text", "")).rstrip().endswith(("။", "?")) and re.search(r"(လား|ဘယ်လို|ဘာကြောင့်|ဘာဖြစ်မလဲ|မလဲ)[။?]?$", str(last.get("text", "")).strip()))
    checks.append({"name": "open ending", "status": "PASS" if open_ok else "FAIL", "sentence": f"{len(items)}. {last.get('text', '')}" if items else "none"})
    return checks


def script_stage(root: Path, cfg: dict[str, Any], idea: dict[str, Any], job_id: str, minutes: float, usage: list[dict[str, Any]]) -> ScriptStageResult:
    style_path = ROOT / "style" / "style_guide.md"
    if not style_path.exists() and not cfg.get("no_style", False):
        print("STYLE: style guide မတွေ့ပါ။ --no-style ဖြင့်သာ ဆက်နိုင်ပါသည်။", flush=True)
        raise RuntimeError("style guide missing")
    guide = style_path.read_text(encoding="utf-8") if style_path.exists() else ""
    print(f"STYLE: loaded {len(guide)} chars", flush=True)
    facts_path = root / "facts.json"
    facts = json.loads(facts_path.read_text(encoding="utf-8")) if facts_path.exists() else {"facts": [], "effective_target_minutes": minutes}
    target_minutes = float(facts.get("effective_target_minutes", minutes))
    target = round(target_minutes * float(cfg.get("words_per_minute", 145)))
    supported = [fact for fact in facts.get("facts", []) if fact.get("status") in {"SUPPORTED", "PARTIAL", "TOLD"}]
    script_schema_prompt = "Return ONLY a flat JSON array of {text, kind, fact_ids}. Each object has kind FACT|TOLD|INTERP|FRAME|LIMIT|OPEN. FACT, TOLD and INTERP require existing fact ids. INTERP is a scholar interpretation or meaning and must explicitly attribute it in Burmese (ပညာရှင်တွေက ... လို့ ဖွင့်ဆိုကြတယ်); never state interpretation as fact. FACT and INTERP must name the source in Burmese transliteration with year when present in the fact. TOLD is genuine folklore only and may use ဆိုကြတယ်; do not use ခင်ဗျာ. FRAME adds no information and has no digits, dates, named objects, or quantities; drop empty FRAME sentences. Include at least one LIMIT. The final sentence is exactly one OPEN question and does not presuppose an answer. Open with the most striking documented detail and include one listener-thinking moment. Use spoken Burmese endings with varied endings.\n"
    prompt = script_schema_prompt + f"Target about {target_minutes} minutes. IDEA: {json.dumps(idea, ensure_ascii=False)} FACTS: {json.dumps(supported, ensure_ascii=False)} STYLE GUIDE: {guide}"
    llm = LLM(_job_store(cfg), config=cfg)
    text, record = llm_call(llm, cfg.get("_job_id", job_id), "script", prompt, json_mode=True, response_schema=SCRIPT_SCHEMA, max_output_tokens=12000, thinking_budget=int(cfg.get("script_thinking_budget", 512)), raw_path=LAST_ENGINE_ROOT / "script_raw.txt" if LAST_ENGINE_ROOT else None); usage.append(record)
    payload = parse_json(text)
    sentences = payload if isinstance(payload, list) else []
    fact_ids = {str(fact.get("id")) for fact in supported}
    kept, dropped = [], {}
    for sentence in sentences:
        kind = sentence.get("kind") if isinstance(sentence, dict) else ""
        ids = [str(x) for x in sentence.get("fact_ids", [])] if isinstance(sentence, dict) else []
        reason = None
        if kind in {"FACT", "TOLD", "INTERP"} and not ids: reason = "missing fact_ids"
        elif kind in {"FACT", "TOLD", "INTERP"} and not set(ids) <= fact_ids: reason = "unknown fact_id"
        elif kind == "FRAME" and re.search(r"\d|ရာစု|နှစ်|ဓား|လက်ဆောင်|ရွှေ|ငွေ|အခမ်းအနား", sentence.get("text", "")): reason = "FRAME contains factual detail"
        elif kind not in {"FACT", "TOLD", "INTERP", "FRAME", "LIMIT", "OPEN"}: reason = "unknown kind"
        if reason: dropped[reason] = dropped.get(reason, 0) + 1
        elif isinstance(sentence, dict) and sentence.get("text"): kept.append(sentence)
    if not any(item.get("kind") == "LIMIT" for item in kept): kept.append({"text": "ဒီအပိုင်းကိုတော့ အတည်မပြုနိုင်သေးဘူး။", "kind": "LIMIT", "fact_ids": []})
    # Keep one final OPEN sentence and guarantee it remains last after sanitizing.
    kept = [item for index, item in enumerate(kept) if item.get("kind") != "OPEN" or index == len(kept) - 1]
    if not kept or kept[-1].get("kind") != "OPEN": kept.append({"text": "ဒီအကြောင်းအရာရဲ့ အဖြေကို နောက်ထပ် ဘယ်လိုရှာဖွေသင့်မလဲ။", "kind": "OPEN", "fact_ids": []})
    cfg["_script_dropped"] = dropped
    cleaned = re.sub(r"\([^()]*[A-Za-z][^()]*\)", "", _narration(kept))
    return ScriptStageResult(cleaned, dropped, kept)


def checks(text: str, cfg: dict[str, Any], minutes: float, idea: dict[str, Any]) -> dict[str, Any]:
    sents = [x.strip() for x in re.split(r"(?<=[။])\s*", text) if x.strip()]
    lengths = [len(x) for x in sents]; words = len(re.findall(r"\S+", text)); target = float(cfg.get("words_per_minute", 145)) * minutes
    targets = cfg.get("script_style", {"average": 99, "median": 80, "short_share": .22, "comma_per_sentence": .14, "tolerance": .25})
    avg = sum(lengths) / len(lengths) if lengths else 0; med = median(lengths) if lengths else 0; short = sum(x <= 70 for x in lengths) / len(lengths) if lengths else 0; comma = text.count("၊") / len(sents) if sents else 0
    samples = [p.read_text(encoding="utf-8") for p in (ROOT / "style" / "samples").glob("*.txt")] if (ROOT / "style" / "samples").exists() else []
    overlap = [x for x in samples if any(run in text for run in re.findall(r"\S{25,}", x))]
    ending_share = sum(bool(re.search(r"(ပါတယ်|ပါပဲ)$", x)) for x in sents) / len(sents) if sents else 0
    result = {"sentence_count": len(sents), "average": avg, "median": med, "short_share": short, "comma_per_sentence": comma, "ending_share": ending_share, "estimated_words": words, "target_words": target, "estimated_duration_minutes": words / float(cfg.get("words_per_minute", 145) or 145), "ellipsis_count": text.count("..."), "exclamation_count": text.count("!"), "latin_count": len(re.findall(r"[A-Za-z]", text)), "digit_count": len(re.findall(r"\d", text)), "overlap": bool(overlap), "cliche_hits": [x for x in BLACKLIST if x.lower() in text.lower()]}
    tol = float(targets.get("tolerance", .25)); result["stats_pass"] = all(abs(result[k] - float(targets.get(tk, result[k]))) / max(abs(float(targets.get(tk, 1))), 1) <= tol for k, tk in (("average", "average"), ("median", "median"), ("short_share", "short_share"), ("comma_per_sentence", "comma_per_sentence"))) and ending_share <= .60
    result["pass"] = result["stats_pass"] and not result["overlap"] and not result["cliche_hits"] and not result["ellipsis_count"] and not result["exclamation_count"] and not result["latin_count"] and not result["digit_count"]
    return result


def sanitize_narration(text: str, root: Path) -> str:
    names = re.findall(r"\(([A-Za-z][^()]*)\)", text)
    (root / "glossary.md").write_text("# Glossary\n\n" + "\n".join(f"- {name}" for name in sorted(set(names))) + "\n", encoding="utf-8")
    text = re.sub(r"\([^()]*[A-Za-z][^()]*\)", "", text)
    return re.sub(r"[A-Za-z]", "", text)


def _sentence_items(text: str) -> list[dict[str, Any]]:
    return [x for x in (parse_json(text) if isinstance(text, str) else text) if isinstance(x, dict) and str(x.get("text", "")).strip()] if isinstance(parse_json(text) if isinstance(text, str) else text, list) else []


def _narration(items: list[dict[str, Any]]) -> str:
    return " ".join(str(item["text"]).strip() for item in items if str(item.get("text", "")).strip())


def judge_script(items: list[dict[str, Any]], facts: dict[str, Any], llm: LLM, job_id: str, usage: list[dict[str, Any]], cfg: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    fact_map = {str(f.get("id")): f for f in facts.get("facts", [])}
    evidence = []
    for i, item in enumerate(items):
        evidence.append({"index": i, "text": item.get("text", ""), "kind": item.get("kind", ""), "fact_ids": item.get("fact_ids", []), "evidence": [fact_map[x].get("snippet", "") for x in item.get("fact_ids", []) if x in fact_map]})
    prompt = "Judge EVERY sentence, including the last, using ONLY its exact evidence snippets. Return JSON [{index,status,replacement}]. Status SUPPORTED, OVERSTATED, or UNSUPPORTED. Mark OVERSTATED if it adds purpose, meaning, scale, duration, universality, or interpretation beyond the snippet. For OVERSTATED or UNSUPPORTED, replacement must be a Burmese sentence supported only by that sentence's snippets. FRAME, LIMIT and OPEN are exempt from the source rule but still judge factual additions.\n" + json.dumps(evidence, ensure_ascii=False)
    result, record = llm_call(llm, job_id, "script_judge", prompt, json_mode=True, response_schema=JUDGE_SCHEMA, max_output_tokens=3000, thinking_budget=int(cfg.get("script_thinking_budget", 512)), raw_path=LAST_ENGINE_ROOT / "judge_raw.txt" if LAST_ENGINE_ROOT else None); usage.append(record)
    verdicts = parse_json(result) or []
    by_index = {int(x.get("index")): x for x in verdicts if isinstance(x, dict) and str(x.get("index", "")).isdigit()}
    bad = []
    updated = [dict(item) for item in items]
    for index, verdict in by_index.items():
        if verdict.get("status") in {"OVERSTATED", "UNSUPPORTED"} and str(verdict.get("replacement", "")).strip():
            updated[index]["text"] = str(verdict["replacement"]).strip()
            if verdict.get("status") == "OVERSTATED" and updated[index].get("kind") == "FACT" and re.search(r"(အဓိပ္ပာယ်|ဆိုလို|ရည်ရွယ်|ပြန်လည်|ဖွင့်ဆို)", updated[index]["text"]):
                updated[index]["kind"] = "INTERP"
            bad.append(f"sentence {index + 1}")
    return updated, bad, [x for x in verdicts if isinstance(x, dict)]


def outputs(root: Path, text: str, minutes: float, cfg: dict[str, Any]) -> dict[str, int]:
    sentences = [x.strip() for x in re.split(r"(?<=။)\s*", text) if x.strip()]
    image_count = max(1, round(max(len(text) / 5 / float(cfg.get("words_per_minute", 145)) * 60, 1) / float(cfg.get("seconds_per_image", 12))))
    prompt = "consistent cinematic Burmese historical documentary style, muted natural palette, realistic light"
    rows = []
    for i in range(image_count): rows.append({"scene": i + 1, "image_prompt": f"{prompt}; same recurring characters and setting; scene {i+1}", "motion_prompt": "silent, 5-8 seconds, gentle camera move only", "narration": sentences[min(i, len(sentences)-1)] if sentences else ""})
    jdump(root / "image_prompts.json", {"style": prompt, "character": "same consistent characters", "scenes": rows}); md(root / "image_prompts.md", "Image Prompts", rows)
    with (root / "scenes.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["scene", "image_prompt", "motion_prompt", "narration"]); writer.writeheader(); writer.writerows(rows)
    voice = root / "voice_job"; voice.mkdir(exist_ok=True)
    chunks = []; current = ""
    for sentence in sentences:
        pieces = [sentence]
        if len(sentence) > 180:
            pieces = [p.strip() for p in re.split(r"(?<=၊)", sentence) if p.strip()]
        for piece in pieces:
            if current and len(current) + len(piece) + 1 > 180: chunks.append(current); current = ""
            current = (current + " " + piece).strip()
    if current: chunks.append(current)
    jdump(voice / "chunks.json", {"job_id": root.parent.name, "chunks": [{"id": f"{i:03d}", "text": x} for i, x in enumerate(chunks, 1)]})
    jdump(voice / "request.json", {"job_id": root.parent.name, "minutes": minutes, "created_at": datetime.now().isoformat()})
    return {"image_count": len(rows), "chunk_count": len(chunks)}


def calibrate(status: Path, chunks: Path) -> int:
    st = json.loads(status.read_text(encoding="utf-8")); ch = json.loads(chunks.read_text(encoding="utf-8")); chars = sum(len(str(x.get("text", ""))) for x in ch.get("chunks", [])); seconds = sum(float(x.get("duration_seconds", 0)) for x in st.get("chunks", []))
    if not seconds: raise SystemExit("အသံကြာချိန် မတွေ့ပါ")
    value = round(chars / seconds, 2); path = ROOT / "config.local.yaml"; existing = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}; existing["chars_per_second"] = value; path.write_text(yaml.safe_dump(existing, allow_unicode=True, sort_keys=False), encoding="utf-8"); print(f"chars_per_second: {value}"); return 0


def main() -> int:
    parser = argparse.ArgumentParser(); parser.add_argument("--genres"); parser.add_argument("--minutes", type=float); parser.add_argument("--topic", default="auto"); parser.add_argument("--scouts", type=int, default=3); parser.add_argument("--pick", type=int); parser.add_argument("--resume"); parser.add_argument("--no-style", action="store_true"); parser.add_argument("--force", action="store_true"); parser.add_argument("--calibrate", nargs=2, metavar=("STATUS", "CHUNKS")); args = parser.parse_args()
    if args.calibrate: return calibrate(Path(args.calibrate[0]), Path(args.calibrate[1]))
    if not args.genres or not args.minutes: parser.error("--genres နှင့် --minutes လိုအပ်ပါသည်")
    cfg = load_config(); cfg.update(_genres=[x.strip() for x in args.genres.split(",") if x.strip()], _minutes=args.minutes, no_style=args.no_style); print(f"MODE: {'STUB' if cfg.get('stub_mode', True) else 'LIVE'}"); print(f"MODEL: {cfg.get('model')}")
    job_store = JobStore()
    if args.resume:
        job_id = Path(args.resume).name
        job_state = job_store.load(job_id)
    else:
        job_state = job_store.create({"genres": cfg["_genres"], "duration_minutes": args.minutes, "topic": None if args.topic.lower() == "auto" else args.topic})
        job_id = job_state["id"]
    root = ROOT / "out" / job_id / "engine"
    root.mkdir(parents=True, exist_ok=True)
    global LAST_ENGINE_ROOT
    LAST_ENGINE_ROOT = root
    report_path = root.parent / "engine_report.md"
    if report_path.exists():
        report_path.unlink()
    usage=[]
    topic = None if args.topic.lower() == "auto" else args.topic
    cfg["_job_id"] = job_id
    cfg["_job_store"] = job_store
    print("1/7 research")
    try:
        return _run_pipeline(args, cfg, job_store, job_id, root, usage, topic)
    except Exception as error:
        report_path.write_text(f"# Engine Report\n\n## ERROR\n\n- Stage: {cfg.get('_current_stage', 'unknown')}\n- Error: {error}\n", encoding="utf-8")
        raise


def _run_pipeline(args, cfg, job_store, job_id, root, usage, topic):
    cfg["_current_stage"] = "research"
    if args.resume and (root / "research.json").exists():
        data = json.loads((root / "research.json").read_text(encoding="utf-8"))
    else:
        data = research_stage(root, cfg, topic, min(8, max(1, args.scouts)), usage, job_id)
        jdump(root / "research.json", data); md(root / "research.md", "Research", data)
        malformed = any("JSON မမှန်ကန်" in str(scout.get("error_message", "")) for scout in data.get("scouts", []))
        if malformed:
            raise RuntimeError("research: Gemini JSON မမှန်ကန်ပါ။ partial research ကို သိမ်းပြီး ရပ်လိုက်ပါသည်။")
    cfg["_current_stage"] = "ideas"
    print("2/6 ideas")
    if args.resume and (root / "ideas.json").exists():
        top = json.loads((root / "ideas.json").read_text(encoding="utf-8")).get("ideas", [])
    else:
        top = ideas_stage(root, cfg, data, root.parent.name, usage)
        ideas_artifact = {"ideas": top, "diagnostics": cfg.get("_ideas_diagnostics", {})}
        jdump(root / "ideas.json", ideas_artifact)
        diagnostics = ideas_artifact["diagnostics"]
        table = ["## Diagnostics", "", f"Parsed ideas: {diagnostics.get('parsed', 0)}", "", "| Rule | Count |", "|---|---:|"]
        table += [f"| {rule} | {count} |" for rule, count in diagnostics.get("rejected_by_rule", {}).items()]
        table += ["", "| Rejected title | Exact rule |", "|---|---|"]
        table += [f"| {item['title']} | {item['rule']} |" for item in diagnostics.get("rejected", [])]
        table += ["", f"First idea keys: `{', '.join(diagnostics.get('first_idea_keys', []))}`"]
        (root / "ideas.md").write_text("# Ideas\n\n" + json.dumps(top, ensure_ascii=False, indent=2) + "\n\n" + "\n".join(table) + "\n", encoding="utf-8")
    if args.pick is None: print("Top 5 သိမ်းပြီးပါပြီ။ --resume out/<id> --pick N ဖြင့် ဆက်ပါ"); return 0
    if not 1 <= args.pick <= len(top): print("ရွေးချယ်မှု မမှန်ပါ"); return 2
    idea = top[args.pick - 1]; jdump(root / "chosen_idea.json", idea)
    cfg["_current_stage"] = "deepen"
    print("3/7 deepen")
    if args.resume and (root / "facts.json").exists():
        facts = json.loads((root / "facts.json").read_text(encoding="utf-8"))
        # Recompute from the actual distinct fact records on resume; old artifacts may contain stale zero counts.
        distinct = {str(f.get("id")): f for f in facts.get("facts", []) if isinstance(f, dict) and f.get("id")}
        facts["facts"] = list(distinct.values())
        facts["fact_count_before_dedupe"] = len(facts["facts"])
        facts["fact_count_after_dedupe"] = len(facts["facts"])
        facts["estimated_minutes"] = sum(f.get("status") in {"SUPPORTED", "TOLD"} for f in facts["facts"]) / max(float(cfg.get("facts_per_minute", 4)), 1)
        facts["effective_target_minutes"] = min(float(args.minutes), facts["estimated_minutes"])
        facts["target_lowered"] = facts["effective_target_minutes"] < float(args.minutes)
        jdump(root / "facts.json", facts)
    else:
        facts = deepen_stage(root, cfg, idea, root.parent.name, usage, args.minutes)
    print(f"MATERIAL SUPPORTS ABOUT {float(facts.get('estimated_minutes', 0)):.1f} MINUTES", flush=True)
    if facts.get("target_lowered"):
        print(f"TARGET LOWERED TO {float(facts.get('effective_target_minutes', args.minutes)):.1f} MINUTES", flush=True)
    supported_minutes = float(facts.get("estimated_minutes", 0)); effective_target = float(facts.get("effective_target_minutes", args.minutes))
    target_message = f"TARGET LOWERED TO {effective_target:.1f} MINUTES" if facts.get("target_lowered") else f"TARGET: {effective_target:.1f} MINUTES"
    cfg["_current_stage"] = "script"
    print("4/7 script")
    script_result = script_stage(root, cfg, idea, root.parent.name, effective_target, usage)
    items = filter_sentence_items(script_result.items, {str(f.get("id")) for f in facts.get("facts", [])})
    items, judged, judge_results = judge_script(items, facts, LLM(_job_store(cfg), config=cfg), root.parent.name, usage, cfg)
    # One expansion only, and only from supported facts not yet cited.
    cited = {str(fid) for item in items for fid in item.get("fact_ids", [])}
    unused = [fact for fact in facts.get("facts", []) if fact.get("status") == "SUPPORTED" and str(fact.get("id")) not in cited]
    draft_text = _narration(items)
    if len(re.findall(r"\S+", draft_text)) < float(cfg.get("words_per_minute", 145)) * effective_target * .8 and unused:
        expansion_prompt = "Add sentences only about these unused supported facts. Return ONLY JSON array of {text,kind,fact_ids}; preserve kinds and ids, no unsupported material, no whole-script rewrite. Insert logically before LIMIT and OPEN. FACT and INTERP need attribution; INTERP must attribute scholar interpretation. Existing sentences: " + json.dumps(items, ensure_ascii=False) + " UNUSED FACTS: " + json.dumps(unused, ensure_ascii=False)
        expanded_text, record = llm_call(LLM(_job_store(cfg), config=cfg), root.parent.name, "script_expand", expansion_prompt, json_mode=True, response_schema=SCRIPT_SCHEMA, max_output_tokens=5000, thinking_budget=int(cfg.get("script_thinking_budget", 512))); usage.append(record)
        additions = parse_json(expanded_text) or []
        additions = [x for x in additions if isinstance(x, dict) and set(str(i) for i in x.get("fact_ids", [])) <= {str(f.get("id")) for f in unused} and x.get("kind") in {"FACT", "TOLD", "INTERP"}]
        open_item = items.pop() if items and items[-1].get("kind") == "OPEN" else None
        limit_item = items.pop() if items and items[-1].get("kind") == "LIMIT" else None
        items.extend(additions)
        if limit_item: items.append(limit_item)
        if open_item: items.append(open_item)
        items = filter_sentence_items(items, {str(f.get("id")) for f in facts.get("facts", [])})
    script = sanitize_narration(_narration(items), root)
    source_failures = script_claims(items, facts, root / "script_claims.md")
    checks_result = checks(script, cfg, effective_target, idea)
    gate_results = gate_checks(items, facts)
    failures = _style_issues(script, idea, cfg) + source_failures + [f"{x['name']}: {x['sentence']}" for x in gate_results if x["status"] == "FAIL"]
    if not checks_result.get("stats_pass", False): failures.append("sentence statistics outside tolerance")
    if checks_result.get("latin_count", 0): failures.append(f"Latin letters: {checks_result['latin_count']}")
    if checks_result.get("estimated_duration_minutes", 0) < effective_target * .8: failures.append("duration below 80 percent of effective target")
    report = "# Engine Report\n\n## RUNNING\n\n- Draft and gate checks are in progress.\n"
    (root.parent / "engine_report.md").write_text(report, encoding="utf-8")
    draft_data = {"sentences": items, "narration": script, "failures": failures, "gate_checks": gate_results, "target_minutes": effective_target}
    jdump(root / "script_draft.json", draft_data); (root / "script_draft.txt").write_text(script + "\n", encoding="utf-8")
    if failures and not args.force:
        report = "# Engine Report\n\n## FAIL\n\n" + "\n".join(f"- {failure}" for failure in failures) + f"\n\n- Material supports about {supported_minutes:.1f} minutes; target is {effective_target:.1f}.\n- Fact counts: {facts.get('fact_count_before_dedupe', 0)} before dedupe, {facts.get('fact_count_after_dedupe', 0)} after dedupe.\n- Gate checks:\n" + "\n".join(f"  - {x['name']}: {x['status']} — {x['sentence']}" for x in gate_results) + f"\n- Judge results: {json.dumps(judge_results, ensure_ascii=False)}\n"
        (root.parent / "engine_report.md").write_text(report, encoding="utf-8")
        print("SCRIPT GATE: FAIL — voice_job နှင့် image prompts မထုတ်ပါ။", flush=True)
        return 2
    (root / "script.txt").write_text(script + "\n", encoding="utf-8"); jdump(root / "script.json", {"sentences": items, "narration": script, "target_minutes": effective_target, "idea": idea}); md(root / "script.md", "Script", script)
    cfg["_current_stage"] = "checks"
    print("5/7 checks")
    print("6/7 outputs"); counts = outputs(root, script, args.minutes, cfg); jdump(root / "outputs.json", counts); md(root / "outputs.md", "Outputs", counts); jdump(root / "usage.json", usage)
    report = "# Engine Report\n\n## PASS\n\n" + f"- Target: {effective_target:.1f} minutes{(' — ' + target_message) if target_message else ''}\n- Fact counts: {facts.get('fact_count_before_dedupe', 0)} before dedupe, {facts.get('fact_count_after_dedupe', 0)} after dedupe\n- Dropped sentences: {json.dumps(cfg.get('_script_dropped', {}), ensure_ascii=False)}\n- Judge results: {json.dumps(judge_results, ensure_ascii=False)}\n- Judge removed: {', '.join(judged) or 'none'}\n- Material supports: {supported_minutes:.1f} minutes\n- Ending variety: open question\n"
    (root.parent / "engine_report.md").write_text(report, encoding="utf-8"); print("7/7 report"); return 0

if __name__ == "__main__": raise SystemExit(main())
