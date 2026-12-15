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


# --- MP3 duration measurement (stdlib only, no audio mutation) -------------
_MP3_BITRATES_MPEG1_L3 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
_MP3_BITRATES_MPEG2_L3 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0)
_MP3_SAMPLE_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def mp3_duration_seconds(path: Path) -> float | None:
    """Measure an MP3's duration by walking its MPEG Layer III frames.

    Returns None when the file has no walkable frames (truncated, free-format,
    or not really MP3) so callers can fall back to the timing timeline instead
    of claiming a measurement. Frame walking handles CBR and VBR alike.
    """
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    if len(data) < 4:
        return None
    pos = 0
    if data[:3] == b"ID3" and len(data) >= 10:
        size = (data[6] << 21) | (data[7] << 14) | (data[8] << 7) | data[9]
        pos = 10 + size + (10 if data[5] & 0x10 else 0)
    total = 0.0
    frames = 0
    while pos + 4 <= len(data):
        if data[pos] != 0xFF or (data[pos + 1] & 0xE0) != 0xE0:
            pos += 1
            continue
        header_b1, header_b2 = data[pos + 1], data[pos + 2]
        version_bits = (header_b1 >> 3) & 0x03
        layer_bits = (header_b1 >> 1) & 0x03
        if version_bits == 0x01 or layer_bits != 0x01:  # reserved version / not Layer III
            pos += 1
            continue
        bitrate_index = (header_b2 >> 4) & 0x0F
        sample_index = (header_b2 >> 2) & 0x03
        if bitrate_index in (0, 15) or sample_index == 3:
            pos += 1
            continue
        mpeg1 = version_bits == 0x03
        bitrate = (_MP3_BITRATES_MPEG1_L3 if mpeg1 else _MP3_BITRATES_MPEG2_L3)[bitrate_index] * 1000
        sample_rate = _MP3_SAMPLE_RATES[version_bits][sample_index]
        padding = (header_b2 >> 1) & 0x01
        frame_len = ((144 if mpeg1 else 72) * bitrate) // sample_rate + padding
        if frame_len < 4:
            pos += 1
            continue
        if pos + frame_len > len(data):
            break
        total += (1152 if mpeg1 else 576) / sample_rate
        frames += 1
        pos += frame_len
    return round(total, 3) if frames else None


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
