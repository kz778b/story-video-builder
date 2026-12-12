from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import math
import os
import re
import tempfile
from threading import Lock
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .jobs import JobStore, lock_for, now
from .llm import sanitize_error
from .media import import_from, media_root, plan_scenes, preview, read_artifact, redo, scene_summary, ensure_script
from .flow_prompts import export_flow_prompts, read_flow_prompts_for_job
from .stages.assemble import assemble_video
from .models import CreateJobRequest, STAGES
from .pipeline import Pipeline, PipelineError
from .settings import settings

ROOT = Path(__file__).resolve().parent
app = FastAPI(title="Story Video Builder")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
store = JobStore()
pipeline = Pipeline(store)
WORKERS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="story-job")
_ACTIVE_JOBS: set[str] = set()
_ACTIVE_JOBS_LOCK = Lock()

JOB_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_NARRATION_BYTES = 200 * 1024 * 1024
MAX_STATUS_BYTES = 50 * 1024 * 1024


def _job_folder(job_id: str) -> Path:
    """Resolve a job folder while blocking path traversal and missing jobs."""
    if not JOB_ID_PATTERN.fullmatch(job_id):
        raise FileNotFoundError(job_id)
    return store.path(job_id)


def _voice_fields(folder: Path) -> dict[str, bool]:
    voice_dir = folder / "voice_job"
    narration_exists = (voice_dir / "narration.mp3").is_file()
    voice_status_exists = (voice_dir / "status.json").is_file()
    return {
        "narration_exists": narration_exists,
        "voice_status_exists": voice_status_exists,
        "voice_result_ready": narration_exists and voice_status_exists,
    }


def _flow_fields(folder: Path) -> dict[str, Any]:
    try:
        view = read_flow_prompts_for_job(folder, config=settings())
    except (FileNotFoundError, ValueError, OSError):
        return {"flow_prompts_ready": False, "flow_prompts": None}
    return {"flow_prompts_ready": bool(view.get("ready")), "flow_prompts": view if view.get("ready") else {"error": view.get("error", "Flow prompts are not ready.")}}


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
        store.finish_deletion(job_id)
    except FileNotFoundError:
        pass


def run_job(job_id: str) -> None:
    with _ACTIVE_JOBS_LOCK:
        if not store.exists(job_id):
            return
        if store.deletion_requested(job_id):
            try:
                store.finish_deletion(job_id)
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

@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(ROOT / "static" / "index.html")

@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "mode": "local"}

@app.post("/api/jobs", status_code=202)
def create_job(request: CreateJobRequest) -> dict:
    state = store.create(request.model_dump())
    WORKERS.submit(run_job, state["id"])
    return store.load(state["id"])

@app.get("/api/jobs")
def list_jobs() -> list[dict]:
    jobs = store.list()
    for job in jobs:
        job["voice_chunks_exists"] = (store.path(job["id"]) / "voice_job" / "chunks.json").is_file()
        job.update(_voice_fields(store.path(job["id"])))
        job.update(_flow_fields(store.path(job["id"])))
        job["deletion_requested"] = (store.path(job["id"]) / ".delete_requested").is_file()
    return jobs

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
    try:
        state = store.load(job_id)
        status = state.get("status")
        if status in {"queued", "running"}:
            with _ACTIVE_JOBS_LOCK:
                active = job_id in _ACTIVE_JOBS
            if not active:
                store.delete(job_id)
                return {"deleted": True, "pending": False}
            store.request_deletion(job_id)
            return {"deleted": False, "pending": True, "message": "ရပ်ပြီး ဖျက်နေသည်…"}
        store.delete(job_id)
        return {"deleted": True, "pending": False}
    except FileNotFoundError as exc:
        raise HTTPException(404, "Job မတွေ့ပါ။") from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc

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
        return {"text": "", "path": None, "exists": False}
    data = result.get("data", {})
    return {"text": data.get("narration", ""), "path": None, "exists": "narration" in data}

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
        return {"saved": True, "text": edited_text}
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
