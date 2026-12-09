from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .jobs import JobStore, lock_for, now
from .llm import sanitize_error
from .media import import_from, media_root, plan_scenes, preview, read_artifact, redo, scene_summary, ensure_script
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

def run_job(job_id: str) -> None:
    try:
        timeout = float(__import__("app.settings", fromlist=["settings"]).settings().get("stage_timeout_seconds", 600))
        stage_worker = ThreadPoolExecutor(max_workers=1)
        future = stage_worker.submit(pipeline.run_until_gate, job_id)
        try:
            future.result(timeout=timeout)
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
    return jobs

@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    try: return store.load(job_id)
    except FileNotFoundError as exc: raise HTTPException(404, "Job not found") from exc

@app.delete("/api/jobs/{job_id}", status_code=204)
def delete_job(job_id: str) -> None:
    try:
        state = store.load(job_id)
        if state["status"] in {"queued", "running"}:
            raise HTTPException(409, "Cannot delete a queued or running job")
        store.delete(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Job not found") from exc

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
