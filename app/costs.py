from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any


class CostLedger:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = Lock()

    def append(self, record: dict[str, Any]) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def records(self) -> list[dict[str, Any]]:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            return []
        result = []
        for line in lines:
            try:
                value = json.loads(line)
                if isinstance(value, dict):
                    result.append(value)
            except (ValueError, json.JSONDecodeError):
                continue
        return result

    def summary(self, now: datetime | None = None) -> dict[str, Any]:
        current = now or datetime.now(timezone.utc)
        day = current.date().isoformat()
        month = current.strftime("%Y-%m")
        today = 0.0
        this_month = 0.0
        roles: dict[str, float] = {}
        for item in self.records():
            amount = item.get("cost_usd")
            try:
                amount = float(amount)
            except (TypeError, ValueError):
                continue
            stamp = str(item.get("timestamp", ""))
            role = str(item.get("role") or item.get("stage") or "unknown")
            if stamp[:10] == day:
                today += amount
            if stamp[:7] == month:
                this_month += amount
                roles[role] = roles.get(role, 0.0) + amount
        return {"today_usd": round(today, 8), "month_usd": round(this_month, 8),
                "by_role_usd": {key: round(value, 8) for key, value in sorted(roles.items())}}


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def calculate_cost(input_tokens: int, output_tokens: int, pricing: dict[str, Any]) -> float:
    return (input_tokens * float(pricing.get("prompt", 0))
            + output_tokens * float(pricing.get("completion", 0)))
