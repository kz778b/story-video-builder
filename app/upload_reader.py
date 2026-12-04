"""Reliable, text-only upload analysis for the command-line story engine."""
from __future__ import annotations

import hashlib
import html as html_lib
import json
import re
from collections import Counter
from dataclasses import dataclass, asdict
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from app.llm import LLM
from app.jobs import JobStore

SUPPORTED = {".pdf", ".txt", ".md", ".docx", ".html", ".htm"}
TEXT_MIN = 40

@dataclass
class UploadResult:
    name: str
    type: str
    pages: int = 0
    characters: int = 0
    language: str = "မသိရသေးပါ"
    preview: str = ""
    status: str = "OK"
    reason: str = ""
    sha256: str = ""
    text: str = ""
    references: str = ""


def _language(text: str) -> str:
    if not text.strip(): return "မသိရသေးပါ"
    my = len(re.findall(r"[က-႟]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    if my and latin: return "မြန်မာ/အင်္ဂလိပ်"
    if my: return "မြန်မာ"
    if latin: return "အင်္ဂလိပ်"
    return "အခြား"


def _decode(raw: bytes) -> str:
    for enc in ("utf-8", "utf-8-sig", "utf-16", "cp1252"):
        try: return raw.decode(enc)
        except UnicodeDecodeError: continue
    return raw.decode("utf-8", errors="replace")


def _clean_pages(pages: list[str]) -> tuple[str, str]:
    lines_by_page = [p.replace("\r", "").splitlines() for p in pages]
    counts = Counter(re.sub(r"\s+", " ", line).strip() for lines in lines_by_page for line in lines if line.strip())
    repeated = {line for line, count in counts.items() if len(line) > 2 and count >= max(3, (len(pages) + 1) // 2)}
    cleaned: list[str] = []
    for lines in lines_by_page:
        kept = []
        for line in lines:
            line = re.sub(r"\s+", " ", line).strip()
            if not line or line in repeated or re.fullmatch(r"(?:page\s*)?\d+(?:\s*of\s*\d+)?", line, re.I): continue
            kept.append(line)
        cleaned.append("\n".join(kept))
    text = "\n\n".join(f"[စာမျက်နှာ {i + 1}]\n{p}" for i, p in enumerate(cleaned) if p.strip())
    # Join line-end hyphenation and ordinary wrapped prose, while retaining headings and page markers.
    text = re.sub(r"(?<=\w)-\n(?=\w)", "", text)
    text = re.sub(r"(?<!\n\n)\n(?!\n|\[စာမျက်နှာ)", " ", text)
    ref = ""
    match = re.search(r"(?im)^\s*(references|bibliography|ကိုးကားချက်များ)\s*$", text)
    if match:
        ref = text[match.start():].strip()
        text = text[:match.start()].rstrip()
    return text, ref


def _pdfminer_page(path: Path, page_no: int) -> str:
    try:
        from pdfminer.high_level import extract_pages
        from pdfminer.layout import LTTextContainer
        pages = list(extract_pages(str(path), page_numbers=[page_no]))
        if not pages: return ""
        boxes = [x for x in pages[0] if isinstance(x, LTTextContainer)]
        if not boxes: return ""
        # Reading columns left-to-right, then top-to-bottom within each column.
        width = max((b.x1 for b in boxes), default=0)
        columns: dict[int, list[Any]] = {0: [], 1: []}
        for box in boxes: columns[1 if width and box.x0 > width * .52 else 0].append(box)
        ordered = sorted(columns[0], key=lambda b: (-b.y1, b.x0)) + sorted(columns[1], key=lambda b: (-b.y1, b.x0))
        return "\n".join(b.get_text() for b in ordered)
    except Exception:
        return ""


def _read_pdf(path: Path, max_pages: int) -> tuple[list[str], str]:
    try:
        from pypdf import PdfReader
    except ImportError:
        return [], "MISSING:pypdf"
    try:
        reader = PdfReader(str(path))
        pages = []
        for i, page in enumerate(reader.pages[:max_pages]):
            text = page.extract_text() or ""
            if len(re.sub(r"\s", "", text)) < TEXT_MIN:
                text = _pdfminer_page(path, i) or text
                if len(re.sub(r"\s", "", text)) < TEXT_MIN:
                    try:
                        import fitz
                        doc = fitz.open(str(path)); text = doc[i].get_text("text") or text; doc.close()
                    except Exception: pass
            pages.append(text)
        return pages, ""
    except Exception as exc:
        return [], f"PDF ဖတ်မရပါ: {type(exc).__name__}"


def _read_docx(path: Path) -> tuple[str, int, str]:
    try:
        from docx import Document
    except ImportError: return "", 0, "MISSING:python-docx"
    doc = Document(str(path)); chunks = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        chunks.extend(" | ".join(cell.text.strip() for cell in row.cells) for row in table.rows)
    return "\n".join(chunks), 1, ""


def _read_html(path: Path) -> tuple[str, int, str]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    try:
        import trafilatura
        extracted = trafilatura.extract(raw, include_comments=False, include_tables=True) or ""
    except ImportError: extracted = ""
    if not extracted:
        try:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(raw, "html.parser")
            for tag in soup(["script", "style", "nav", "footer"]): tag.decompose()
            extracted = soup.get_text("\n", strip=True)
        except ImportError:
            extracted = re.sub(r"<[^>]+>", " ", raw)
    return html_lib.unescape(extracted), 1, ""


def read_upload(path: Path, max_pages: int = 120) -> UploadResult:
    suffix = path.suffix.lower(); result = UploadResult(path.name, suffix.lstrip(".").upper())
    if suffix not in SUPPORTED:
        result.status, result.reason = "SKIPPED", "မထောက်ပံ့သော ဖိုင်အမျိုးအစား"
        return result
    result.sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    pages: list[str] = []; error = ""
    if suffix == ".pdf": pages, error = _read_pdf(path, max_pages); text, refs = _clean_pages(pages); result.pages = len(pages)
    elif suffix in {".txt", ".md"}: text, refs = _clean_pages([_decode(path.read_bytes())]); result.pages = 1
    elif suffix == ".docx":
        raw, result.pages, error = _read_docx(path); text, refs = _clean_pages([raw])
    else:
        raw, result.pages, error = _read_html(path); text, refs = _clean_pages([raw])
    if error.startswith("MISSING:"):
        package = error.split(":", 1)[1]
        result.status, result.reason = "SKIPPED", f"လိုအပ်သော package မရှိပါ။ pip install {package} လုပ်ပါ"
        return result
    result.text, result.references = text, refs; result.characters = len(text); result.language = _language(text)
    result.preview = re.sub(r"\s+", " ", text.replace("[စာမျက်နှာ 1]", "")).strip()[:150]
    if error: result.status, result.reason = "SKIPPED", error
    elif suffix == ".pdf" and result.characters < TEXT_MIN: result.status, result.reason = "SKIPPED", "ဒီဖိုင်က စကန်ပုံပါ၊ စာသားဖတ်မရပါ"
    elif result.characters < TEXT_MIN: result.status, result.reason = "THIN", "ဖတ်ထုတ်ရသော စာသားနည်းပါးပါသည်"
    return result


def _parse_brief(text: str) -> dict[str, Any] | None:
    try:
        value = json.loads(text.strip().removeprefix("```json").removesuffix("```").strip())
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError: return None


def _fallback_brief(results: list[UploadResult]) -> dict[str, Any]:
    notes = [{"id": f"N{i:03d}", "finding": r.preview, "source_id": f"S{i:03d}", "page": "", "evidence": r.preview, "tag": "GENERAL"} for i, r in enumerate(results, 1) if r.text]
    return {"notes": notes, "used": [r.name for r in results if r.text], "irrelevant": [], "gaps": [], "story_spine": "အဖွင့်ချိတ်: မှတ်စုထဲက အံ့သြစရာအချက်ကို မေးခွန်းအဖြစ် စတင်ပါ။\nမေးခွန်း: အချက်အလက်တွေက ဘာကို အတည်ပြုသလဲ၊ ဘာကို မပြောနိုင်သေးသလဲ။\nရှင်းပြချက်အလှည့်များ: အကြောင်းအရာကို အဆင့်ဆင့် ရှင်းပြပြီး N001 စသည့် မှတ်စုများနှင့် ချိတ်ပါ။\nအကောင်းဆုံးဥပမာ: မှတ်တမ်းထဲက အထင်ရှားဆုံး ဥပမာကို အသေးစိတ်ပြပါ။\nအငြင်းပွားမှု: မတူညီသော အဓိပ္ပာယ်ဖွင့်ဆိုချက်များနှင့် ကန့်သတ်ချက်ကို ပြပါ။\nအဖွင့်အဆုံး: နားထောင်သူကို ပြန်မေးပြီး မဖြေရှင်းသေးသော မေးခွန်းဖြင့် ပိတ်ပါ။"}


def analyze_uploads(root: Path, cfg: dict[str, Any], job_id: str, *, reanalyze: bool = False) -> dict[str, Any]:
    uploads = root.parent / "uploads"; text_dir = root / "uploads_text"; text_dir.mkdir(parents=True, exist_ok=True)
    report = root / "reading_report.md"; manifest_path = root / "uploads_cache.json"
    old = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    max_pages = int(cfg.get("research", {}).get("pdf_max_pages", 120)); results: list[UploadResult] = []; seen_hashes: dict[str, str] = {}; warnings: list[str] = []
    files = sorted((p for p in uploads.iterdir() if p.is_file()), key=lambda p: p.name) if uploads.exists() else []
    for path in files:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if not reanalyze and old.get(path.name, {}).get("sha256") == digest and (text_dir / f"{path.name}.txt").exists():
            cached = UploadResult(**{k: old[path.name].get(k, v) for k, v in asdict(UploadResult(path.name, path.suffix.lstrip(".").upper())).items()})
            cached.text = (text_dir / f"{path.name}.txt").read_text(encoding="utf-8")
            if digest in seen_hashes:
                cached.status, cached.reason = "SKIPPED", f"တူညီသောစာသားကို {seen_hashes[digest]} တွင်တွေ့ပြီးပါပြီ"
                cached.text, cached.characters = "", 0
            else:
                seen_hashes[digest] = cached.name
            results.append(cached); continue
        result = read_upload(path, max_pages); result.sha256 = digest
        if digest in seen_hashes:
            result.status, result.reason = "SKIPPED", f"တူညီသောစာသားကို {seen_hashes[digest]} တွင်တွေ့ပြီးပါပြီ"
            result.text, result.characters = "", 0
        elif result.text:
            near = next((name for name, old_text in ((r.name, r.text) for r in results) if SequenceMatcher(None, result.text[:10000], old_text[:10000]).ratio() >= .94), None)
            if near: warnings.append(f"နီးစပ်သော ထပ်ဖိုင်: {result.name} နှင့် {near}")
            seen_hashes[digest] = result.name; (text_dir / f"{path.name}.txt").write_text(result.text, encoding="utf-8")
        if result.references: (text_dir / f"{path.name}.references.txt").write_text(result.references, encoding="utf-8")
        results.append(result)
    if not files: warnings.append("uploads/ ထဲတွင် ဖိုင်မရှိပါ")
    source_rows = []
    for i, r in enumerate((x for x in results if x.text), 1):
        year = re.search(r"\b(1[0-9]{3}|20[0-9]{2})\b", r.text)
        source_rows.append({"id": f"S{i:03d}", "title": Path(r.name).stem, "year": year.group(1) if year else "", "file": r.name, "type": r.type, "language": r.language, "characters": r.characters, "pages": r.pages})
    source_text = "\n\n".join(f"[{row['id']}] {row['file']}\n{next(r.text for r in results if r.name == row['file'])[:int(cfg.get('research', {}).get('digest_char_budget', 400000))]}" for row in source_rows)
    chunk_lines = ["# Upload Chunks", ""]
    for row in source_rows:
        source = next(r for r in results if r.name == row["file"])
        for chunk_no, start in enumerate(range(0, len(source.text), 1200), 1):
            chunk_lines += [f"## {row['id']} — အပိုင်း {chunk_no}", source.text[start:start + 1200], ""]
    (root / "upload_chunks.md").write_text("\n".join(chunk_lines), encoding="utf-8")
    prompt = """You are preparing a Burmese research brief from uploaded text only. Return JSON with keys notes, used, irrelevant, gaps, story_spine. notes is an array of objects with id N001..., finding, who_when (only if stated), source_id, page, evidence, tag. Tags: FINDING, MECHANISM, CONTROVERSY, EXAMPLE, HISTORY, OPEN_QUESTION, HOOK_IDEA, GENERAL. story_spine must be a short Burmese outline with exactly these beats: hook, question, 3 to 5 turns of explanation, best example, controversy, open ending. Do not invent names, dates, numbers, studies, quotes, or causes. Paraphrase; quote no more than 15 words. Mention irrelevant uploads and why. Use simple Burmese.\n""" + source_text
    brief = None
    if source_rows:
        llm = LLM(JobStore(), config=cfg)
        for attempt in range(2):
            reply = llm.generate(job_id, f"upload_brief{'_retry' if attempt else ''}", prompt, json_mode=True, max_output_tokens=12000, retry_empty=True)
            brief = _parse_brief(reply.text)
            if brief is not None: break
    brief = brief or _fallback_brief(results)
    notes = brief.get("notes", []) if isinstance(brief, dict) else []
    lines = ["# Research Brief", ""]
    for i, note in enumerate(notes, 1):
        note = note if isinstance(note, dict) else {}; lines += [f"## N{i:03d} — {note.get('tag', 'GENERAL')}", f"- အချက်: {note.get('finding', '')}", f"- ရင်းမြစ်: {note.get('source_id', '')} စာမျက်နှာ {note.get('page', '')}", f"- အထောက်အထား: {note.get('evidence', '')}", ""]
    lines += ["## အသုံးပြုထားသော uploads", ", ".join(brief.get("used", [])) or "မရှိပါ", "", "## GAPS", "\n".join(f"- {x}" for x in brief.get("gaps", [])) or "- မရှိပါ"]
    (root / "research_brief.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    spine = str(brief.get("story_spine", "")).strip()
    spine_path = root / "story_spine.md"
    # An existing spine is user-editable: never overwrite it on a later analysis.
    if not spine_path.exists():
        spine_path.write_text("# Story Spine\n\n" + (spine or "အဖွင့်ချိတ်၊ မေးခွန်း၊ ရှင်းပြချက်အလှည့်များ၊ ဥပမာ၊ အငြင်းပွားမှု၊ အဖွင့်အဆုံးကို ရေးပါ။") + "\n", encoding="utf-8")
    brief["story_spine"] = spine_path.read_text(encoding="utf-8")
    facts = [{"id": str(n.get("id") or f"F{i:03d}"), "claim": n.get("finding", ""), "source_id": n.get("source_id", ""), "domain": "upload", "snippet": n.get("evidence", ""), "status": "SUPPORTED"} for i, n in enumerate(notes, 1) if isinstance(n, dict) and n.get("finding")]
    (root / "facts.json").write_text(json.dumps({"facts": facts, "target_minutes": cfg.get("_minutes", 1), "effective_target_minutes": cfg.get("_minutes", 1)}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (root / "facts.md").write_text("# Facts\n\n" + "\n".join(f"## {f['id']} — {f['status']}\n- Claim: {f['claim']}\n- Source: {f['source_id']}\n- Evidence: {f['snippet']}\n" for f in facts), encoding="utf-8")
    (root / "sources.md").write_text("# Sources\n\n" + "\n".join(f"- {x['id']}: {x['title']} | {x['year']} | {x['file']}" for x in source_rows) + "\n", encoding="utf-8")
    cache = {r.name: {**asdict(r), "text": ""} for r in results}; manifest_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report_lines = ["# Reading Report", ""] + [f"- {r.name} — {r.type} — စာမျက်နှာ {r.pages} — စာလုံး {r.characters} — {r.language} — {r.status} — {r.preview}" + (f" ({r.reason})" if r.reason else "") for r in results] + ["", *warnings]
    report.write_text("\n".join(report_lines) + "\n", encoding="utf-8")
    print(f"ဖိုင်ဖတ်ခြင်းပြီးပါပြီ။ {len(results)} ဖိုင်၊ မှတ်စု {len(notes)} ခု။")
    note_minutes = len(notes) / max(float(cfg.get("research", {}).get("notes_per_minute", cfg.get("notes_per_minute", 5))), 1)
    print(f"NOTES SUPPORT ABOUT {note_minutes:.1f} MINUTES (အချက်အလက်သာ)")
    for r in results: print(f"{r.name}: {r.status}, {r.characters} စာလုံး, {r.language}")
    return {"results": [asdict(r) for r in results], "sources": source_rows, "notes": notes}
