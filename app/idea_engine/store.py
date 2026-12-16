import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..jobs import atomic_write


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class IdeaStore:
    """UTF-8 persistence for idea batches, separate from the job store."""

    def __init__(self, base: Path):
        self.base = Path(base)
        self.base.mkdir(parents=True, exist_ok=True)

    def _path(self, batch_id: str) -> Path:
        if not isinstance(batch_id, str) or not batch_id or Path(batch_id).name != batch_id:
            raise FileNotFoundError(batch_id)
        path = self.base / f"{batch_id}.json"
        if not path.is_file():
            raise FileNotFoundError(batch_id)
        return path

    def save_batch(self, batch: dict[str, Any]) -> dict[str, Any]:
        batch_id = str(batch["id"])
        atomic_write(self.base / f"{batch_id}.json", json.dumps(batch, ensure_ascii=False, indent=2) + "\n")
        return batch

    def get_batch(self, batch_id: str) -> dict[str, Any]:
        with self._path(batch_id).open("r", encoding="utf-8") as handle:
            return json.load(handle)

    def list_batches(self) -> list[dict[str, Any]]:
        batches: list[dict[str, Any]] = []
        for path in self.base.glob("*.json"):
            if path.name == "usage.jsonl":
                continue
            try:
                with path.open("r", encoding="utf-8") as handle:
                    value = json.load(handle)
                if isinstance(value, dict) and isinstance(value.get("ideas"), list):
                    batches.append(value)
            except (OSError, ValueError, UnicodeDecodeError):
                continue
        return sorted(batches, key=lambda item: str(item.get("created_at", "")), reverse=True)

    def find_idea(self, idea_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        for batch in self.list_batches():
            for idea in batch.get("ideas", []):
                if isinstance(idea, dict) and idea.get("id") == idea_id:
                    return batch, idea
        raise FileNotFoundError(idea_id)

    def choose(self, idea_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        batch, chosen = self.find_idea(idea_id)
        for idea in batch["ideas"]:
            idea["chosen"] = idea is chosen
        batch["chosen_idea_id"] = idea_id
        batch["updated_at"] = _now()
        self.save_batch(batch)
        return batch, chosen

    def log_usage(self, job_id: str, record: dict[str, Any]) -> None:
        # LLM's shared accounting interface; ideas have no job folder.
        path = self.base / "usage.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({**record, "idea_batch_id": job_id}, ensure_ascii=False) + "\n")


def stable_idea_id(batch_id: str, index: int, idea: dict[str, Any]) -> str:
    digest = hashlib.sha256(json.dumps(idea, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    return f"idea-{batch_id}-{index + 1:02d}-{digest}"


def new_batch_id(created_at: str, hint: str, ideas: list[dict[str, Any]]) -> str:
    raw = json.dumps({"created_at": created_at, "hint": hint, "ideas": ideas}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
