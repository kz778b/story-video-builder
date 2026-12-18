import json
from datetime import date
from pathlib import Path
from threading import Lock
from typing import Callable


class DailyModelCounter:
    """Small local estimate of model calls, grouped by UTC calendar date."""

    _locks_guard = Lock()
    _locks: dict[str, Lock] = {}

    @classmethod
    def _lock_for(cls, path: Path) -> Lock:
        key = str(path.resolve())
        with cls._locks_guard:
            return cls._locks.setdefault(key, Lock())
    def __init__(self, path: Path, today: Callable[[], str] | None = None):
        self.path = Path(path)
        self.today = today or (lambda: date.today().isoformat())
        self._lock = self._lock_for(self.path)

    def _read(self) -> dict:
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                value = json.load(handle)
            if isinstance(value, dict):
                return value
        except (OSError, ValueError, UnicodeDecodeError):
            pass
        return {}

    def _current(self) -> dict:
        today = self.today()
        data = self._read()
        if data.get("date") != today or not isinstance(data.get("models"), dict):
            return {"date": today, "models": {}}
        return {"date": today, "models": {str(key): int(value) for key, value in data["models"].items() if isinstance(value, int) and value >= 0}}

    def increment(self, model: str) -> dict[str, int]:
        with self._lock:
            data = self._current()
            models = data["models"]
            models[model] = models.get(model, 0) + 1
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_name(f".{self.path.name}.tmp")
            temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temp.replace(self.path)
            return dict(models)

    def snapshot(self) -> dict:
        with self._lock:
            data = self._current()
            return {"date": data["date"], "models": dict(data["models"]), "estimate": True}
