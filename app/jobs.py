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
_SAVE_GUARD = Lock()

def now() -> str:
    return datetime.now(timezone.utc).isoformat()

def lock_for(job_id: str) -> Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(job_id, Lock())

def atomic_write(path: Path, content: str) -> None:
    with _SAVE_GUARD:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            for attempt in range(5):
                try:
                    os.replace(temp_name, path)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    import time
                    time.sleep(0.05 * (attempt + 1))
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)

def write_json(path: Path, value: Any) -> None:
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")

def read_json(path: Path) -> Any:
    import time
    for attempt in range(5):
        try:
            with path.open("r", encoding="utf-8") as handle:
                return json.load(handle)
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.02 * (attempt + 1))

class JobStore:
    def __init__(self, base: Path | None = None):
        self.base = base or jobs_path()
        self.base.mkdir(parents=True, exist_ok=True)

    def create(self, inputs: dict[str, Any], origin: str | None = None) -> dict[str, Any]:
        import uuid
        job_id = uuid.uuid4().hex[:12]
        timestamp = now()
        state = {
            "id": job_id, "created_at": timestamp, "updated_at": timestamp,
            "input": inputs, "status": JobStatus.QUEUED.value, "current_stage": None,
            "approval": None, "error": None,
            "progress": {"current": 0, "total": len(STAGES), "message": "Queued"},
            "cancel_requested": False,
            # Backwards-compatible marker: "live" owner jobs / "stub" test
            # jobs created via the API; absent on legacy jobs (shown).
            **({"origin": origin} if origin else {}),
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

    def update_progress(self, state: dict[str, Any], current: int, message: str, total: int | None = None) -> None:
        progress = state.get("progress", {})
        state["progress"] = {
            "current": current,
            "total": total if total is not None else progress.get("total", len(STAGES)),
            "message": message,
        }
        self.save(state)

    def list(self) -> list[dict[str, Any]]:
        items = []
        for path in sorted(self.base.iterdir(), reverse=True):
            if path.is_dir() and (path / "job.json").exists():
                items.append(read_json(path / "job.json"))
        return items

    def stage_result(self, job_id: str, stage: str) -> dict[str, Any]:
        return read_json(self.path(job_id) / f"{stage}.json")

    def request_cancel(self, job_id: str) -> dict[str, Any]:
        with lock_for(job_id):
            state = self.load(job_id)
            state["cancel_requested"] = True
            progress = state.get("progress", {})
            state["progress"] = {**progress, "message": "Cancellation requested"}
            if state.get("status") == "waiting_for_approval":
                state["status"] = "failed"
                state["error"] = "cancelled by user"
                state["progress"] = {**state["progress"], "message": "Cancelled by user"}
            self.save(state)
            return state

    def exists(self, job_id: str) -> bool:
        try:
            self.path(job_id)
            return True
        except FileNotFoundError:
            return False

    def deletion_requested(self, job_id: str) -> bool:
        try:
            return (self.path(job_id) / ".delete_requested").is_file()
        except FileNotFoundError:
            return False

    def request_deletion(self, job_id: str) -> None:
        folder = self.path(job_id)
        atomic_write(folder / ".delete_requested", "delete\n")
        atomic_write(folder / ".cancel_requested", "cancel\n")

    def finish_deletion(self, job_id: str) -> bool:
        with lock_for(job_id):
            if not self.deletion_requested(job_id):
                return False
            self._delete_locked(job_id, force=True)
            return True


    def delete(self, job_id: str) -> None:
        """Delete one inactive job directory while holding its job lock."""
        with lock_for(job_id):
            self._delete_locked(job_id)

    def _delete_locked(self, job_id: str, force: bool = False) -> None:
        import shutil
        if not isinstance(job_id, str) or not job_id or Path(job_id).name != job_id or job_id in {".", ".."}:
            raise FileNotFoundError(job_id)
        base = self.base.resolve()
        folder = self.base / job_id
        if folder.parent.resolve() != base or folder.resolve() == base:
            raise FileNotFoundError(job_id)
        if folder.is_symlink() or getattr(folder, "is_junction", lambda: False)() or not folder.is_dir() or not (folder / "job.json").is_file():
            raise FileNotFoundError(job_id)
        state = read_json(folder / "job.json")
        if not force and state.get("status") in {JobStatus.QUEUED.value, JobStatus.RUNNING.value}:
            raise RuntimeError("ဤ job သည် လက်ရှိလုပ်ဆောင်နေသေးသောကြောင့် ဖျက်၍မရပါ။")
        trash = self.base.parent / "trash"
        trash.mkdir(parents=True, exist_ok=True)
        dest = trash / job_id
        if dest.exists():
            shutil.rmtree(dest)
        shutil.move(str(folder), str(dest))

    def save_stage(self, state: dict[str, Any], stage: str, result: dict[str, Any]) -> None:
        folder = self.path(state["id"])
        write_json(folder / f"{stage}.json", result)
        markdown = f"# {stage.replace('_', ' ').title()}\n\n{result.get('summary', '')}\n\n"
        if stage == "research":
            data = result.get("data", {})
            markdown += f"**Grounding used:** {data.get('grounding_used', False)}  \n"
            markdown += f"**Source count:** {data.get('source_count', 0)}  \n\n"
            for key, value in data.items():
                if key not in {"scouts", "grounding_used", "source_count"}:
                    markdown += f"## {key.replace('_', ' ').title()}\n\n{value}\n\n"
            for index, scout in enumerate(data.get("scouts", []), 1):
                markdown += f"## Scout {index}: {scout.get('angle', '')}\n\n"
                markdown += f"- Grounding used: `{scout.get('grounding_used', False)}`\n"
                markdown += f"- Source count: `{scout.get('source_count', 0)}`\n"
                markdown += f"- Unverified: `{scout.get('unverified', False)}`\n\n"
                for source in scout.get("source_details", []):
                    flags = f"; flags: {', '.join(source.get('flags', []))}" if source.get("flags") else ""
                    markdown += f"- Source: [{source.get('title', source.get('domain', 'source'))}]({source.get('url', '')}) — `{source.get('domain', '')}` ({source.get('quality', 'standard')}{flags})\n"
                markdown += "\n"
                for candidate in scout.get("candidates", []):
                    markdown += f"### {candidate.get('title', '')}\n\n"
                    markdown += f"{candidate.get('burmese_summary', '')}\n\n"
                    markdown += f"- Label: `{candidate.get('label', 'uncertain')}`\n"
                    markdown += f"- Unexplained or contradictory: {candidate.get('unexplained_or_contradictory', '')}\n"
                    markdown += f"- Documented vs legend: {candidate.get('documented_vs_legend', '')}\n"
                    markdown += f"- Narrative hook: {candidate.get('narrative_hook', '')}\n"
                    for fact in candidate.get('key_facts', []):
                        markdown += f"- Claim ({fact.get('evidence_status', 'memory_only')}): {fact.get('claim', '')}"
                        if fact.get('verification_note'):
                            markdown += f" — **{fact['verification_note']}**"
                        markdown += "\n"
                    markdown += "\n"
        else:
            data = result.get("data", {})
            if stage == "script":
                markdown += f"## Narration\n\n{data.get('narration', '')}\n\n"
                direction = data.get("voice_direction", {})
                pacing = direction.get("pacing", {}) if isinstance(direction, dict) else {}
                markdown += "## Voice direction\n\n"
                markdown += f"- Mood: {direction.get('overall_mood', '')}\n"
                markdown += f"- Tone: {direction.get('voice_tone', '')}\n"
                markdown += f"- Pacing: {pacing.get('overall', '')} ({pacing.get('words_per_minute', '')} words per minute)\n"
                markdown += f"- Pause notes: {pacing.get('pause_notes', '')}\n"
                markdown += "- Emphasis: " + "; ".join(str(item) for item in direction.get("emphasis", [])) + "\n\n"
                for key, value in data.items():
                    if key not in {"narration", "voice_direction"}:
                        markdown += f"## {key.replace('_', ' ').title()}\n\n{value}\n\n"
            else:
                for key, value in data.items():
                    markdown += f"## {key.replace('_', ' ').title()}\n\n{value}\n\n"
        atomic_write(folder / f"{stage}.md", markdown)

    def save_partial_research(self, job_id: str, index: int, result: dict[str, Any]) -> None:
        folder = self.path(job_id)
        write_json(folder / f"research_scout_{index + 1}.json", result)

    def log_usage(self, job_id: str, record: dict[str, Any]) -> None:
        folder = self.path(job_id)
        with (folder / "llm_usage.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
