from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import html as html_lib
import io
import json
import math
import os
import re
import tempfile
import time
import zipfile
from threading import Lock
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from .network import FIREWALL_HELP_MY, server_info as lan_server_info

from .jobs import JobStore, lock_for, now
from .llm import LLM, sanitize_error
from .media import import_from, media_root, mp3_duration_seconds, plan_scenes, preview, read_artifact, redo, scene_summary, ensure_script
# Original visual pipeline removed 2026-12-23 (backup kept); stubs for old routes.
STYLE_ID = "stickman"
STYLE_VERSION = 1
def _removed(*a, **k):
    return {"ready": False, "error": "removed"}
export_flow_prompts = lambda view: ""
live_flow_status = _removed
read_flow_prompts_for_job = _removed
read_review_draft_for_job = _removed
approve_visual_bible_for_job = _removed
build_story_bible_for_job = _removed
get_visual_bible_for_job = _removed
save_visual_bible_for_job = _removed
from .stages.assemble import assemble_video
from .models import CreateJobRequest, STAGES
class PipelineError(Exception): pass
from .settings import settings, ideas_path, model_usage_path, cost_usage_path
from .costs import CostLedger
from .quota import DailyModelCounter
from .idea_engine import IdeaEngine, IdeaGenerationError, IdeaStore, ScriptWriter, ScriptWriterError, SourcePackEngine, SourcePackError, SourcePackStore
# Unused code removed 2026-12-23 (backup kept); stubs for old routes.
class SeedBankError(Exception): pass
class ResearchPackError(Exception): pass
class _StubService:
    def __init__(self, *a, **k): pass
    def __getattr__(self, name):
        return lambda *a, **k: {}
SeedBank = ChampionService = ResearchPackService = Pipeline = _StubService
class ScriptStageError(Exception): pass
ScriptStageService = _StubService
from .idea_flow import IdeaFlowError, create_ideas, write_script, record_used_topic, remove_used_topic

ROOT = Path(__file__).resolve().parent
app = FastAPI(title="Story Video Builder")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
store = JobStore()
idea_store = IdeaStore(ideas_path())
source_pack_store = SourcePackStore(ideas_path())
seed_bank = SeedBank(ROOT, settings())
champion_service = ChampionService(ROOT, settings())
research_service = ResearchPackService(ideas_path(), settings(), champion_service=champion_service, seed_bank=seed_bank)
script_service = ScriptStageService(ideas_path(), settings(), champion_service=champion_service, research_service=research_service)
pipeline = Pipeline(store)
WORKERS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="story-job")
_ACTIVE_JOBS: set[str] = set()
_ACTIVE_JOBS_LOCK = Lock()
_ASSEMBLE_ACTIVE: set[str] = set()
_ASSEMBLE_ACTIVE_LOCK = Lock()
_LIVE_FLOW_RUNNING: set[str] = set()
_LIVE_FLOW_STATUS: dict[str, dict[str, Any]] = {}
_LIVE_FLOW_LOCK = Lock()
_DELETE_ALL_LOCK = Lock()


def _live_flow_snapshot(job_id: str) -> dict[str, Any] | None:
    with _LIVE_FLOW_LOCK:
        status = _LIVE_FLOW_STATUS.get(job_id)
        return dict(status) if status else None


def _set_live_flow_status(job_id: str, **updates: Any) -> None:
    with _LIVE_FLOW_LOCK:
        status = {"running": False, "state": "idle", "message_my": "", "updated_at": now()}
        status.update(_LIVE_FLOW_STATUS.get(job_id, {}))
        status.update(updates)
        status["updated_at"] = now()
        _LIVE_FLOW_STATUS[job_id] = status

JOB_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_NARRATION_BYTES = 200 * 1024 * 1024
MAX_STATUS_BYTES = 50 * 1024 * 1024


def _job_folder(job_id: str) -> Path:
    """Resolve a job folder while blocking path traversal and missing jobs."""
    if not JOB_ID_PATTERN.fullmatch(job_id):
        raise FileNotFoundError(job_id)
    return store.path(job_id)


IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


def _image_serial_from_name(name: str) -> int | None:
    """Parse a leading serial prefix like 001_photo.jpg or 35.jpg."""
    match = re.match(r"^(\d+)(?:[_\-\s.]|$)", Path(name).name)
    if not match:
        return None
    try:
        serial = int(match.group(1))
    except ValueError:
        return None
    return serial if serial > 0 else None


