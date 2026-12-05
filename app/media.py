"""Browser-facing media operations built on the existing offline utilities."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from scene_planner import import_images, plan, redo_beats
from overlay import preview_overlay


def media_root(job_path: Path) -> Path:
    engine = job_path / "engine"
    return engine if engine.exists() else job_path


def ensure_script(root: Path, narration: str = "") -> Path:
    path = root / "script.txt"
    if not path.exists() and narration:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(narration.strip() + "\n", encoding="utf-8")
    return path


def read_artifact(root: Path, name: str) -> str:
    path = root / name
    if not path.is_file():
        raise FileNotFoundError(name)
    return path.read_text(encoding="utf-8")


def plan_scenes(root: Path, config: dict[str, Any]) -> dict[str, Any]:
    return plan(root, {**config, "root": config.get("root", root.parent.parent)})


def scene_summary(root: Path) -> dict[str, Any]:
    path = root / "scenes" / "scenes.json"
    if not path.exists():
        return {"exists": False, "beats": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {"exists": True, "beats": data.get("beats", []), "validation": data.get("validation", {}),
            "character_sheet": data.get("character_sheet", ""), "style_bible": data.get("style_bible", "")}


def preview(root: Path, config: dict[str, Any]) -> dict[str, Any]:
    return preview_overlay(root / "scenes", config.get("overlay", {}))


def import_from(root: Path, folder: str) -> dict[str, Any]:
    source = Path(folder).expanduser().resolve()
    if not source.is_dir():
        raise FileNotFoundError(f"Image folder not found: {folder}")
    return import_images(root, source)


def redo(root: Path, numbers: list[int]) -> dict[str, Any]:
    path = redo_beats(root, numbers)
    return {"file": path.name, "count": len(numbers)}
