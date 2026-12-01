import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any

from .models import STAGES, GATES, JobStatus, StageStatus
from .settings import jobs_path

_LOCKS: dict[str, Lock] = {}
_LOCKS_GUARD = Lock()

def now() -> str:
    return datetime.now(timezone.utc).isoformat()

def lock_for(job_id: str) -> Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(job_id, Lock())

def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)

def write_json(path: Path, value: Any) -> None:
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")

def read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)

class JobStore:
    def __init__(self, base: Path | None = None):
        self.base = base or jobs_path()
        self.base.mkdir(parents=True, exist_ok=True)

    def create(self, inputs: dict[str, Any]) -> dict[str, Any]:
        import uuid
        job_id = uuid.uuid4().hex[:12]
        timestamp = now()
        state = {
            "id": job_id, "created_at": timestamp, "updated_at": timestamp,
            "input": inputs, "status": JobStatus.QUEUED.value, "current_stage": None,
            "approval": None, "error": None,
            "stages": {stage: {"status": StageStatus.PENDING.value, "error": None} for stage in STAGES},
        }
        path = self.base / job_id
        path.mkdir()
        write_json(path / "job.json", state)
        return state

    def path(self, job_id: str) -> Path:
        path = self.base / job_id
        if not (path / "job.json").exists():
            raise FileNotFoundError(job_id)
        return path

    def load(self, job_id: str) -> dict[str, Any]:
        return read_json(self.path(job_id) / "job.json")

    def save(self, state: dict[str, Any]) -> None:
        state["updated_at"] = now()
        write_json(self.path(state["id"]) / "job.json", state)

    def list(self) -> list[dict[str, Any]]:
        items = []
        for path in sorted(self.base.iterdir(), reverse=True):
            if path.is_dir() and (path / "job.json").exists():
                items.append(read_json(path / "job.json"))
        return items

    def stage_result(self, job_id: str, stage: str) -> dict[str, Any]:
        return read_json(self.path(job_id) / f"{stage}.json")

    def save_stage(self, state: dict[str, Any], stage: str, result: dict[str, Any]) -> None:
        folder = self.path(state["id"])
        write_json(folder / f"{stage}.json", result)
        markdown = f"# {stage.replace('_', ' ').title()}\n\n{result.get('summary', '')}\n\n"
        for key, value in result.get("data", {}).items():
            markdown += f"## {key.replace('_', ' ').title()}\n\n{value}\n\n"
        atomic_write(folder / f"{stage}.md", markdown)

    def log_usage(self, job_id: str, record: dict[str, Any]) -> None:
        folder = self.path(job_id)
        with (folder / "llm_usage.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