def _expected_image_count(folder: Path) -> int | None:
    vp = folder / "visual_prompts.json"
    if not vp.exists():
        return None
    try:
        data = json.loads(vp.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return len(data) if isinstance(data, list) and data else None


def _serial_error(kind: str, details: str, expected_total: int | None = None) -> HTTPException:
    suffix = ""
    if expected_total:
        suffix = f" လိုအပ်တာ serial 001–{expected_total:03d} ပဲဖြစ်ပါတယ်။"
    return HTTPException(
        400,
        f"{kind}: {details}။{suffix} လက်ရှိပုံများနဲ့ mapping ကို မပြောင်းထားပါ။ "
        "Zip ကို ပြင်ပြီး ပြန် upload လုပ်ပါ။",
    )


def _validate_zip_images(zf: zipfile.ZipFile, expected_total: int | None) -> list[tuple[int, str]]:
    names = [n for n in zf.namelist()
             if not n.endswith("/") and Path(n).suffix.lower() in IMAGE_EXTS]
    if not names:
        raise HTTPException(400, "Zip ထဲမှာ ပုံ မရှိပါ။")
    descriptive: list[str] = []
    by_serial: dict[int, list[str]] = {}
    for name in names:
        serial = _image_serial_from_name(name)
        if serial is None:
            descriptive.append(Path(name).name)
        else:
            by_serial.setdefault(serial, []).append(name)
    if descriptive:
        shown = ", ".join(descriptive[:6])
        more = " စသဖြင့်" if len(descriptive) > 6 else ""
        raise _serial_error(
            f"Serial နံပါတ် မပါသော ပုံ {len(descriptive)} ပုံ တွေ့ပါတယ်",
            f"{shown}{more} — filename ကို 001_... ပုံစံ serial prefix နဲ့ ပြန်ပေးပါ",
            expected_total,
        )
    duplicates = {serial: entries for serial, entries in by_serial.items() if len(entries) > 1}
    if duplicates:
        details = ", ".join(
            f"{serial:03d} ({', '.join(Path(n).name for n in entries[:3])})"
            for serial, entries in sorted(duplicates.items())
        )
        raise _serial_error("Serial ထပ်နေသော ပုံများရှိပါတယ်", details, expected_total)
    present = set(by_serial)
    if expected_total is None or expected_total <= 0:
        expected_total = max(present) if present else 0
    expected = set(range(1, expected_total + 1))
    missing = sorted(expected - present)
    extra = sorted(present - expected)
    if missing:
        missing_text = ", ".join(f"{serial:03d}" for serial in missing)
        raise _serial_error(
            f"ပုံ serial ပျောက်နေပါတယ် ({len(missing)} ပုံ)",
            missing_text,
            expected_total,
        )
    if extra:
        extra_text = ", ".join(f"{serial:03d}" for serial in extra)
        raise _serial_error("မျှော်လင့်မထားသော serial များ တွေ့ပါတယ်", extra_text, expected_total)
    return [(serial, by_serial[serial][0]) for serial in sorted(present)]


def _validated_job_images(folder: Path, expected_total: int | None = None) -> list[tuple[int, Path]]:
    expected = _expected_image_count(folder) if expected_total is None else expected_total
    images_dir = folder / "images"
    files = sorted(p for p in images_dir.glob("*")
                   if p.is_file() and p.suffix.lower() in IMAGE_EXTS) if images_dir.exists() else []
    if not files:
        raise HTTPException(400, "ပုံ မရှိသေးပါ။ Assemble မလုပ်ခင် ပုံ zip upload လုပ်ပါ။")
    descriptive: list[str] = []
    by_serial: dict[int, list[Path]] = {}
    for path in files:
        serial = _image_serial_from_name(path.name)
        if serial is None:
            descriptive.append(path.name)
        else:
            by_serial.setdefault(serial, []).append(path)
    if descriptive:
        raise _serial_error(
            f"Serial နံပါတ် မပါသော ပုံ {len(descriptive)} ပုံ တွေ့ပါတယ်",
            ", ".join(descriptive[:6]),
            expected,
        )
    duplicates = {serial: paths for serial, paths in by_serial.items() if len(paths) > 1}
    if duplicates:
        details = ", ".join(
            f"{serial:03d} ({', '.join(p.name for p in paths[:3])})"
            for serial, paths in sorted(duplicates.items())
        )
        raise _serial_error("Serial ထပ်နေသော ပုံများရှိပါတယ်", details, expected)
    present = set(by_serial)
    if expected is None or expected <= 0:
        expected = max(present) if present else 0
    missing = sorted(set(range(1, expected + 1)) - present)
    extra = sorted(present - set(range(1, expected + 1)))
    if missing:
        raise _serial_error(
            f"ပုံ serial ပျောက်နေပါတယ် ({len(missing)} ပုံ)",
            ", ".join(f"{serial:03d}" for serial in missing),
            expected,
        )
    if extra:
        raise _serial_error(
            "မျှော်လင့်မထားသော serial များ တွေ့ပါတယ်",
            ", ".join(f"{serial:03d}" for serial in extra),
            expected,
        )
    return [(serial, by_serial[serial][0]) for serial in sorted(present)]


def _music_guide() -> dict[str, Any]:
    music_dir = ROOT.parent / "assets" / "music"
    tracks: list[str] = []
    if music_dir.exists():
        tracks = sorted(p.name for p in music_dir.iterdir()
                        if p.is_file() and p.suffix.lower() in {".mp3", ".wav", ".m4a", ".ogg"})
    return {
        "bundled": bool(tracks),
        "tracks": tracks,
        "title": "နောက်ခံဂီတ (Background music)",
        "message_my": (
            "ဒီ app မှာ copyright-free ဂီတဖိုင် မပါသေးပါ။ ဟန်ပြုအသံ မထုတ်ပါ။ "
            "CapCut ရဲ့ Audio library ထဲက သီချင်းကို ရွေးပြီး ထည့်ပါ။"
        ),
        "capcut_searches": [
            "Gentle Piano", "Soft Cinematic", "Documentary Tension",
            "Hopeful Piano", "Ambient Suspense", "Warm Storytelling",
        ],
        "steps_my": [
            "CapCut ထဲမှာ Audio → Sounds → CapCut library ကို ဖွင့်ပါ။",
            "အပေါ်က search စကားလုံးတစ်ခုခုနဲ့ ရှာပြီး track ကို နားထောင်ပါ။",
            "Narration ထက် 12–18 dB နည်းအောင် Volume လျှော့ပါ။",
            "Intro/Outro မှာ Fade in / Fade out 1–2s ထည့်ပါ။",
            "Track အမည်နဲ့ license ကို CapCut ထဲက ကူးထားပါ။",
        ],
    }


def _music_guide_text(guide: dict[str, Any]) -> str:
    lines = [guide["title"], "=" * len(guide["title"]), guide["message_my"], ""]
    if guide.get("bundled"):
        lines.append("Bundled copyright-free tracks: " + ", ".join(guide.get("tracks") or []))
    else:
        lines.append("Bundled track: none (CapCut library guidance)")
    lines.append("")
    lines.append("CapCut library search terms:")
    lines.extend(f"- {term}" for term in guide["capcut_searches"])
    lines.append("")
    lines.append("အသုံးပြုနည်း:")
    lines.extend(f"{i}. {step}" for i, step in enumerate(guide["steps_my"], 1))
    return "\n".join(lines) + "\n"


def _clock_label(seconds: Any) -> str:
    try:
        value = max(0.0, float(seconds))
    except (TypeError, ValueError):
        return "-"
    minutes = int(value // 60)
    remain = value - minutes * 60
    return f"{minutes}:{remain:04.1f}"


def _edit_suggestions_html(folder: Path) -> str:
    vp = folder / "visual_prompts.json"
    items: list[dict[str, Any]] = []
    if vp.exists():
        try:
            raw = json.loads(vp.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                items = [it for it in raw if isinstance(it, dict)]
        except (OSError, ValueError, UnicodeDecodeError):
            items = []
    title = folder.name
    job_path = folder / "job.json"
    if job_path.exists():
        try:
            job = json.loads(job_path.read_text(encoding="utf-8"))
            inp = job.get("input") or {}
            title = str(inp.get("topic") or inp.get("title") or job.get("title") or folder.name)
        except (OSError, ValueError, UnicodeDecodeError):
            pass
    guide = _music_guide()
    escape = lambda value: html_lib.escape(str(value or ""), quote=True)
    cards: list[str] = []
    for index, item in enumerate(items, 1):
        serial = item.get("serial") or index
        start = item.get("start")
        end = item.get("end")
        if end is None and start is not None and item.get("seconds") is not None:
            try:
                end = float(start) + float(item["seconds"])
            except (TypeError, ValueError):
                end = None
        time_label = f"{_clock_label(start)} – {_clock_label(end)}" if start is not None else ""
        narration = item.get("beat_text") or item.get("chunk") or ""
        suggestion = item.get("edit_suggestion") or "Edit suggestion မရှိသေးပါ။"
        cards.append(
            '<article class="card beat">'
            f'<div class="beat-head"><span class="serial">{escape(serial)}</span>'
            f'<span class="time">⏱ {escape(time_label)}</span></div>'
            f'<div class="narration">{escape(narration)}</div>'
            f'<div class="suggestion">✂️ {escape(suggestion)}</div>'
            '</article>'
        )
    if not cards:
        cards.append('<p class="card">Edit suggestion မရှိသေးပါ။ Assemble စာမျက်နှာမှာ "Edit suggestion ထုတ်မယ်" ကို အရင်နှိပ်ပါ။</p>')
    searches = "".join(f"<li>{escape(term)}</li>" for term in guide["capcut_searches"])
    steps = "".join(f"<li>{escape(step)}</li>" for step in guide["steps_my"])
    beats_count = len(items)
    return (
        '<!doctype html><html lang="my"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{escape(title)} — Edit Suggestions</title><style>'
        '*{box-sizing:border-box}body{margin:0;background:#f7f9fc;color:#202124;'
        "font-family:'Segoe UI',system-ui,sans-serif;line-height:1.8}"
        'main{max-width:820px;margin:0 auto;padding:20px 14px 48px}'
        'h1{font-size:24px;margin:0 0 4px;overflow-wrap:anywhere}'
        'h2{font-size:18px;margin:22px 0 8px}'
        '.meta{color:#5f6368;font-size:14px;margin:0 0 14px}'
        '.card{background:#fff;border:1px solid #dadce0;border-radius:12px;padding:14px 16px;margin:12px 0}'
        '.music{background:#fff8e1;border-color:#f9d56e}'
        '.beat-head{display:flex;flex-wrap:wrap;gap:8px;align-items:center;font-weight:700}'
        '.serial{display:inline-flex;width:30px;height:30px;border-radius:50%;background:#20beff;color:#fff;'
        'align-items:center;justify-content:center;font-weight:700}'
        '.time{color:#137333;font-size:13px;font-weight:600}'
        '.narration{background:#f1f3f4;border-radius:8px;padding:10px 12px;margin:10px 0;overflow-wrap:anywhere}'
        '.suggestion{overflow-wrap:anywhere}ul{padding-left:20px;margin:6px 0}li{overflow-wrap:anywhere}'
        '@media(max-width:600px){main{padding:14px 10px 36px}.card{padding:12px}h1{font-size:21px}}'
        '</style></head><body><main>'
        f'<h1>{escape(title)}</h1>'
        f'<p class="meta">Thalika Studio · Edit suggestions · Beat {beats_count} ခု</p>'
        '<section class="card music"><h2 style="margin-top:0">🎵 Background music — CapCut library လမ်းညွှန်</h2>'
        f'<p>{escape(guide["message_my"])}</p>'
        f'<p><strong>CapCut search စကားလုံးများ:</strong></p><ul>{searches}</ul>'
        f'<p><strong>အသုံးပြုနည်း:</strong></p><ol>{steps}</ol></section>'
        + "".join(cards) +
        '</main></body></html>'
    )


def _thumbnail_jpeg(folder: Path) -> bytes:
    images = _validated_job_images(folder)
    source = images[0][1] if images else None
    if source is None:
        raise HTTPException(404, "ပုံ မရှိသေးပါ။")
    try:
        from PIL import Image, ImageOps
    except Exception as exc:
        raise HTTPException(503, "Thumbnail ထုတ်ရန် Pillow လိုအပ်ပါတယ်။") from exc
    try:
        with Image.open(source) as opened:
            frame = ImageOps.exif_transpose(opened).convert("RGB")
            resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
            frame = ImageOps.fit(frame, (1280, 720), method=resample)
            out = io.BytesIO()
            frame.save(out, format="JPEG", quality=90, optimize=True)
            return out.getvalue()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, f"Thumbnail မထုတ်နိုင်ပါ။ ({sanitize_error(str(exc))[:120]})") from exc


def _build_export_package(folder: Path, out_path: Path) -> dict[str, Any]:
    images = _validated_job_images(folder)
    narration = folder / "voice_job" / "narration.mp3"
    if not narration.is_file():
        raise HTTPException(400, "narration.mp3 မရှိသေးပါ။ Voice အရင်ထုတ်ပါ။")
    temp_path = out_path.with_name(out_path.name + ".tmp")
    try:
        if temp_path.exists():
            temp_path.unlink()
    except OSError:
        pass
    guide = _music_guide()
    html_bytes = _edit_suggestions_html(folder).encode("utf-8")
    thumb_bytes = _thumbnail_jpeg(folder)
    written: list[str] = []
    try:
        with zipfile.ZipFile(temp_path, "w", allowZip64=True) as zf:
            for serial, path in images:
                name = f"images/{serial:03d}{path.suffix.lower()}"
                zf.write(path, name, compress_type=zipfile.ZIP_STORED)
                written.append(name)
            zf.write(narration, "narration.mp3", compress_type=zipfile.ZIP_STORED)
            written.append("narration.mp3")
            zf.writestr("edit-suggestions.html", html_bytes, compress_type=zipfile.ZIP_DEFLATED)
            written.append("edit-suggestions.html")
            zf.writestr("thumbnail.jpg", thumb_bytes, compress_type=zipfile.ZIP_STORED)
            written.append("thumbnail.jpg")
            if guide.get("bundled"):
                music_dir = ROOT.parent / "assets" / "music"
                for track in guide.get("tracks") or []:
                    src = music_dir / track
                    if src.is_file():
                        name = f"music/{track}"
                        zf.write(src, name, compress_type=zipfile.ZIP_STORED)
                        written.append(name)
            else:
                zf.writestr("music-guide.txt", _music_guide_text(guide).encode("utf-8"),
                            compress_type=zipfile.ZIP_DEFLATED)
                written.append("music-guide.txt")
        temp_path.replace(out_path)
    except Exception:
        try:
            if temp_path.exists():
                temp_path.unlink()
        except OSError:
            pass
        raise
    return {
        "status": "ready",
        "images": len(images),
        "files": written,
        "size": out_path.stat().st_size,
        "music_bundled": bool(guide.get("bundled")),
    }


def _assemble_status_path(folder: Path) -> Path:
    return folder / "assemble_status.json"


def _write_assemble_status(folder: Path, payload: dict[str, Any]) -> None:
    payload = {**payload, "updated_at": time.time()}
    try:
        _atomic_write_bytes(_assemble_status_path(folder),
                            json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
    except OSError:
        pass


_MP3_DURATION_CACHE: dict[tuple[str, int, int], float | None] = {}
_MP3_DURATION_CACHE_LOCK = Lock()


def _measured_mp3_seconds(path: Path) -> float | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    with _MP3_DURATION_CACHE_LOCK:
        if key in _MP3_DURATION_CACHE:
            return _MP3_DURATION_CACHE[key]
    measured = mp3_duration_seconds(path)
    with _MP3_DURATION_CACHE_LOCK:
        _MP3_DURATION_CACHE[key] = measured
    return measured


def _format_mm_ss(seconds: float) -> str:
    whole = int(round(seconds))
    hours, remainder = divmod(whole, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _timing_seconds(folder: Path) -> float | None:
    """Timeline length from voice status.json chunks (never presented as an
    MP3 measurement; status.json stays the beat-timing source)."""
    try:
        data = json.loads((folder / "voice_job" / "status.json").read_text(encoding="utf-8"))
        chunks = data.get("chunks") if isinstance(data, dict) else None
        if not isinstance(chunks, list) or not chunks:
            return None
        ends = [float(chunk["end_seconds"]) for chunk in chunks
                if isinstance(chunk, dict) and _is_number(chunk.get("end_seconds"))]
        return round(max(ends), 3) if ends else None
    except (OSError, ValueError, json.JSONDecodeError, UnicodeDecodeError):
        return None


def _voice_fields(folder: Path) -> dict[str, Any]:
    voice_dir = folder / "voice_job"
    narration_path = voice_dir / "narration.mp3"
    narration_exists = narration_path.is_file()
    voice_status_exists = (voice_dir / "status.json").is_file()
    duration_seconds: float | None = None
    duration_source: str | None = None
    if narration_exists:
        duration_seconds = _measured_mp3_seconds(narration_path)
        duration_source = "mp3" if duration_seconds is not None else None
    if duration_seconds is None and voice_status_exists:
        duration_seconds = _timing_seconds(folder)
        duration_source = "timing" if duration_seconds is not None else None
    if duration_source == "mp3":
        duration_label_my = f"MP3 duration {_format_mm_ss(duration_seconds)} ({duration_seconds:.1f}s)"
    elif duration_source == "timing":
        duration_label_my = f"Timing duration {_format_mm_ss(duration_seconds)} ({duration_seconds:.1f}s)"
    else:
        duration_label_my = "Duration မသိရသေးပါ"
    inferred_genres: list[str] = []
    try:
        bible = json.loads((voice_dir / "story_bible.json").read_text(encoding="utf-8"))
        raw_inferred = bible.get("inferred_genres") if isinstance(bible, dict) else None
        if isinstance(raw_inferred, list):
            inferred_genres = [item.strip() for item in raw_inferred if isinstance(item, str) and item.strip()][:3]
    except (OSError, ValueError, json.JSONDecodeError, UnicodeDecodeError):
        pass
    return {
        "narration_exists": narration_exists,
        "voice_status_exists": voice_status_exists,
        "voice_result_ready": narration_exists and voice_status_exists,
        "duration_seconds": duration_seconds,
        "duration_source": duration_source,
        "duration_label_my": duration_label_my,
        "inferred_genres": inferred_genres,
    }


def _flow_fields(folder: Path) -> dict[str, Any]:
    config = settings()
    try:
        official = read_flow_prompts_for_job(folder, config=config)
    except (FileNotFoundError, ValueError, OSError):
        official = {"ready": False, "error": "Flow prompt output is missing or invalid."}
    job_id = folder.name
    # Snapshot before computing the (comparatively slow) live status, so a
    # worker finishing in between yields running+fresh data (next poll is
    # consistent) rather than complete+stale data in the same response.
    snapshot = _live_flow_snapshot(job_id)
    try:
        live_status = live_flow_status(folder, config=config)
    except Exception:
        live_status = {}
    draft = live_status.get("draft") if isinstance(live_status.get("draft"), dict) else None
    running = bool(snapshot and snapshot.get("running"))
    official_ready = bool(official.get("ready"))
    official_live = official_ready and official.get("mode") == "live"
    if official_live:
        view: dict[str, Any] = {**official, "source": "official", "draft_ready": False}
        ready = True
    elif draft and draft.get("draft_ready") and draft.get("entries"):
        view = {**draft, "ready": False, "source": "review_draft"}
        ready = False
    elif official_ready:
        view = {**official, "source": "official", "draft_ready": False}
        ready = True
    else:
        view = {"error": official.get("error", "Flow prompts are not ready.")}
        ready = False
    total_beats = int(live_status.get("total_beats") or view.get("total_beats") or 0)
    total_batches = int(live_status.get("total_batches") or 0)
    remaining = int(live_status.get("remaining_batches") or 0)
    available = int(live_status.get("available_beats") or 0)
    visible = bool(live_status.get("beats_available")) and not official_live and remaining > 0
    if running:
        label = "ထုတ်လုပ်နေသည်…"
    elif remaining < total_batches or (draft and draft.get("entries")):
        label = "ကျန်တဲ့ Prompt များ ဆက်ထုတ်ရန်"
    else:
        label = "Gemini နဲ့ Prompt အစစ်ထုတ်ရန်"
    # One locked storybook style for every job; legacy saved selections
    # and preset options are gone (no selection state is exposed).
    try:
        vb_view = get_visual_bible_for_job(folder)
    except Exception:
        vb_view = {"ready": False, "status": "none", "bible": None, "error": "Visual Bible status unavailable."}
    vb_status = vb_view.get("status", "none")
    return {
        "flow_visual_bible": {"ready": bool(vb_view.get("ready")), "status": vb_status,
                              "bible": vb_view.get("bible"), "error": vb_view.get("error")},
        "visual_bible_approved": vb_status == "approved",
        "flow_prompts_ready": ready,
        "flow_prompts": view if (ready or view.get("draft_ready") or "error" in view) else {"error": view.get("error", "Flow prompts are not ready.")},
        "flow_live_status": snapshot,
        "flow_style_id": STYLE_ID,
        "flow_style_version": STYLE_VERSION,
        "flow_live_action": {"visible": visible, "label_my": label if visible else "", "running": running,
                             "remaining_batches": remaining, "total_batches": total_batches,
                             "available_beats": available, "total_beats": total_beats,
                             "style_id": STYLE_ID,
                             "visual_bible_status": vb_status,
                             "visual_bible_approved": vb_status == "approved",
                             "h2_needed": bool(live_status.get("h2_needed")), "model": live_status.get("model")},
    }


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _validate_voice_status(raw: bytes) -> dict[str, Any]:
    """Validate the status.json shape written by colab/voice_worker.py."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(422, "status.json ကို UTF-8 အဖြစ် ဖတ်၍ မရပါ။") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise HTTPException(422, "status.json သည် မှန်ကန်သော JSON မဟုတ်ပါ။") from exc
    if not isinstance(data, dict):
        raise HTTPException(422, "status.json ၏ အပေါ်ဆုံးအဆင့်သည် object ဖြစ်ရပါမည်။")
    chunks = data.get("chunks")
    if not isinstance(chunks, list):
        raise HTTPException(422, "status.json တွင် chunks စာရင်း မပါဝင်ပါ။")
    if not chunks:
        raise HTTPException(422, "status.json ၏ chunks စာရင်း ဗလာဖြစ်နေပါသည်။")
    for index, chunk in enumerate(chunks, 1):
        if not isinstance(chunk, dict):
            raise HTTPException(422, f"status.json ရှိ chunk {index} သည် object မဟုတ်ပါ။")
        if not isinstance(chunk.get("sentence_id"), str) or not chunk["sentence_id"].strip():
            raise HTTPException(422, f"status.json ရှိ chunk {index} တွင် sentence_id မပါဝင်ပါ။")
        for field in ("duration_seconds", "start_seconds", "end_seconds", "pause_after_seconds"):
            if not _is_number(chunk.get(field)):
                raise HTTPException(422, f"status.json ရှိ chunk {index} တွင် {field} မမှန်ပါ။")
        if (float(chunk["duration_seconds"]) < 0 or float(chunk["start_seconds"]) < 0
                or float(chunk["pause_after_seconds"]) < 0
                or float(chunk["end_seconds"]) < float(chunk["start_seconds"])):
            raise HTTPException(422, f"status.json ရှိ chunk {index} ၏ timing data မမှန်ပါ။")
    return data


def _parse_multipart(body: bytes, content_type: str) -> dict[str, tuple[str, bytes]]:
    """Parse the two-field multipart upload used by the browser form."""
    match = re.search(r'boundary=(?:"([^"]+)"|([^;]+))', content_type or "")
    boundary = (match.group(1) or match.group(2)).strip() if match else ""
    if not boundary or len(boundary) > 70:
        raise HTTPException(422, "ဖိုင်တင်ပုံစံ မမှန်ပါ။")
    delimiter = b"--" + boundary.encode("utf-8")
    parts: dict[str, tuple[str, bytes]] = {}
    for raw in body.split(delimiter)[1:]:
        if raw.startswith(b"--"):
            break
        if raw.startswith(b"\r\n"):
            raw = raw[2:]
        head, separator, data = raw.partition(b"\r\n\r\n")
        if not separator:
            continue
        if data.endswith(b"\r\n"):
            data = data[:-2]
        headers = head.decode("utf-8", "replace")
        disposition = re.search(r'Content-Disposition:[^\r\n]*?;\s*name="([^"]+)"', headers, re.IGNORECASE)
        if not disposition:
            continue
        name = disposition.group(1)
        filename_match = re.search(r'filename="([^"]*)"', headers, re.IGNORECASE)
        if name in parts:
            raise HTTPException(422, "တူညီသော ဖိုင်နာမည် နှစ်ခု ပါဝင်နေပါသည်။")
        parts[name] = (filename_match.group(1) if filename_match else "", data)
    return parts

def _finish_owned_job(job_id: str) -> None:
    with _ACTIVE_JOBS_LOCK:
        _ACTIVE_JOBS.discard(job_id)
    try:
        if store.finish_deletion(job_id):
            remove_used_topic(job_id)
    except FileNotFoundError:
        pass


def run_job(job_id: str) -> None:
    with _ACTIVE_JOBS_LOCK:
        if not store.exists(job_id):
            return
        if store.deletion_requested(job_id):
            try:
                if store.finish_deletion(job_id):
                    remove_used_topic(job_id)
            except FileNotFoundError:
                pass
            return
        _ACTIVE_JOBS.add(job_id)
    deferred_cleanup = False
    try:
        timeout = float(__import__("app.settings", fromlist=["settings"]).settings().get("stage_timeout_seconds", 600))
        stage_worker = ThreadPoolExecutor(max_workers=1)
        future = stage_worker.submit(pipeline.run_until_gate, job_id)
        try:
            future.result(timeout=timeout)
        except TimeoutError:
            deferred_cleanup = True
            future.add_done_callback(lambda _future: _finish_owned_job(job_id))
            raise
        finally:
            stage_worker.shutdown(wait=False, cancel_futures=True)
    except TimeoutError:
        store.request_cancel(job_id)
        state = store.load(job_id)
        state["status"] = "failed"
        state["error"] = "stage timeout exceeded"
        store.update_progress(state, state.get("progress", {}).get("current", 0), "failed: stage timeout exceeded", len(STAGES))
    except Exception as exc:
        state = store.load(job_id)
        state["status"] = "failed"
        state["error"] = state.get("error") or f"{type(exc).__name__}: {sanitize_error(str(exc))}"
        if state.get("progress", {}).get("message", "").startswith("Running:"):
            store.update_progress(state, state.get("progress", {}).get("current", 0), f"failed: {state['current_stage'] or 'job'}", len(STAGES))
        else:
            store.save(state)
    finally:
        if not deferred_cleanup:
            _finish_owned_job(job_id)

def _make_live_adapter(folder: Path, config: dict[str, Any]) -> Any:
    return LLM(JobStore(folder.parent), config=config)


def _live_flow_error_my(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    lowered = text.lower()
    if "429" in lowered or "quota" in lowered or "resource_exhausted" in lowered or "rate limit" in lowered:
        return "Gemini quota/rate limit ပြဿနာကြောင့် ရပ်သွားပါသည်။ အနည်းငယ်စောင့်ပြီး ပြန်ကြိုးစားပါ။ ရပြီးသား live draft များ ပျက်မသွားပါ။"
    if "not supported for the api use" in lowered or "user location is not supported" in lowered:
        return "လက်ရှိ network နေရာမှ Gemini API ကို သုံးမရပါ။ Gemini ပံ့ပိုးသော နိုင်ငံ/region မှ server သို့မဟုတ် network ဖြင့် ထပ်စမ်းပါ။ ရပြီးသား live draft များ ပျက်မသွားပါ။"
    if "not valid json" in lowered or "no text" in lowered or "returned no text" in lowered or "could not be parsed" in lowered:
        return "Gemini မှ ဖတ်မရသော အဖြေ ပြန်လာသဖြင့် ရပ်သွားပါသည်။ ရပြီးသား live draft များ ပျက်မသွားပါ။"
    return f"Gemini live prompt ထုတ်လုပ်မှု မအောင်မြင်ပါ။ ရပြီးသား live draft များ ပျက်မသွားပါ။ ({sanitize_error(str(exc))[:160]})"


def _run_live_flow(job_id: str) -> None:
    """Background live H2 (if needed) + H3 review-draft generation for one job.

    Job-scoped live override only: global settings/files are never mutated.
    Retries are zero; a flagged batch stops this run with its draft saved.
    """
    try:
        folder = store.path(job_id)
    except FileNotFoundError:
        with _LIVE_FLOW_LOCK:
            _LIVE_FLOW_RUNNING.discard(job_id)
        return
    try:
        if store.deletion_requested(job_id):
            _set_live_flow_status(job_id, running=False, state="deleted", message_my="Job ဖျက်ရန် တောင်းဆိုထားပြီးဖြစ်သည်။")
            return
        config = dict(settings())
        config["stub_mode"] = False
        config["provider"] = config.get("provider") or "gemini"
        if not config.get("model"):
            config["model"] = "gemini-2.5-flash"
        config["flow_validation_retries"] = 0
        adapter = _make_live_adapter(folder, config)
        build_story_bible_for_job(folder, adapter=adapter, config=config, mode="live")
        if store.deletion_requested(job_id):
            _set_live_flow_status(job_id, running=False, state="deleted", message_my="Job ဖျက်ရန် တောင်းဆိုထားပြီးဖြစ်သည်။")
            return
        from .flow_prompts import build_flow_prompts_for_job
        try:
            result = build_flow_prompts_for_job(folder, adapter=adapter, config=config, continue_from_review_draft=True)
        except ValueError as exc:
            message = str(exc)
            lowered = message.lower()
            if any(marker in lowered for marker in ("visual bible", "အလိုအလျောက် မဖန်တီးနိုင်ပါ")):
                _set_live_flow_status(job_id, running=False, state="error", message_my=_live_flow_error_my(exc))
            elif any(marker in lowered for marker in ("not valid json", "no text", "returned no text", "prompts list")):
                _set_live_flow_status(job_id, running=False, state="error", message_my=_live_flow_error_my(exc))
            else:
                _set_live_flow_status(job_id, running=False, state="needs_review",
                                      message_my=f"Live prompt draft သိမ်းပြီးပါပြီ။ ပြန်စစ်ရန် entry ပါဝင်သည် — {sanitize_error(message)[:200]}. အောက်က draft ထဲမှ entry ကို ကြည့်ပြီး Copy လုပ်ပါ။")
            return
        if result.get("review_draft_complete"):
            _set_live_flow_status(job_id, running=False, state="draft_complete",
                                  message_my="Live prompt draft အားလုံး ရပါပြီ။ (Official validated output အဖြစ် မထုတ်သေးပါ — draft ထဲမှ prompt များကို Flow တွင် ကူးသုံးနိုင်ပါသည်။)")
        else:
            _set_live_flow_status(job_id, running=False, state="needs_review",
                                  message_my="Live prompt draft အချို့ ရပါပြီ။ ကျန်တဲ့ batches များကို ဆက်ထုတ်ရန် ခလုတ်ကို ထပ်နှိပ်ပါ။")
    except Exception as exc:  # quota / network / provider failures: progress stays on disk
        _set_live_flow_status(job_id, running=False, state="error", message_my=_live_flow_error_my(exc))
    finally:
        with _LIVE_FLOW_LOCK:
            _LIVE_FLOW_RUNNING.discard(job_id)
            current = _LIVE_FLOW_STATUS.get(job_id, {})
            current["running"] = False
            current["updated_at"] = now()
            _LIVE_FLOW_STATUS[job_id] = current
        try:
            if store.finish_deletion(job_id):
                remove_used_topic(job_id)
        except Exception:
            pass


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(ROOT / "static" / "app.html")


@app.get("/ideas", include_in_schema=False)
def ideas_page() -> FileResponse:
    return FileResponse(ROOT / "static" / "ideas.html")


@app.get("/seeds", include_in_schema=False)
def seeds_page() -> FileResponse:
    return FileResponse(ROOT / "static" / "seeds.html")


@app.get("/api/seeds")
def list_seeds() -> dict[str, Any]:
    return {**seed_bank.summary(), "extraction_progress": seed_bank.extraction_progress()}


@app.get("/champions", include_in_schema=False)
def champions_page() -> FileResponse:
    return FileResponse(ROOT / "static" / "champions.html")


@app.get("/research", include_in_schema=False)
def research_page() -> FileResponse:
    return FileResponse(ROOT / "static" / "research.html")


@app.get("/script", include_in_schema=False)
def script_page() -> FileResponse:
    return FileResponse(ROOT / "static" / "script.html")


@app.get("/tracker", include_in_schema=False)
def tracker_page() -> FileResponse:
    return FileResponse(ROOT / "static" / "tracker.html")


@app.get("/idea", include_in_schema=False)
def idea_page() -> FileResponse:
    return FileResponse(ROOT / "static" / "app.html")


@app.post("/api/idea/create")
def idea_create(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    mood = str((payload or {}).get("mood") or "")
    auto = bool((payload or {}).get("auto"))
    raw_ids = (payload or {}).get("video_ids")
    if raw_ids is None:
        raw_ids = (payload or {}).get("ticked_video_ids")
    video_ids = [str(item) for item in raw_ids if isinstance(item, str) and item.strip()] \
        if isinstance(raw_ids, list) else []
    try:
        return create_ideas(mood, auto, video_ids=video_ids)
    except IdeaFlowError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/idea/write-script")
def idea_write_script(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    idea = (payload or {}).get("idea")
    if not isinstance(idea, dict):
        raise HTTPException(422, "Idea မမှန်ပါ။")
    try:
        result = write_script(idea)
    except IdeaFlowError as exc:
        raise HTTPException(400, str(exc)) from exc
    state = store.create(
        {"script": result["script"], "genres": [], "duration_minutes": None, "topic": result["title"]},
        origin="live" if not settings().get("stub_mode", True) else "stub",
    )
    source_video_ids = [
        str(ref.get("video_id"))
        for ref in (idea.get("sources") or [])
        if isinstance(ref, dict) and ref.get("video_id")
    ]
    record_used_topic(state["id"], result.get("title") or idea.get("title") or "", source_video_ids,
                      script=result.get("script") or "")
    return {**result, "job_id": state["id"]}


@app.post("/api/idea/own-script")
def idea_own_script(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    # Owner's own script path: never removed. No LLM call, no cost.
    script = str((payload or {}).get("script") or "").strip()
    title = str((payload or {}).get("title") or "").strip()
    if not script:
        raise HTTPException(422, "Script ရေးပါ။")
    if not title:
        title = script.splitlines()[0].strip()[:60] or "ကိုယ်ပိုင် script"
    state = store.create(
        {"script": script, "genres": [], "duration_minutes": None, "topic": title},
        origin="live" if not settings().get("stub_mode", True) else "stub",
    )
    return {"script": script, "char_count": len(script), "title": title, "job_id": state["id"]}


@app.post("/api/jobs/{job_id}/voice/start")
def start_voice(job_id: str) -> dict[str, Any]:
    import subprocess
    import sys
    folder = _job_folder(job_id)
    if not folder.exists():
        raise HTTPException(404, "Job မတွေ့ပါ။")
    repo = ROOT.parent
    python = repo / ".venv-voice" / "Scripts" / "python.exe"
    if not python.exists():
        python = Path(sys.executable)
    try:
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        log_dir = folder / "voice_job"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = open(log_dir / "local_voice.log", "a", encoding="utf-8")
        log_file.write("\n--- Resume voice ---\n")
        log_file.flush()
        subprocess.Popen(
            [str(python), "-X", "utf8", "-u", "-m", "app.local_voice", "--job", str(folder), "--voice", "oarya"],
            cwd=str(repo),
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
    except Exception as exc:
        raise HTTPException(500, f"Voice မစတင်နိုင်ပါ။ ({sanitize_error(str(exc))[:160]})") from exc
    return {"job_id": job_id, "status": "voice_started"}


@app.post("/api/jobs/{job_id}/voice/cloud")
def start_cloud_voice(job_id: str) -> dict[str, Any]:
    import subprocess
    import sys
    folder = _job_folder(job_id)
    if not folder.exists():
        raise HTTPException(404, "Job မတွေ့ပါ။")
    repo = ROOT.parent
    try:
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        log_dir = folder / "voice_job"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = open(log_dir / "cloud_voice.log", "a", encoding="utf-8")
        log_file.write("\n--- Cloud voice (Kaggle) ---\n")
        log_file.flush()
        try:
            (log_dir / "cloud_voice_start.json").write_text(
                json.dumps({"started_at": time.time()}), encoding="utf-8")
        except OSError:
            pass
        proc = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-u", "-m", "app.kaggle_voice", f"jobs/{job_id}"],
            cwd=str(repo),
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        (log_dir / "cloud_voice.pid").write_text(str(proc.pid), encoding="utf-8")
        # Nara auto-start: when the Kaggle watcher exits and narration is
        # back, measure beat times in the background so it overlaps Flow
        # image generation. Local/offline only, no quota.
        import threading

        def _nara_after_voice() -> None:
            try:
                proc.wait()
                from .nara_timing import start_prewarm
                start_prewarm(folder)
            except Exception:
                pass

        threading.Thread(target=_nara_after_voice, daemon=True,
                         name=f"nara-after-voice-{job_id}").start()
    except Exception as exc:
        raise HTTPException(500, f"Cloud voice မစတင်နိုင်ပါ။ ({sanitize_error(str(exc))[:160]})") from exc
    return {"job_id": job_id, "status": "cloud_voice_started"}


@app.post("/api/jobs/{job_id}/voice/stop")
def stop_voice(job_id: str) -> dict[str, Any]:
    import subprocess
    folder = _job_folder(job_id)
    if not folder.exists():
        raise HTTPException(404, "Job မတွေ့ပါ။")
    result: dict[str, Any] = {"job_id": job_id}
    try:
        from .kaggle_voice import stop_cloud_voice
        result["kaggle"] = stop_cloud_voice(str(folder))
    except Exception as exc:
        result["kaggle_error"] = sanitize_error(str(exc))[:160]
    pid_path = folder / "voice_job" / "cloud_voice.pid"
    if pid_path.exists():
        try:
            pid = int(pid_path.read_text(encoding="utf-8").strip())
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, timeout=15)
            result["poller_killed"] = pid
        except Exception:
            pass
    log_path = folder / "voice_job" / "cloud_voice.log"
    try:
        with open(log_path, "a", encoding="utf-8") as f:
            f.write("\n--- Stop voice (user) ---\n")
    except Exception:
        pass
    result["status"] = "stopped"
    return result


@app.get("/api/jobs/{job_id}/voice/narration")
def voice_narration(job_id: str):
    path = store.path(job_id) / "voice_job" / "narration.mp3"
    if not path.is_file():
        raise HTTPException(404, "Narration မရှိသေးပါ။")
    return FileResponse(path, media_type="audio/mpeg")

def _voice_total_chunks(folder: Path) -> int:
    chunks_path = folder / "voice_job" / "chunks.json"
    if not chunks_path.exists():
        return 0
    try:
        data = json.loads(chunks_path.read_text(encoding="utf-8"))
        chunks = data.get("chunks") if isinstance(data, dict) else data
        return len(chunks) if isinstance(chunks, list) else 0
    except (OSError, ValueError, UnicodeDecodeError):
        return 0


def _voice_run_segment(log_text: str) -> str:
    marker = "--- Cloud voice (Kaggle) ---"
    index = log_text.rfind(marker)
    return log_text[index + len(marker):] if index >= 0 else log_text


def _read_voice_progress(folder: Path) -> dict[str, Any]:
    voice_dir = folder / "voice_job"
    status_path = voice_dir / "status.json"
    cloud_log_path = voice_dir / "cloud_voice.log"
    log = ""
    for log_name in ("local_voice.log", "cloud_voice.log"):
        log_path = voice_dir / log_name
        if log_path.exists():
            try:
                log += log_path.read_text(encoding="utf-8", errors="replace")[-4000:]
            except OSError:
                pass
    cloud_text = ""
    if cloud_log_path.exists():
        try:
            cloud_text = cloud_log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            cloud_text = ""
    segment = _voice_run_segment(cloud_text) if cloud_text else log
    lines = [line.strip() for line in segment.replace("\r", "\n").splitlines() if line.strip()]
    total = _voice_total_chunks(folder)
    now = time.time()
    explicit_start: float | None = None
    start_path = voice_dir / "cloud_voice_start.json"
    if start_path.exists():
        try:
            explicit_start = float(json.loads(start_path.read_text(encoding="utf-8")).get("started_at"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            explicit_start = None
    log_mtime = cloud_log_path.stat().st_mtime if cloud_log_path.exists() else now
    birth_time = log_mtime
    if cloud_log_path.exists():
        try:
            stat = cloud_log_path.stat()
            birth_time = float(getattr(stat, "st_birthtime", None) or stat.st_ctime or stat.st_mtime)
        except OSError:
            birth_time = log_mtime
    start_ts = explicit_start if explicit_start is not None else birth_time
    status_data: dict[str, Any] | None = None
    status_mtime = 0.0
    if status_path.exists():
        try:
            loaded = json.loads(status_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                status_data = loaded
                status_mtime = status_path.stat().st_mtime
        except (OSError, ValueError, UnicodeDecodeError, json.JSONDecodeError):
            status_data = None
    fresh_status = status_data is not None and (explicit_start is None or status_mtime >= explicit_start - 2.0)
    status_chunks = (status_data.get("chunks") or []) if status_data else []
    status_done = sum(1 for c in status_chunks
                      if isinstance(c, dict) and c.get("status") in ("done", "completed"))
    status_state = str((status_data or {}).get("state") or (status_data or {}).get("status") or "").lower()
    status_total = (len(status_chunks) or int((status_data or {}).get("total") or 0)) if status_data else 0
    if status_total:
        total = status_total
    has_stop_marker = "--- Stop voice (user) ---" in segment
    traceback_index = segment.rfind("Traceback (most recent call last):")
    has_error = traceback_index >= 0
    completed_marker = ("ရပြီ: voice_job/narration.mp3" in segment
                        or "{'state': 'completed'" in segment)
    kernel_statuses = re.findall(r"KernelWorkerStatus\.([A-Za-z_]+)", segment)
    last_kernel_status = kernel_statuses[-1].upper() if kernel_statuses else ""
    has_push_done = ("Kernel version" in segment or "successfully pushed" in segment
                     or "$ kaggle kernels status" in segment)
    downloading = any(marker in segment for marker in (
        "$ kaggle kernels output", "kaggle kernels output", "Output download",
        "Narration ပြန်ယူနေတယ်"))
    download_match = None
    for match in re.finditer(
            r"Output download (\d+)s: ([^;]+?) downloaded \(([^)]+)\); timeout (\d+)s", segment):
        download_match = match
    download_info = None
    if download_match:
        download_info = {
            "elapsed_seconds": int(download_match.group(1)),
            "downloaded": download_match.group(2).strip(),
            "largest": download_match.group(3).strip(),
            "timeout_seconds": int(download_match.group(4)),
        }

    error_text = ""
    stage = "not_started"
    status_value = "not_started"
    message = ""
    if has_error:
        tail = [line for line in segment[traceback_index:].replace("\r", "\n").splitlines() if line.strip()]
        error_text = (tail[-1] if tail else "Voice error — log ကြည့်ပါ။")[:300]

    if fresh_status and (status_state in ("completed", "done") or (total and status_done >= total)):
        stage = "done"
        status_value = "completed"
        done = status_done or int((status_data or {}).get("done") or (status_data or {}).get("completed") or 0)
        message = "Done — narration ရပါပြီ။"
    elif fresh_status and status_state in ("failed", "error"):
        stage = "error"
        status_value = "failed"
        error_text = str((status_data or {}).get("error") or error_text or "Voice error — log ကြည့်ပါ။")[:300]
        message = error_text
        done = status_done
    elif has_stop_marker and not completed_marker:
        stage = "stopped"
        status_value = "stopped"
        done = status_done
        message = "Voice ရပ်ထားပါတယ် — user stop"
    elif has_error:
        stage = "error"
        status_value = "failed"
        done = status_done
        message = error_text
    elif downloading:
        stage = "downloading"
        status_value = "downloading_output"
        done = total
        if download_match:
            message = download_match.group(0)[:300]
        else:
            detail = [line for line in lines
                      if "Output" in line or "Narration" in line or "kaggle kernels output" in line]
            message = (detail[-1] if detail else "Narration download စတင်နေသည်…")[:300]
    elif completed_marker and not has_error:
        stage = "done"
        status_value = "completed"
        done = total or status_done
        message = "Done — narration ရပါပြီ။"
    elif "$ kaggle kernels push" in segment or "Kaggle GPU kernel" in segment or kernel_statuses:
        if not has_push_done:
            stage = "uploading"
            status_value = "cloud_running"
            done = 0
            push_lines = [line for line in lines
                          if "push" in line or "Kaggle GPU kernel" in line]
            message = (push_lines[-1] if push_lines else "Kaggle kernel တင်နေသည်…")[:300]
        elif last_kernel_status == "QUEUED":
            stage = "queued"
            status_value = "cloud_running"
            done = 0
            queued_lines = [line for line in lines if "KernelWorkerStatus.QUEUED" in line]
            message = (queued_lines[-1] if queued_lines else "Kaggle GPU queue စောင့်နေသည်…")[:300]
        elif last_kernel_status == "RUNNING" or "စောင့်နေတယ်" in segment:
            stage = "generating"
            status_value = "cloud_running"
            done = status_done
            wait_lines = [line for line in lines if "စောင့်နေတယ်" in line]
            message = (wait_lines[-1] if wait_lines else "Kaggle GPU မှာ အသံထုတ်နေသည်…")[:300]
        else:
            stage = "queued"
            status_value = "cloud_running"
            done = 0
            message = "Kaggle GPU queue စောင့်နေသည်…"
    elif ("$ kaggle datasets" in segment or "Kaggle private dataset" in segment
          or "Chunks " in segment or segment.strip()):
        stage = "uploading"
        status_value = "cloud_running"
        done = 0
        upload_lines = [line for line in lines
                        if any(key in line for key in ("Starting upload", "Upload successful",
                                                       "private dataset", "datasets", "Chunks "))]
        message = (upload_lines[-1] if upload_lines else (lines[-1] if lines else "Cloud voice စတင်နေသည်…"))[:300]
    else:
        stage = "not_started"
        status_value = "not_started"
        done = status_done
        message = "Voice မစတင်ရသေးပါ။"

    if stage == "done":
        done = done or total
    if stage in ("uploading", "queued", "generating", "downloading"):
        done = min(done, total) if total else done
    updated_source = max(log_mtime, status_mtime if fresh_status else 0.0)
    updated_seconds = max(0.0, now - updated_source)
    running = stage in ("uploading", "queued", "generating", "downloading")
    stale = bool(running and updated_seconds > 60)
    if stage == "not_started":
        elapsed = 0.0
    elif stage == "done":
        if explicit_start is not None:
            end_time = max(log_mtime, status_mtime if fresh_status else 0.0, explicit_start)
            elapsed = max(0.0, end_time - explicit_start)
        else:
            seconds_match = re.search(r"\{'state':\s*'completed',\s*'seconds':\s*(\d+)", cloud_text)
            if seconds_match:
                elapsed = float(seconds_match.group(1))
            else:
                elapsed = max(0.0, updated_source - birth_time)
    elif running:
        elapsed = max(0.0, now - start_ts)
    else:
        elapsed = max(0.0, log_mtime - start_ts)
    if stale:
        message = f"နောက်ဆုံး log update မှာ {int(updated_seconds)}s ကြာပြီ — process ရပ်နေသလား စစ်ပါ / Stop နှိပ်နိုင်ပါသည်။ ({message})"[:360]
    return {
        "job_id": folder.name,
        "status": status_value,
        "stage": stage,
        "done": int(done or 0),
        "total": int(total or 0),
        "current": str((status_data or {}).get("current") or "") if fresh_status else "",
        "log": log,
        "message": message,
        "error": error_text,
        "elapsed_seconds": round(elapsed, 1),
        "updated_seconds": round(updated_seconds, 1),
        "stale": stale,
        "download": download_info,
    }


@app.get("/api/jobs/{job_id}/voice/progress")
def voice_progress(job_id: str) -> dict[str, Any]:
    folder = _job_folder(job_id)
    data = _read_voice_progress(folder)
    # Nara auto-start safety net: voice finished while app was closed or
    # watcher thread was lost -> first progress poll starts timing.
    if data.get("stage") == "done" and data.get("total") and data.get("done", 0) >= data["total"]:
        try:
            from .nara_timing import start_prewarm
            start_prewarm(folder)
        except Exception:
            pass
    return data


@app.get("/api/idea/current-script")
def current_script() -> dict[str, Any]:
    jobs_dir = ROOT.parent / "jobs"
    if not jobs_dir.exists():
        return {}
    folders = sorted(
        (f for f in jobs_dir.iterdir() if f.is_dir()),
        key=lambda f: f.stat().st_mtime, reverse=True,
    )
    for folder in folders:
        job_path = folder / "job.json"
        if not job_path.exists():
            continue
        try:
            data = json.loads(job_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        script = (data.get("input") or {}).get("script") or ""
        if script:
            return {
                "script": script,
                "char_count": len(script),
                "title": (data.get("input") or {}).get("topic") or "",
                "job_id": folder.name,
            }
    return {}


@app.get("/api/champions")
def list_champions() -> dict[str, Any]:
    state = champion_service.state()
    current = state.get("rounds", [])[-1] if state.get("rounds") else None
    return {"estimate": champion_service.estimate(), "progress": state.get("progress", {}), "round": current,
            "champions": (current or {}).get("shown", []), "reserve_count": len(state.get("reserve", [])),
            "last_choice": state.get("last_choice"), "error": state.get("error")}


@app.post("/api/champions", status_code=202)
def generate_champions() -> dict[str, Any]:
    state = champion_service.state()
    if state.get("progress", {}).get("running") and not champion_service.is_running():
        champion_service.recover_stale()
        state = champion_service.state()
    if state.get("progress", {}).get("running"):
        raise HTTPException(409, "Judge panel လုပ်ဆောင်နေဆဲဖြစ်ပါသည်။")
    WORKERS.submit(champion_service.run_round)
    return {"accepted": True, "estimate": champion_service.estimate(), "progress": {"state": "generating", "running": True}}


@app.post("/api/champions/{candidate_id}/choose")
def choose_champion(candidate_id: str) -> dict[str, Any]:
    try:
        chosen = champion_service.choose(candidate_id)
        created_at = now()
        batch_id = f"champion-{candidate_id}-{created_at.replace(':', '').replace('+', '')}"
        idea = {"id": f"idea-{candidate_id}-{''.join(ch for ch in created_at if ch.isdigit())}", "title_my": chosen["title_my"], "hook_my": chosen["hook_my"], "angle_my": chosen["mechanism"], "why_it_works_my": chosen["changed_view"], "setting_my": chosen["concrete_example"], "chosen": True, "champion_id": candidate_id, "source_seed_ids": chosen.get("source_seed_ids", [])}
        batch = {"id": batch_id, "created_at": created_at, "updated_at": created_at, "hint": "Task 014 champion", "count": 1, "metadata": {"mode": "champion", "bucket": chosen.get("bucket")}, "chosen_idea_id": idea["id"], "ideas": [idea]}
        idea_store.save_batch(batch)
        return {"chosen": chosen, "idea_id": idea["id"], "batch_id": batch_id}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.delete("/api/champions/{candidate_id}")
def delete_champion(candidate_id: str) -> dict[str, Any]:
    try:
        return champion_service.delete(candidate_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.get("/api/research")
def get_research(version: str | None = None) -> dict[str, Any]:
    try:
        return research_service.view(version)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Research version မတွေ့ပါ။") from exc


@app.get("/api/research/versions/{version_id}")
def get_research_version(version_id: str) -> dict[str, Any]:
    try:
        return research_service.view(version_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Research version မတွေ့ပါ။") from exc


@app.post("/api/research/resume", status_code=202)
def resume_research(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    version_id = payload.get("version_id") if isinstance(payload, dict) else None
    if version_id is not None and not isinstance(version_id, str):
        raise HTTPException(422, "version_id မမှန်ပါ။")
    try:
        idea_id, new_version_id = research_service.begin_resume(version_id or None)
    except ResearchPackError as exc:
        raise HTTPException(422, str(exc)) from exc
    WORKERS.submit(research_service.execute, idea_id, new_version_id)
    return {"accepted": True, "idea_id": idea_id, "version_id": new_version_id,
            "resumed_from": version_id, "estimate": research_service.estimate()}


@app.post("/api/research/run", status_code=202)
def run_research() -> dict[str, Any]:
    try:
        idea_id, version_id = research_service.begin()
    except ResearchPackError as exc:
        raise HTTPException(422, str(exc)) from exc
    WORKERS.submit(research_service.execute, idea_id, version_id)
    return {"accepted": True, "idea_id": idea_id, "version_id": version_id, "estimate": research_service.estimate()}


@app.get("/api/script")
def get_script_stage(version: str | None = None) -> dict[str, Any]:
    try:
        return script_service.view(version)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Script version မတွေ့ပါ။") from exc


@app.get("/api/script/versions/{version_id}")
def get_script_stage_version(version_id: str) -> dict[str, Any]:
    try:
        return script_service.view(version_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Script version မတွေ့ပါ။") from exc


@app.post("/api/script/run", status_code=202)
def run_script_stage() -> dict[str, Any]:
    try:
        idea_id, run_id = script_service.begin()
    except ScriptStageError as exc:
        raise HTTPException(422, str(exc)) from exc
    WORKERS.submit(script_service.execute, idea_id, run_id)
    return {"accepted": True, "idea_id": idea_id, "run_id": run_id, "version_id": run_id,
            "estimate": script_service.estimate("full")}


@app.post("/api/script/resume", status_code=202)
def resume_script_stage(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    run_id = ((payload.get("run_id") or payload.get("version_id"))
              if isinstance(payload, dict) else None)
    if run_id is not None and not isinstance(run_id, str):
        raise HTTPException(422, "run_id မမှန်ပါ။")
    try:
        idea_id, new_run_id = script_service.begin_resume(run_id or None)
    except ScriptStageError as exc:
        raise HTTPException(422, str(exc)) from exc
    WORKERS.submit(script_service.execute, idea_id, new_run_id)
    return {"accepted": True, "idea_id": idea_id, "run_id": new_run_id,
            "version_id": new_run_id, "resumed_from": run_id,
            "estimate": script_service.estimate()}


@app.post("/api/script/send-to-job", status_code=202)
def send_stage_script_to_job(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    version_id = payload.get("version_id") if isinstance(payload, dict) else None
    edited_text = payload.get("edited_text") if isinstance(payload, dict) else None
    if version_id is not None and not isinstance(version_id, str):
        raise HTTPException(422, "version_id မမှန်ပါ။")
    if edited_text is not None and (not isinstance(edited_text, str) or not edited_text.strip()):
        raise HTTPException(422, "ပြင်ထားသော script စာသား မရှိပါ။")
    try:
        selected = script_service.script_for_send(version_id or None)
        if edited_text:
            selected = {**selected, "text": edited_text.strip()}
        state = store.create(
            {"script": selected["text"], "genres": [], "duration_minutes": None, "topic": selected["title"]},
            origin="live" if not settings().get("stub_mode", True) else "stub",
        )
        script_service.mark_sent(
            selected["idea_id"], state["id"], selected.get("run_id"),
            selected.get("version_id"), selected.get("research_version_id"),
        )
        WORKERS.submit(run_job, state["id"])
        return {
            "job_id": state["id"], "script": selected["text"], "idea_id": selected["idea_id"],
            "version_id": selected.get("version_id"), "kind": selected.get("kind"),
            "label_my": selected.get("label_my"),
            "research_version_id": selected.get("research_version_id"),
        }
    except ScriptStageError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.post("/api/seeds/refresh")
def refresh_seed_selection() -> dict[str, Any]:
    try:
        return seed_bank.select(seed_bank.refresh(force=False))
    except SeedBankError as exc:
        raise HTTPException(502, str(exc)) from exc


@app.post("/api/seeds/confirm")
def confirm_seed_selection() -> dict[str, Any]:
    try:
        return seed_bank.confirm()
    except SeedBankError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/seeds/extract")
def extract_seeds(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    ids = payload.get("video_ids") if isinstance(payload, dict) else None
    if ids is not None and (not isinstance(ids, list) or not all(isinstance(item, str) for item in ids)):
        raise HTTPException(422, "Video ID စာရင်း မမှန်ပါ။")
    try:
        return seed_bank.extract(ids=ids)
    except SeedBankError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/ideas")
def list_idea_batches() -> dict[str, Any]:
    return {"batches": idea_store.list_batches()}


@app.get("/api/usage")
def model_usage() -> dict[str, Any]:
    configured = settings().get("quota_counter_path") or model_usage_path()
    snapshot = DailyModelCounter(configured).snapshot()
    snapshot["cost"] = CostLedger(settings().get("cost_usage_path") or cost_usage_path()).summary()
    return snapshot


@app.post("/api/ideas", status_code=201)
def generate_ideas(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise HTTPException(422, "အချက်အလက်ပုံစံ မမှန်ကန်ပါ။")
    hint = payload.get("hint", "")
    count = payload.get("count", 10)
    if not isinstance(hint, str) or len(hint) > 500:
        raise HTTPException(422, "အကြံပြုချက်သည် စာသား ၅၀၀ လုံးထက် မပိုရပါ။")
    if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= 30:
        raise HTTPException(422, "အကြံအရေအတွက်သည် ၁ မှ ၃၀ အတွင်း ဖြစ်ရပါမည်။")
    try:
        return IdeaEngine(idea_store, settings()).generate(hint, count)
    except IdeaGenerationError as exc:
        raise HTTPException(502, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, "အကြံများ ထုတ်ပေး၍ မရပါ။ ထပ်ကြိုးစားပါ။") from exc


@app.post("/api/ideas/{idea_id}/choose")
def choose_idea(idea_id: str) -> dict[str, Any]:
    try:
        batch, idea = idea_store.choose(idea_id)
        return {"chosen": idea, "batch_id": batch["id"]}
    except FileNotFoundError as exc:
        raise HTTPException(404, "ရွေးချယ်ထားသော အကြံ မတွေ့ပါ။") from exc


@app.post("/api/ideas/{idea_id}/source-pack", status_code=201)
def build_source_pack(idea_id: str) -> dict[str, Any]:
    try:
        return SourcePackEngine(idea_store, source_pack_store, settings()).build(idea_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "ရွေးထားသော အကြံ မတွေ့ပါ။") from exc
    except SourcePackError as exc:
        raise HTTPException(502, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, "Source pack ထုတ်၍ မရပါ။ ထပ်ကြိုးစားပါ။") from exc


@app.get("/api/ideas/{idea_id}/source-pack")
def get_source_pack(idea_id: str) -> dict[str, Any]:
    try:
        return source_pack_store.get(idea_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Source pack မရှိသေးပါ။") from exc


@app.post("/api/ideas/{idea_id}/source-pack/selection")
def select_source_pack_ingredients(idea_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise HTTPException(422, "ရွေးချယ်မှု ပုံစံ မမှန်ကန်ပါ။")
    selected_ids = payload.get("selected_ids", [])
    selected_texts = payload.get("selected_texts", [])
    if not isinstance(selected_ids, list) or not all(isinstance(item, int) and not isinstance(item, bool) and item >= 0 for item in selected_ids):
        raise HTTPException(422, "ရွေးချယ်ထားသော စာရင်း မမှန်ကန်ပါ။")
    if not isinstance(selected_texts, list) or not all(isinstance(item, str) for item in selected_texts):
        raise HTTPException(422, "ရွေးချယ်ထားသော စာရင်း မမှန်ကန်ပါ။")
    try:
        return SourcePackEngine(idea_store, source_pack_store, settings()).select(idea_id, selected_ids, selected_texts)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Source pack မရှိသေးပါ။") from exc


@app.post("/api/ideas/{idea_id}/script", status_code=201)
def generate_idea_script(idea_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        ScriptWriter(idea_store, settings()).generate(idea_id, payload.get("length", "normal") if isinstance(payload, dict) else "normal")
        return ScriptWriter(idea_store, settings()).current(idea_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "ရွေးထားသော အကြံ မတွေ့ပါ။") from exc
    except ScriptWriterError as exc:
        raise HTTPException(502, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, "Script ရေး၍ မရပါ။ ထပ်ကြိုးစားပါ။") from exc


@app.get("/api/ideas/{idea_id}/script")
def get_idea_script(idea_id: str) -> dict[str, Any]:
    try:
        return ScriptWriter(idea_store, settings()).current(idea_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Script မရှိသေးပါ။") from exc
    except ScriptWriterError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.put("/api/ideas/{idea_id}/script")
def save_idea_script(idea_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict) or not isinstance(payload.get("text"), str):
        raise HTTPException(422, "Script စာသား လိုအပ်ပါသည်။")
    try:
        return ScriptWriter(idea_store, settings()).save_edit(idea_id, payload["text"])
    except FileNotFoundError as exc:
        raise HTTPException(404, "Script မရှိသေးပါ။") from exc
    except ScriptWriterError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/ideas/{idea_id}/script/restore")
def restore_idea_script(idea_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return ScriptWriter(idea_store, settings()).restore(idea_id, payload.get("version_id", ""))
    except FileNotFoundError as exc:
        raise HTTPException(404, "Script version မတွေ့ပါ။") from exc


@app.get("/api/ideas/{idea_id}/script.txt")
def download_idea_script(idea_id: str):
    try:
        current = ScriptWriter(idea_store, settings()).current(idea_id)["current"]
    except (FileNotFoundError, ScriptWriterError) as exc:
        raise HTTPException(404, "Script မရှိသေးပါ။") from exc
    path = ideas_path() / "scripts" / f"{idea_id}.txt"
    path.write_text(current["text"], encoding="utf-8")
    return FileResponse(path, media_type="text/plain; charset=utf-8", filename=f"script-{idea_id}.txt", content_disposition_type="attachment")


@app.post("/api/ideas/{idea_id}/script/send-to-job", status_code=202)
def send_idea_script_to_job(idea_id: str) -> dict[str, Any]:
    try:
        current = ScriptWriter(idea_store, settings()).current(idea_id)["current"]
        idea = idea_store.find_idea(idea_id)[1]
        state = store.create({"script": current["text"], "genres": [], "duration_minutes": None, "topic": idea.get("title_my")}, origin="live" if not settings().get("stub_mode", True) else "stub")
        ScriptWriter(idea_store, settings())._save({**ScriptWriter(idea_store, settings()).get(idea_id), "sent_job_id": state["id"]})
        WORKERS.submit(run_job, state["id"])
        return {"job_id": state["id"], "script": current["text"]}
    except (FileNotFoundError, ScriptWriterError) as exc:
        raise HTTPException(404, "ပို့ရန် Script မရှိသေးပါ။") from exc


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "mode": "local"}


@app.get("/api/server-info")
def server_info() -> dict[str, Any]:
    info = lan_server_info(8000)
    info["firewall_help_my"] = FIREWALL_HELP_MY
    return info


@app.get("/api/music-options")
def music_options() -> dict[str, Any]:
    return _music_guide()

@app.post("/api/jobs", status_code=202)
def create_job(request: CreateJobRequest) -> dict:
    payload = request.model_dump()
    # Legacy clients may still send style_id/presentation; with the preset
    # fields removed from the model those extras never reach the payload,
    # and they are ignored rather than rejected (no 422, no style state).
    payload.pop("style_id", None)
    payload.pop("presentation", None)
    # Origin marker (Task 005): stub/test jobs are stamped so the UI job
    # list can hide them; owner jobs (live mode, or legacy jobs without
    # the marker) always show.
    state = store.create(payload, origin="stub" if settings().get("stub_mode", True) else "live")
    WORKERS.submit(run_job, state["id"])
    return store.load(state["id"])

@app.get("/api/jobs")
def list_jobs() -> list[dict]:
    # Only real owner jobs in the UI list: positively-marked stub/test
    # jobs are hidden (they still open by direct link). Legacy jobs
    # without an origin marker always show.
    jobs = [job for job in store.list() if job.get("origin") not in {"stub", "test"}]
    for job in jobs:
        job["voice_chunks_exists"] = (store.path(job["id"]) / "voice_job" / "chunks.json").is_file()
        _inp = job.get("input") or {}
        job["display_title"] = (_inp.get("topic") or _inp.get("title") or "Project")[:60]
        job.update(_voice_fields(store.path(job["id"])))
        job.update(_flow_fields(store.path(job["id"])))
        job["deletion_requested"] = (store.path(job["id"]) / ".delete_requested").is_file()
        payload = job.get("payload") or {}
        if job["display_title"] == "Project":
            job["display_title"] = (job.get("title") or payload.get("topic") or job.get("topic") or "Project")[:60]
    return jobs

def _delete_one_job(job_id: str) -> dict[str, Any]:
    """Delete exactly one job folder, or mark it pending if a writer is active.

    Never touches the store root or any other job. A stale queued/running
    status with no active worker in this process is normalized to failed
    first, so such a job does not become permanently undeletable.
    """
    if not isinstance(job_id, str) or not JOB_ID_PATTERN.fullmatch(job_id):
        return {"id": job_id, "status": "failed", "message": "Job ID မမှန်ကန်ပါ။"}
    try:
        state = store.load(job_id)
    except FileNotFoundError:
        return {"id": job_id, "status": "failed", "message": "Job မတွေ့ပါ။"}
    except Exception as exc:
        return {"id": job_id, "status": "failed", "message": sanitize_error(str(exc))[:200]}
    # Stop any voice process for this job first, so deleting a project
    # also stops its running voice (local poller + Kaggle session).
    try:
        stop_voice(job_id)
    except Exception:
        pass
    with _LIVE_FLOW_LOCK:
        live_running = job_id in _LIVE_FLOW_RUNNING
    with _ACTIVE_JOBS_LOCK:
        pipeline_active = job_id in _ACTIVE_JOBS
    if live_running or pipeline_active:
        try:
            store.request_deletion(job_id)
            return {"id": job_id, "status": "pending", "message": "လုပ်ဆောင်နေသောကြောင့် ပြီးဆုံးသည်နှင့် ဖျက်ရန် တောင်းဆိုထားပါသည်။"}
        except Exception as exc:
            return {"id": job_id, "status": "failed", "message": sanitize_error(str(exc))[:200]}
    try:
        if state.get("status") in {"queued", "running"}:
            with lock_for(job_id):
                current = store.load(job_id)
                current["status"] = "failed"
                current["error"] = "stale status cleared for deletion (no active worker)"
                store.save(current)
        store.delete(job_id)
        remove_used_topic(job_id)
        return {"id": job_id, "status": "deleted", "message": "ဖျက်ပြီးပါပြီ။"}
    except FileNotFoundError:
        return {"id": job_id, "status": "failed", "message": "Job မတွေ့ပါ။"}
    except Exception as exc:
        return {"id": job_id, "status": "failed", "message": sanitize_error(str(exc))[:200]}


@app.post("/api/jobs/{job_id}/visual/prompts")
def visual_prompts(job_id: str) -> dict:
    folder = _job_folder(job_id)
    chunks_path = folder / "voice_job" / "chunks.json"
    if not chunks_path.exists():
        raise HTTPException(404, "Chunks မရှိသေးပါ။ Voice အရင် ထုတ်ပါ။")
    from .visual_prompts import generate_visual_prompts
    try:
        items = generate_visual_prompts(folder)
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc
    return {"items": items}

@app.get("/api/jobs/{job_id}/visual/prompts")
def visual_prompts_get(job_id: str) -> dict:
    folder = _job_folder(job_id)
    path = folder / "visual_prompts.json"
    if not path.exists():
        return {"items": []}
    items = json.loads(path.read_text(encoding="utf-8"))
    # Design A: prompts/text unchanged; Nara only corrects beat times
    # (cached per job). Failure keeps estimated times + warning.
    from .nara_timing import correct_beat_items
    items, timing = correct_beat_items(folder, items)
    return {"items": items, "timing": timing}

@app.get("/api/jobs/{job_id}/visual/prompts.txt")
def visual_prompts_txt(job_id: str):
    from fastapi.responses import PlainTextResponse
    folder = _job_folder(job_id)
    path = folder / "visual_prompts.json"
    if not path.exists():
        raise HTTPException(404, "Prompts မရှိသေးပါ။")
    items = json.loads(path.read_text(encoding="utf-8"))
    text = "\n\n".join(f"{it['serial']}. {it['prompt']}" for it in items)
    return PlainTextResponse(text, headers={
        "Content-Disposition": "attachment; filename=image-prompts.txt"})

@app.get("/api/jobs/{job_id}/timeline")
def timeline(job_id: str) -> dict:
    folder = _job_folder(job_id)
    status_path = folder / "voice_job" / "status.json"
    chunks_path = folder / "voice_job" / "chunks.json"
    if not status_path.exists() or not chunks_path.exists():
        return {"items": []}
    status = json.loads(status_path.read_text(encoding="utf-8"))
    chunks = json.loads(chunks_path.read_text(encoding="utf-8"))
    if isinstance(chunks, dict):
        chunks = chunks.get("chunks") or []
    texts = {c.get("id"): c.get("text", "") for c in chunks if isinstance(c, dict)}
    items = []
    start = 0.0
    for i, c in enumerate(status.get("chunks") or [], 1):
        dur = float(c.get("seconds", 0)) + 0.2
        items.append({"serial": i, "start": round(start, 2),
                      "end": round(start + dur, 2),
                      "chunk": texts.get(c.get("id"), "")})
        start += dur
    beats = []
    timing = {"source": "estimated", "warning": None}
    vp = folder / "visual_prompts.json"
    images_dir = folder / "images"
    image_files = sorted(p.name for p in images_dir.glob("*")
                         if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}) if images_dir.exists() else []
    if vp.exists():
        from .nara_timing import correct_beat_items
        vp_items, timing = correct_beat_items(
            folder, json.loads(vp.read_text(encoding="utf-8")))
        for i, it in enumerate(vp_items, 1):
            beats.append({"serial": i, "start": it.get("start", 0),
                          "end": it.get("end", 0), "seconds": it.get("seconds", 0),
                          "text": it.get("beat_text") or it.get("chunk", ""),
                          "suggestion": it.get("edit_suggestion", ""),
                          "image": image_files[i-1] if i-1 < len(image_files) else None})
    return {"items": items, "beats": beats, "images": image_files,
            "timing": timing,
            "has_video": (folder / "video.mp4").exists()}

@app.get("/api/jobs/{job_id}/images/{name}")
def job_image(job_id: str, name: str):
    path = _job_folder(job_id) / "images" / Path(name).name
    if not path.exists():
        raise HTTPException(404, "ပုံ မရှိပါ။")
    return FileResponse(path)

@app.post("/api/jobs/{job_id}/upload-images-zip")
async def upload_images_zip(job_id: str, request: Request) -> dict:
    import shutil
    folder = _job_folder(job_id)
    data = await request.body()
    if not data:
        raise HTTPException(400, "Zip file မပါပါ။")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise HTTPException(400, "Zip file မမှန်ပါ။") from exc
    expected_total = _expected_image_count(folder)
    with zf:
        ordered = _validate_zip_images(zf, expected_total)
        staging_dir = folder / ".images_upload_tmp"
        if staging_dir.exists():
            shutil.rmtree(staging_dir)
        staging_dir.mkdir(parents=True)
        try:
            for serial, name in ordered:
                target = staging_dir / f"{serial:03d}{Path(name).suffix.lower()}"
                target.write_bytes(zf.read(name))
        except Exception as exc:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise HTTPException(400, f"Zip ထဲက ပုံကို ဖတ်၍ မရပါ။ ({sanitize_error(str(exc))[:120]})") from exc
    images_dir = folder / "images"
    old_dir = folder / ".images_upload_old"
    if old_dir.exists():
        shutil.rmtree(old_dir)
    if images_dir.exists():
        images_dir.rename(old_dir)
    staging_dir.rename(images_dir)
    if old_dir.exists():
        shutil.rmtree(old_dir, ignore_errors=True)
    (folder / "images.zip").write_bytes(data)
    return {"status": "done", "images": len(ordered),
            "serials": [serial for serial, _ in ordered]}

@app.post("/api/jobs/{job_id}/edit-suggestions")
def edit_suggestions(job_id: str) -> dict:
    folder = _job_folder(job_id)
    vp = folder / "visual_prompts.json"
    if not vp.exists():
        raise HTTPException(404, "Visual prompts မရှိသေးပါ။")
    items = json.loads(vp.read_text(encoding="utf-8"))
    lines = "\n".join(f"{it['serial']}. [{it.get('start',0):.1f}s-{it.get('end',0):.1f}s] {it.get('beat_text','')} | Image: {it.get('prompt','')[:120]}" for it in items)
    job = json.loads((folder / "job.json").read_text(encoding="utf-8")) if (folder / "job.json").exists() else {}
    script = (job.get("input") or {}).get("script", "")
    prompt = f"""You are a CapCut video editor for a Burmese stickman explainer video.
First read the FULL script to understand the whole story, tension arc, and where each beat sits.
Then give suggestions that fit the story context, not generic ones.

Full script:
{script[:12000]}

For each beat below, give ONE edit suggestion in Burmese with exact CapCut steps a beginner can follow:
which buttons to tap in order (e.g. ပုံကိုရွေး → Animation → Combo → Zoom In), and if SFX, name a sound in CapCut Audio library to search.
Keep tension: visual change every 3-5 seconds, slow zoom on static images, cut on important words.
Suggestion max 40 words each, step-by-step with arrows. Reply JSON only: {{"suggestions": [{{"serial": 1, "suggestion": "..."}}]}}

Beats:
{lines}"""
    from .llm import LLM
    from .jobs import JobStore
    from .settings import settings
    llm = LLM(JobStore(), config=settings())
    result = llm.generate("edit-suggestions", "edit_suggestions", prompt,
                          json_mode=True, job_type="edit_suggestions",
                          retry_empty=False, timeout_seconds=180)
    data = json.loads(result.text)
    sugg = {s["serial"]: s["suggestion"] for s in data.get("suggestions", [])}
    for it in items:
        it["edit_suggestion"] = sugg.get(it["serial"], "")
    vp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "done", "count": len(sugg)}

@app.post("/api/jobs/{job_id}/assemble-video")
def assemble(job_id: str) -> dict:
    import shutil, subprocess, sys
    folder = _job_folder(job_id)
    script = Path(__file__).resolve().parent.parent / "assemble_fade.py"
    if not script.exists():
        raise HTTPException(404, "assemble_fade.py မရှိပါ။")
    images = _validated_job_images(folder)
    timing_note = ""
    vp = folder / "visual_prompts.json"
    if vp.exists():
        from .nara_timing import correct_beat_items
        _, timing = correct_beat_items(
            folder, json.loads(vp.read_text(encoding="utf-8")))
        timing_note = (f"timing source: {timing.get('source')}"
                       + (f" — {timing['warning']}" if timing.get("warning") else "")
                       + "\n")
    previous = folder / "video.mp4"
    if previous.exists():
        shutil.copy2(previous, folder / "video_prev.mp4")
    log_path = folder / "assemble.log"
    started = time.time()
    base_status = {
        "state": "running", "started_at": started, "elapsed_seconds": 0,
        "images": len(images), "message": "Assemble လုပ်နေသည်…",
    }
    _write_assemble_status(folder, base_status)
    with _ASSEMBLE_ACTIVE_LOCK:
        _ASSEMBLE_ACTIVE.add(job_id)
    returncode = 0
    stdout_tail = ""
    try:
        with log_path.open("w", encoding="utf-8") as log_handle:
            log_handle.write("started\n" + timing_note + f"images: {len(images)}\n")
            log_handle.flush()
            proc = subprocess.Popen(
                [sys.executable, "-X", "utf8", "-u", str(script), f"jobs/{job_id}"],
                cwd=str(script.parent), stdout=log_handle, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace")
            last_write = started
            timeout_seconds = float(os.environ.get("ASSEMBLE_TIMEOUT_SECONDS", "900"))
            while proc.poll() is None:
                now_ts = time.time()
                elapsed_now = now_ts - started
                if elapsed_now > timeout_seconds:
                    proc.kill()
                    message = f"Assemble timeout ({int(timeout_seconds)}s) — log ကြည့်ပါ။"
                    _write_assemble_status(folder, {
                        **base_status, "state": "error", "elapsed_seconds": round(elapsed_now, 1),
                        "error": message, "message": message,
                    })
                    raise HTTPException(504, message)
                if now_ts - last_write >= 1.0:
                    _write_assemble_status(folder, {
                        **base_status, "state": "running",
                        "elapsed_seconds": round(elapsed_now, 1),
                        "message": f"Assemble လုပ်နေသည်… {int(elapsed_now)}s",
                    })
                    last_write = now_ts
                time.sleep(0.5)
            returncode = proc.returncode
    except HTTPException:
        raise
    except Exception as exc:
        message = f"Assemble မစနိုင်ပါ။ ({sanitize_error(str(exc))[:200]})"
        _write_assemble_status(folder, {
            **base_status, "state": "error", "elapsed_seconds": round(time.time() - started, 1),
            "error": message, "message": message,
        })
        raise HTTPException(502, message) from exc
    finally:
        with _ASSEMBLE_ACTIVE_LOCK:
            _ASSEMBLE_ACTIVE.discard(job_id)
    elapsed = time.time() - started
    try:
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        log_text = ""
    stdout_tail = log_text[-800:]
    if returncode != 0:
        log_lines = [line.strip() for line in log_text.splitlines() if line.strip()]
        error_line = (log_lines[-1] if log_lines else f"ffmpeg exit code {returncode}")[:400]
        message = f"Assemble error: {error_line}"
        _write_assemble_status(folder, {
            **base_status, "state": "error", "elapsed_seconds": round(elapsed, 1),
            "error": error_line, "message": message, "returncode": returncode,
        })
        raise HTTPException(502, error_line)
    video_path = folder / "video.mp4"
    size = video_path.stat().st_size if video_path.exists() else 0
    done_message = f"Video ပြီးပါပြီ — {size / (1024 * 1024):.1f} MB, {int(elapsed)}s"
    _write_assemble_status(folder, {
        **base_status, "state": "done", "elapsed_seconds": round(elapsed, 1),
        "video_size": size, "video_exists": video_path.exists(), "message": done_message,
    })
    return {"status": "done", "elapsed_seconds": round(elapsed, 1),
            "video_size": size, "images": len(images), "log": stdout_tail[-500:]}


@app.get("/api/jobs/{job_id}/assemble-status")
def assemble_status(job_id: str) -> dict[str, Any]:
    folder = _job_folder(job_id)
    path = _assemble_status_path(folder)
    data: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError, UnicodeDecodeError, json.JSONDecodeError):
            data = {}
    video_path = folder / "video.mp4"
    has_video = video_path.exists()
    if not data:
        data = {"state": "done" if has_video else "idle",
                "message": "Video ပြီးပါပြီ။" if has_video else "Assemble မလုပ်ရသေးပါ။"}
    if has_video:
        data.setdefault("video_size", video_path.stat().st_size)
    with _ASSEMBLE_ACTIVE_LOCK:
        active = job_id in _ASSEMBLE_ACTIVE
    if data.get("state") == "running" and not active:
        data["state"] = "error"
        data["error"] = "Assemble ရပ်သွားသလို ရှိသည် — log ကြည့်ပါ။"
        data["message"] = data["error"]
    data["active"] = active
    data["has_video"] = has_video
    data["job_id"] = job_id
    try:
        log_path = folder / "assemble.log"
        if log_path.exists():
            data["log_tail"] = log_path.read_text(encoding="utf-8", errors="replace")[-600:]
    except OSError:
        pass
    return data


@app.get("/api/jobs/{job_id}/edit-suggestions.html")
def edit_suggestions_html(job_id: str, download: int = 0):
    folder = _job_folder(job_id)
    content = _edit_suggestions_html(folder).encode("utf-8")
    headers = {}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="edit-suggestions-{job_id}.html"'
    return Response(content=content, media_type="text/html; charset=utf-8", headers=headers)


@app.get("/api/jobs/{job_id}/thumbnail.jpg")
def job_thumbnail(job_id: str, download: int = 0):
    folder = _job_folder(job_id)
    content = _thumbnail_jpeg(folder)
    headers = {}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="thumbnail-{job_id}.jpg"'
    return Response(content=content, media_type="image/jpeg", headers=headers)


@app.post("/api/jobs/{job_id}/export-package")
def export_package_prepare(job_id: str) -> dict[str, Any]:
    folder = _job_folder(job_id)
    package_path = folder / "export_package.zip"
    info = _build_export_package(folder, package_path)
    info["download_url"] = f"/api/jobs/{job_id}/export-package"
    return info


@app.get("/api/jobs/{job_id}/export-package")
def export_package(job_id: str):
    folder = _job_folder(job_id)
    package_path = folder / "export_package.zip"
    if not package_path.exists():
        _build_export_package(folder, package_path)
    return FileResponse(
        package_path, media_type="application/zip",
        filename=f"thalika-{job_id}-capcut-package.zip",
        content_disposition_type="attachment",
    )


@app.get("/api/jobs/{job_id}/video")
def video(job_id: str):
    path = _job_folder(job_id) / "video.mp4"
    if not path.exists():
        raise HTTPException(404, "Video မရှိသေးပါ။")
    return FileResponse(path, media_type="video/mp4")

@app.get("/api/resources")
def resources() -> dict:
    path = Path(__file__).resolve().parent / "resource-bank" / "index.json"
    if not path.exists():
        return {"items": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data if isinstance(data, list) else data.get("videos") or data.get("items") or []
    if isinstance(items, dict):
        items = list(items.values())
    out = []
    for it in items:
        if isinstance(it, dict) and it.get("title") and it.get("status", "dug") == "dug":
            out.append({"id": it.get("id") or it.get("video_id"), "title": it["title"],
                        "channel": it.get("channel") or ""})
    return {"items": out}

@app.post("/api/resources/unzip")
def resources_unzip() -> dict:
    import zipfile as _zf
    bank = Path(__file__).resolve().parent / "resource-bank"
    zips = sorted(bank.glob("resource-bank-bundle-*.zip"))
    if not zips:
        return {"ok": False, "message": "Bundle zip မရှိသေးပါ။"}
    latest = zips[-1]
    marker = bank / ".unzipped.json"
    stamp = {"zip": latest.name, "size": latest.stat().st_size}
    if marker.exists() and (bank / "index.json").exists():
        try:
            if json.loads(marker.read_text(encoding="utf-8")) == stamp:
                return {"ok": True, "zip": latest.name, "files": 0, "already": True}
        except Exception:
            pass
    count = 0
    with _zf.ZipFile(latest) as z:
        for info in z.infolist():
            name = info.filename
            target = (bank / name).resolve()
            if bank.resolve() not in target.parents and target != bank.resolve():
                continue
            if target.is_file() and target.stat().st_size == info.file_size:
                continue  # already extracted, do not rewrite
            z.extract(name, bank)
            count += 1
    marker.write_text(json.dumps(stamp), encoding="utf-8")
    return {"ok": True, "zip": latest.name, "files": count}

@app.get("/api/kaggle/quota")
def kaggle_quota() -> dict:
    import subprocess as _sp
    import sys as _sys
    try:
        env = {**os.environ, "KAGGLE_CONFIG_DIR": str(ROOT.parent)}
        out = _sp.run([_sys.executable, "-m", "kaggle", "quota"],
                      capture_output=True, text=True, timeout=60, env=env)
        text = (out.stdout or out.stderr or "")
        import re as _re
        m = _re.search(r"GPU\s+([\d.]+)h\s+([\d.]+)h\s+([\d.]+)h", text)
        if m:
            return {"text": f"GPU {m.group(2)}h / {m.group(3)}h ကျန်"}
        return {"text": text.strip()[-200:]}
    except Exception as exc:
        return {"text": sanitize_error(str(exc))[:200]}

@app.get("/api/trash")
def list_trash() -> list[dict]:
    trash = ROOT.parent / "trash"
    out = []
    if trash.exists():
        for f in sorted(trash.iterdir()):
            if f.is_dir():
                title = f.name
                try:
                    data = json.loads((f / "job.json").read_text(encoding="utf-8"))
                    title = ((data.get("payload") or {}).get("topic") or data.get("title") or f.name)[:60]
                except Exception:
                    pass
                out.append({"id": f.name, "display_title": title})
    return out

@app.post("/api/trash/{job_id}/restore")
def restore_trash(job_id: str) -> dict:
    import shutil as _sh
    src = ROOT.parent / "trash" / job_id
    if not JOB_ID_PATTERN.fullmatch(job_id) or not src.is_dir():
        raise HTTPException(404, "Trash မှာ မတွေ့ပါ။")
    dest = store.path(job_id)
    if dest.exists():
        raise HTTPException(409, "Project ရှိနေပြီ။")
    _sh.move(str(src), str(dest))
    return {"restored": True}

@app.delete("/api/trash/{job_id}")
def delete_trash(job_id: str) -> dict:
    import shutil as _sh
    src = ROOT.parent / "trash" / job_id
    if not JOB_ID_PATTERN.fullmatch(job_id) or not src.is_dir():
        raise HTTPException(404, "Trash မှာ မတွေ့ပါ။")
    _sh.rmtree(src)
    return {"deleted": True}

@app.delete("/api/jobs/{job_id}")
def delete_one_job(job_id: str) -> dict:
    return _delete_one_job(job_id)

@app.get("/api/jobs/delete-all/preflight")
def delete_all_preflight() -> dict[str, Any]:
    """Snapshot the explicit job IDs present right now (read-only).

    The confirmation POST deletes only these IDs; jobs created later are
    never swept up by re-listing the store.
    """
    ids = [job["id"] for job in store.list() if isinstance(job, dict) and isinstance(job.get("id"), str)]
    return {"ids": ids, "count": len(ids)}


@app.post("/api/jobs/delete-all")
def delete_all_jobs(payload: dict[str, Any]) -> dict[str, Any]:
    # The UI sends this only from an explicit OK click on the confirmation
    # dialog (snapshot-bound); there is no typed-phrase step any more.
    if not isinstance(payload, dict) or payload.get("confirm") is not True:
        raise HTTPException(422, "ဖျက်ရန် အတည်ပြုချက် (OK) လိုအပ်သည်။")
    ids = payload.get("job_ids")
    if not isinstance(ids, list) or any(not isinstance(item, str) for item in ids):
        raise HTTPException(422, "ဖျက်ရန် job စာရင်း မမှန်ကန်ပါ။")
    if not _DELETE_ALL_LOCK.acquire(blocking=False):
        raise HTTPException(409, "Job အားလုံးဖျက်ခြင်း လုပ်ဆောင်နေဆဲဖြစ်သည်။ ခဏစောင့်ပါ။")
    try:
        results = [_delete_one_job(job_id) for job_id in ids]
    finally:
        _DELETE_ALL_LOCK.release()
    counts = {name: sum(1 for item in results if item["status"] == name) for name in ("deleted", "pending", "failed")}
    return {"deleted": counts["deleted"], "pending": counts["pending"], "failed": counts["failed"],
            "requested": len(ids), "results": results}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    try:
        state = store.load(job_id)
        state.update(_voice_fields(store.path(job_id)))
        state.update(_flow_fields(store.path(job_id)))
        return state
    except FileNotFoundError as exc: raise HTTPException(404, "Job not found") from exc

@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str) -> dict[str, Any]:
    result = _delete_one_job(job_id)
    if result["status"] == "deleted":
        return {"deleted": True, "pending": False}
    if result["status"] == "pending":
        return {"deleted": False, "pending": True, "message": "ရပ်ပြီး ဖျက်နေသည်…"}
    if "မတွေ့ပါ" in result["message"]:
        raise HTTPException(404, "Job မတွေ့ပါ။")
    raise HTTPException(409, result["message"])

@app.get("/api/jobs/{job_id}/stages/{stage}")
def get_stage(job_id: str, stage: str) -> dict:
    if stage not in STAGES: raise HTTPException(404, "Stage not found")
    try:
        state = store.load(job_id); result = None
        try: result = store.stage_result(job_id, stage)
        except FileNotFoundError: pass
        if stage == "script" and result:
            result = {**result, "data": {**result.get("data", {}), "text": result.get("data", {}).get("narration", "")}}
        return {"status": state["stages"][stage], "result": result}
    except FileNotFoundError as exc: raise HTTPException(404, "Job not found") from exc

@app.get("/api/jobs/{job_id}/ideas")
def get_ideas(job_id: str) -> dict:
    try:
        result = store.stage_result(job_id, "ideas")
    except FileNotFoundError:
        try: store.path(job_id)
        except FileNotFoundError as exc: raise HTTPException(404, "Job not found") from exc
        return {"title": "", "genres": "", "ideas": [], "exists": False}
    data = result.get("data", {}) if isinstance(result, dict) else {}
    ideas = data.get("ideas", []) if isinstance(data, dict) else []
    return {
        "title": data.get("title", "") if isinstance(data, dict) else "",
        "genres": data.get("genres", "") if isinstance(data, dict) else "",
        "ideas": ideas if isinstance(ideas, list) else [],
        "exists": True,
    }

@app.put("/api/jobs/{job_id}/ideas")
def save_ideas(job_id: str, payload: dict[str, Any]) -> dict:
    ideas = payload.get("ideas")
    if not isinstance(ideas, list) or not all(isinstance(idea, str) and idea.strip() for idea in ideas):
        raise HTTPException(422, "Ideas must be a non-empty list of text")
    try:
        state = store.load(job_id)
        try:
            result = store.stage_result(job_id, "ideas")
        except FileNotFoundError:
            result = {"stage": "ideas", "status": "completed", "summary": "", "data": {}}
        data = result.setdefault("data", {})
        data["ideas"] = [idea.strip() for idea in ideas]
        if isinstance(payload.get("title"), str): data["title"] = payload["title"].strip()
        store.save_stage(state, "ideas", result)
        return {"saved": True, **get_ideas(job_id)}
    except FileNotFoundError as exc: raise HTTPException(404, "Job not found") from exc

@app.get("/api/jobs/{job_id}/script")
def get_script(job_id: str) -> dict:
    try:
        folder = store.path(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Job not found") from exc
    candidates = [folder / "script.txt", folder / "engine" / "script.txt"]
    path = next((candidate for candidate in candidates if candidate.is_file()), None)
    if path:
        text = path.read_text(encoding="utf-8")
        return {"text": text, "path": str(path.relative_to(folder)), "exists": True}
    try:
        result = store.stage_result(job_id, "script")
    except FileNotFoundError:
        result = None
    if result is not None:
        data = result.get("data", {})
        if data.get("narration"):
            return {"text": data["narration"], "path": None, "exists": True}
    # Writer-script jobs keep the script in job input, not script.txt,
    # until the first edit. Fall back so reopening a script works.
    try:
        state_input = store.load(job_id).get("input") or {}
    except FileNotFoundError:
        state_input = {}
    text = state_input.get("script") or ""
    return {"text": text, "path": None, "exists": bool(text)}

@app.put("/api/jobs/{job_id}/script")
def save_script(job_id: str, payload: dict[str, Any]) -> dict:
    text = payload.get("text")
    if not isinstance(text, str) or not text.strip(): raise HTTPException(422, "Script text is required")
    try:
        with lock_for(job_id):
            folder = store.path(job_id)
            path = folder / "script.txt"
            edited_text = text.rstrip()
            path.write_text(edited_text + "\n", encoding="utf-8")
            try:
                result = store.stage_result(job_id, "script")
                result["data"]["narration"] = edited_text
                store.save_stage(store.load(job_id), "script", result)
            except FileNotFoundError: pass
            state = store.load(job_id)
            state_input = state.setdefault("input", {})
            if "script_original" not in state_input:
                state_input["script_original"] = state_input.get("script", "")
            state_input["script"] = edited_text
            state_input["script_edited_at"] = now()
            store.save(state)
            stale_chunks = folder / "voice_job" / "chunks.json"
            if stale_chunks.exists():
                stale_chunks.unlink()  # force re-chunk from edited script
        return {"saved": True, "text": edited_text}
    except FileNotFoundError as exc: raise HTTPException(404, "Job not found") from exc

@app.post("/api/jobs/{job_id}/script/restore-original")
def restore_original_script(job_id: str) -> dict:
    try:
        with lock_for(job_id):
            folder = store.path(job_id)
            state = store.load(job_id)
            state_input = state.setdefault("input", {})
            original = state_input.get("script_original") or state_input.get("script", "")
            state_input["script"] = original
            state_input["script_edited_at"] = now()
            store.save(state)
            (folder / "script.txt").write_text(original.rstrip() + "\n", encoding="utf-8")
            stale_chunks = folder / "voice_job" / "chunks.json"
            if stale_chunks.exists():
                stale_chunks.unlink()  # voice must re-chunk from restored original
        return {"saved": True, "text": original}
    except FileNotFoundError as exc: raise HTTPException(404, "Job not found") from exc

@app.get("/api/jobs/{job_id}/scenes")
def get_scenes(job_id: str) -> dict:
    try: return scene_summary(media_root(store.path(job_id)))
    except FileNotFoundError as exc: raise HTTPException(404, "Job not found") from exc

@app.post("/api/jobs/{job_id}/scenes/plan")
def run_scene_plan(job_id: str) -> dict:
    try:
        folder = store.path(job_id); root = media_root(folder)
        script = get_script(job_id)["text"]
        ensure_script(root, script)
        return {"planned": True, **scene_summary(root), "result": plan_scenes(root, settings())}
    except FileNotFoundError as exc: raise HTTPException(404, str(exc)) from exc
    except Exception as exc: raise HTTPException(409, f"Scene planning failed: {type(exc).__name__}: {exc}") from exc

@app.post("/api/jobs/{job_id}/scenes/redo")
def redo_scene_prompts(job_id: str, payload: dict[str, Any]) -> dict:
    try:
        numbers = [int(x) for x in payload.get("beats", [])]
        return redo(media_root(store.path(job_id)), numbers)
    except FileNotFoundError as exc: raise HTTPException(404, str(exc)) from exc

@app.post("/api/jobs/{job_id}/images/import")
def import_job_images(job_id: str, payload: dict[str, Any]) -> dict:
    try: return import_from(media_root(store.path(job_id)), str(payload.get("folder", "")))
    except FileNotFoundError as exc: raise HTTPException(404, str(exc)) from exc
    except Exception as exc: raise HTTPException(409, str(exc)) from exc

@app.post("/api/jobs/{job_id}/overlay/preview")
def preview_job_overlay(job_id: str) -> dict:
    try: return preview(media_root(store.path(job_id)), settings())
    except FileNotFoundError as exc: raise HTTPException(404, str(exc)) from exc

@app.post("/api/jobs/{job_id}/assemble")
def assemble_job(job_id: str) -> dict:
    try:
        result = assemble_video(media_root(store.path(job_id)))
        return result
    except FileNotFoundError as exc: raise HTTPException(404, str(exc)) from exc

@app.get("/api/jobs/{job_id}/flow-prompts.txt")
def download_flow_prompts(job_id: str):
    try:
        folder = _job_folder(job_id)
        view = read_flow_prompts_for_job(folder, config=settings())
        if not view.get("ready"):
            raise HTTPException(404, view.get("error", "Flow prompts are not ready."))
        payload = export_flow_prompts(view).encode("utf-8")
        path = folder / "voice_job" / ".flow-prompts-download.txt"
        path.write_bytes(payload)
        return FileResponse(path, media_type="text/plain; charset=utf-8", filename=f"flow-prompts-{job_id}.txt", content_disposition_type="attachment")
    except FileNotFoundError as exc:
        raise HTTPException(404, "Job not found") from exc

@app.get("/api/jobs/{job_id}/flow-prompts/live-preflight")
def flow_live_preflight(job_id: str) -> dict[str, Any]:
    try:
        folder = _job_folder(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Job မတွေ့ပါ။") from exc
    status = live_flow_status(folder, config=settings())
    snapshot = _live_flow_snapshot(job_id)
    running = bool(snapshot and snapshot.get("running"))
    summary = {key: value for key, value in status.items() if key != "draft"}
    # Visual Bible approval no longer gates anything (Task 005): a missing
    # bible is generated automatically inside the confirmed run.
    return {**summary, "running": running,
            "can_start": bool(status.get("beats_available") and status.get("remaining_batches") and not running)}

@app.put("/api/jobs/{job_id}/flow-style")
def save_flow_style(job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Deprecated compatibility shim: style presets no longer exist.

    Accepts (and ignores) any legacy style selection without writing job
    state or triggering generation, so old clients keep working. The
    409-while-running contract is preserved.
    """
    try:
        _job_folder(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Job မတွေ့ပါ။") from exc
    with _LIVE_FLOW_LOCK:
        live_running = job_id in _LIVE_FLOW_RUNNING
    with _ACTIVE_JOBS_LOCK:
        pipeline_active = job_id in _ACTIVE_JOBS
    if live_running or pipeline_active:
        raise HTTPException(409, "ထုတ်လုပ်နေစဉ်အတွင်း style ပြောင်း၍မရပါ။ ပြီးဆုံးပြီးမှ ပြောင်းပါ။")
    return {"job_id": job_id, "style_id": STYLE_ID, "style_version": STYLE_VERSION,
            "deprecated": True}


def _visual_bible_view(job_id: str, view: dict[str, Any]) -> dict[str, Any]:
    return {"job_id": job_id, "ready": bool(view.get("ready")), "status": view.get("status", "none"),
            "bible": view.get("bible"), "error": view.get("error")}


def _visual_bible_busy(job_id: str) -> bool:
    with _LIVE_FLOW_LOCK:
        live_running = job_id in _LIVE_FLOW_RUNNING
    with _ACTIVE_JOBS_LOCK:
        pipeline_active = job_id in _ACTIVE_JOBS
    return live_running or pipeline_active


@app.get("/api/jobs/{job_id}/visual-bible")
def get_visual_bible(job_id: str) -> dict[str, Any]:
    """Read-only Visual Bible view: never generates, proposes or approves."""
    try:
        folder = _job_folder(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Job မတွေ့ပါ။") from exc
    return _visual_bible_view(job_id, get_visual_bible_for_job(folder))


@app.post("/api/jobs/{job_id}/visual-bible/propose")
def propose_visual_bible(job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Explicit owner action: generate the Visual Bible (H2) once, then stop.

    Existing bibles are returned unchanged unless force=true. A live
    (paid) proposal requires confirm=true. Never approves and never
    generates beat prompts.
    """
    if not isinstance(payload, dict):
        payload = {}
    try:
        folder = _job_folder(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Job မတွေ့ပါ။") from exc
    if _visual_bible_busy(job_id):
        raise HTTPException(409, "ထုတ်လုပ်နေစဉ်အတွင်း Visual Bible ထုတ်၍မရပါ။ ပြီးဆုံးပြီးမှ ပြောင်းပါ။")
    existing = get_visual_bible_for_job(folder)
    if existing.get("ready") and payload.get("force") is not True:
        return _visual_bible_view(job_id, existing)
    config = dict(settings())
    live = not config.get("stub_mode", True)
    if live and payload.get("confirm") is not True:
        raise HTTPException(422, "Gemini သို့ ပို့ရန် အရင်ဆုံးအတည်ပြုချက် လိုအပ်သည်။")
    try:
        adapter = _make_live_adapter(folder, config) if live else None
        build_story_bible_for_job(folder, adapter=adapter, config=config, mode="live" if live else "stub")
    except ValueError as exc:
        raise HTTPException(422, sanitize_error(str(exc))) from exc
    return _visual_bible_view(job_id, get_visual_bible_for_job(folder))


@app.put("/api/jobs/{job_id}/visual-bible")
def save_visual_bible(job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Save owner-edited Visual Bible JSON; resets approval to pending."""
    if not isinstance(payload, dict) or "bible" not in payload:
        raise HTTPException(422, "Visual Bible JSON ကို bible field ဖြင့် ပို့ပါ။")
    try:
        folder = _job_folder(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Job မတွေ့ပါ။") from exc
    if _visual_bible_busy(job_id):
        raise HTTPException(409, "ထုတ်လုပ်နေစဉ်အတွင်း Visual Bible ပြင်၍မရပါ။ ပြီးဆုံးပြီးမှ ပြောင်းပါ။")
    try:
        view = save_visual_bible_for_job(folder, payload.get("bible"))
    except ValueError as exc:
        raise HTTPException(422, sanitize_error(str(exc))) from exc
    return _visual_bible_view(job_id, view)


@app.post("/api/jobs/{job_id}/visual-bible/approve")
def approve_visual_bible(job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Owner approval of the current Visual Bible content (enables H3)."""
    try:
        folder = _job_folder(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Job မတွေ့ပါ။") from exc
    if _visual_bible_busy(job_id):
        raise HTTPException(409, "ထုတ်လုပ်နေစဉ်အတွင်း Visual Bible approve လုပ်မရပါ။ ပြီးဆုံးပြီးမှ ပြောင်းပါ။")
    try:
        view = approve_visual_bible_for_job(folder)
    except ValueError as exc:
        raise HTTPException(422, sanitize_error(str(exc))) from exc
    return _visual_bible_view(job_id, view)


@app.post("/api/jobs/{job_id}/flow-prompts/generate-live", status_code=202)
def start_flow_live(job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict) or payload.get("confirm") is not True:
        raise HTTPException(422, "Gemini သို့ ပို့ရန် အရင်ဆုံးအတည်ပြုချက် လိုအပ်သည်။")
    try:
        folder = _job_folder(job_id)
        store.load(job_id)  # existence check; legacy flow_style is ignored
    except FileNotFoundError as exc:
        raise HTTPException(404, "Job မတွေ့ပါ။") from exc
    # No Visual Bible approval gate (Task 005): if the job has no bible yet
    # it is generated automatically as part of this same confirmed run;
    # an existing bible is reused as-is, approved or not.
    # Locked storybook style: no selection is required or accepted. Any
    # legacy style_id in the payload (or a saved flow_style on old jobs)
    # is ignored, never a 422.
    with _LIVE_FLOW_LOCK:
        if job_id in _LIVE_FLOW_RUNNING:
            raise HTTPException(409, "ဒီ job အတွက် Gemini prompt ထုတ်လုပ်နေပြီးဖြစ်သည်။")
        with _ACTIVE_JOBS_LOCK:
            pipeline_active = job_id in _ACTIVE_JOBS
        if pipeline_active:
            raise HTTPException(409, "ဒီ job ကို pipeline က လုပ်ဆောင်နေဆဲဖြစ်သည်။ ပြီးမှ ထပ်ကြိုးစားပါ။")
        _LIVE_FLOW_RUNNING.add(job_id)
    _set_live_flow_status(job_id, running=True, state="running", message_my="Gemini နဲ့ prompt ထုတ်လုပ်နေသည်…")
    try:
        WORKERS.submit(_run_live_flow, job_id)
    except Exception:
        with _LIVE_FLOW_LOCK:
            _LIVE_FLOW_RUNNING.discard(job_id)
        raise HTTPException(409, "background worker မစတင်နိုင်ပါ။ ထပ်ကြိုးစားပါ။")
    return {"started": True, "job_id": job_id, "style_id": STYLE_ID, "style_version": STYLE_VERSION, "status": _live_flow_snapshot(job_id)}

@app.get("/api/jobs/{job_id}/flow-prompts-review-draft.txt")
def download_flow_review_draft(job_id: str):
    try:
        folder = _job_folder(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Job not found") from exc
    view = read_review_draft_for_job(folder, config=settings())
    if not view.get("draft_ready") or not view.get("entries"):
        raise HTTPException(404, "Live review draft မရှိသေးပါ။")
    lines = ["LIVE REVIEW DRAFT — NOT OFFICIAL VALIDATED OUTPUT", f"Model: {view.get('model')}", f"Entries: {len(view['entries'])} / {view.get('total_beats')}", ""]
    for index, entry in enumerate(view["entries"], 1):
        label = "READY TO COPY" if entry.get("status") == "composed" else "NEEDS REVIEW"
        lines.extend([f"{index}. Beat {entry['beat']} — {label}", entry.get("prompt", "")])
        if entry.get("reason"):
            lines.append(f"Needs review: {entry['reason']}")
        lines.append("")
    path = folder / "voice_job" / ".flow-prompts-review-download.txt"
    _atomic_write_bytes(path, "\n".join(lines).encode("utf-8"))
    return FileResponse(path, media_type="text/plain; charset=utf-8", filename=f"flow-prompts-review-draft-{job_id}.txt", content_disposition_type="attachment")

@app.get("/api/jobs/{job_id}/voice/chunks/download")
def download_voice_chunks(job_id: str):
    try:
        folder = store.path(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Job not found") from exc
    path = (folder / "voice_job" / "chunks.json").resolve()
    if path.parent != (folder / "voice_job").resolve() or not path.is_file():
        raise HTTPException(404, "chunks.json not found")
    return FileResponse(
        path,
        media_type="application/json",
        filename=f"chunks-{job_id}.json",
        content_disposition_type="attachment",
    )


@app.post("/api/jobs/{job_id}/voice/upload")
async def upload_voice_result(job_id: str, request: Request) -> dict:
    try:
        folder = _job_folder(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Job မတွေ့ပါ။") from exc
    body_limit = MAX_NARRATION_BYTES + MAX_STATUS_BYTES + 1024 * 1024
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            declared_size = int(declared)
        except ValueError as exc:
            raise HTTPException(422, "ဖိုင်တင်ပုံစံ မမှန်ပါ။") from exc
        if declared_size > body_limit:
            raise HTTPException(422, "တင်သော ဖိုင်အရွယ်အစား ကြီးလွန်းနေပါသည်။")
    body = await request.body()
    if len(body) > body_limit:
        raise HTTPException(422, "တင်သော ဖိုင်အရွယ်အစား ကြီးလွန်းနေပါသည်။")
    parts = _parse_multipart(body, request.headers.get("content-type", ""))
    if "narration" not in parts:
        raise HTTPException(422, "narration.mp3 ဖိုင် မပါပါ။")
    if "status" not in parts:
        raise HTTPException(422, "status.json ဖိုင် မပါပါ။")
    narration_name, narration_bytes = parts["narration"]
    if Path(narration_name).suffix.lower() != ".mp3":
        raise HTTPException(422, "narration.mp3 ဖိုင်သည် .mp3 extension ဖြစ်ရပါမည်။")
    if not narration_bytes:
        raise HTTPException(422, "narration.mp3 ဖိုင် ဗလာဖြစ်နေပါသည်။")
    if len(narration_bytes) > MAX_NARRATION_BYTES:
        raise HTTPException(422, "narration.mp3 ဖိုင် 200 MB ထက် ကြီးနေပါသည်။")
    _, status_bytes = parts["status"]
    if not status_bytes:
        raise HTTPException(422, "status.json ဖိုင် ဗလာဖြစ်နေပါသည်။")
    if len(status_bytes) > MAX_STATUS_BYTES:
        raise HTTPException(422, "status.json ဖိုင် ကြီးလွန်းနေပါသည်။")
    _validate_voice_status(status_bytes)
    voice_dir = folder / "voice_job"
    with lock_for(job_id):
        _atomic_write_bytes(voice_dir / "narration.mp3", narration_bytes)
        _atomic_write_bytes(voice_dir / "status.json", status_bytes)
    return {"saved": True, "files": ["voice_job/narration.mp3", "voice_job/status.json"], **_voice_fields(folder)}

@app.get("/api/jobs/{job_id}/voice/narration")
def get_voice_narration(job_id: str):
    try:
        folder = _job_folder(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Job မတွေ့ပါ။") from exc
    path = (folder / "voice_job" / "narration.mp3").resolve()
    if path.parent != (folder / "voice_job").resolve() or not path.is_file():
        raise HTTPException(404, "narration.mp3 မတွေ့ပါ။")
    return FileResponse(path, media_type="audio/mpeg", filename="narration.mp3", content_disposition_type="inline")

@app.get("/api/jobs/{job_id}/artifact/{artifact:path}")
def get_artifact(job_id: str, artifact: str):
    try:
        folder = store.path(job_id); root = media_root(folder); path = (root / artifact).resolve()
        if root.resolve() not in path.parents or not path.is_file(): raise HTTPException(404, "Artifact not found")
        return FileResponse(path)
    except FileNotFoundError as exc: raise HTTPException(404, "Job not found") from exc

@app.post("/api/jobs/{job_id}/cancel")
def cancel(job_id: str) -> dict:
    try: return store.request_cancel(job_id)
    except FileNotFoundError as exc: raise HTTPException(404, "Job not found") from exc

@app.post("/api/jobs/{job_id}/stages/{stage}/approve")
def approve(job_id: str, stage: str) -> dict:
    try: return pipeline.approve(job_id, stage)
    except FileNotFoundError as exc: raise HTTPException(404, "Job not found") from exc
    except PipelineError as exc: raise HTTPException(409, str(exc)) from exc

@app.post("/api/jobs/{job_id}/stages/{stage}/resume")
def resume(job_id: str, stage: str) -> dict:
    try: return pipeline.resume(job_id, stage)
    except FileNotFoundError as exc: raise HTTPException(404, "Job not found") from exc
    except PipelineError as exc: raise HTTPException(409, str(exc)) from exc
    except Exception: return store.load(job_id)
