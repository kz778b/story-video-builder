from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .jobs import JobStore
from .models import CreateJobRequest, STAGES
from .pipeline import Pipeline, PipelineError

ROOT = Path(__file__).resolve().parent
app = FastAPI(title="Story Video Builder")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
store = JobStore()
pipeline = Pipeline(store)

@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(ROOT / "static" / "index.html")

@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "mode": "local"}

@app.post("/api/jobs", status_code=201)
def create_job(request: CreateJobRequest) -> dict:
    state = store.create(request.model_dump())
    try:
        return pipeline.run_until_gate(state["id"])
    except Exception:
        return store.load(state["id"])

@app.get("/api/jobs")
def list_jobs() -> list[dict]:
    jobs = store.list()
    for job in jobs:
        try:
            research = store.stage_result(job["id"], "research")
            job["research_summary"] = research.get("summary", "")
            job["research_scouts"] = [
                {"title": scout.get("title", ""), "label": scout.get("label", "uncertain")}
                for scout in research.get("data", {}).get("scouts", [])
            ]
        except FileNotFoundError:
            job["research_summary"] = None
            job["research_scouts"] = []
    return jobs

@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    try:
        return store.load(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Job not found") from exc

@app.get("/api/jobs/{job_id}/stages/{stage}")
def get_stage(job_id: str, stage: str) -> dict:
    if stage not in STAGES:
        raise HTTPException(404, "Stage not found")
    try:
        state = store.load(job_id)
        result = None
        try:
            result = store.stage_result(job_id, stage)
        except FileNotFoundError:
            pass
        return {"status": state["stages"][stage], "result": result}
    except FileNotFoundError as exc:
        raise HTTPException(404, "Job not found") from exc

@app.post("/api/jobs/{job_id}/stages/{stage}/approve")
def approve(job_id: str, stage: str) -> dict:
    try:
        return pipeline.approve(job_id, stage)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Job not found") from exc
    except PipelineError as exc:
        raise HTTPException(409, str(exc)) from exc

@app.post("/api/jobs/{job_id}/stages/{stage}/resume")
def resume(job_id: str, stage: str) -> dict:
    try:
        return pipeline.resume(job_id, stage)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Job not found") from exc
    except PipelineError as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception:
        return store.load(job_id)
