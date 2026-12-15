"""Video assembly using imported beat images, voice timing, and Burmese overlays."""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any


def _load(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def _durations(root: Path, beats: list[dict[str, Any]]) -> list[float]:
    status = _load(root / "voice" / "status.json", None) or _load(root / "voice_job" / "status.json", None)
    chunks = status.get("chunks", []) if isinstance(status, dict) else []
    by_sentence = {str(c.get("sentence_id", c.get("id", ""))): float(c.get("duration_seconds", 0)) for c in chunks}
    result = []
    for beat in beats:
        duration = sum(by_sentence.get(str(s), 0) for s in beat.get("sentence_ids", []))
        result.append(max(0.1, duration or float(beat.get("estimated_seconds", 4))))
    return result


def assemble_video(root: Path) -> dict[str, Any]:
    """Assemble imported images into a video; return a useful offline status."""
    scene = root / "scenes"
    data = _load(scene / "scenes.json", {})
    beats = data.get("beats", []) if isinstance(data, dict) else []
    image_dir = root / "images"
    images = [next(iter(image_dir.glob(f"{int(b['beat']):03d}.*")), None) for b in beats]
    images = [p for p in images if p and p.exists()]
    if not beats or not images:
        return {"video_file": None, "status": "no imported beat images", "assembled": False}
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return {"video_file": None, "status": "ffmpeg is not installed", "assembled": False}

    output = root / "video.mp4"
    durations = _durations(root, beats)
    try:
        from PIL import Image
        from overlay import render_overlay
        with tempfile.TemporaryDirectory(dir=root) as temporary:
            frame_dir = Path(temporary)
            frame_paths = []
            for index, beat in enumerate(beats):
                source = next(iter(image_dir.glob(f"{int(beat['beat']):03d}.*")), None)
                if not source:
                    continue
                frame = Image.open(source).convert("RGB")
                text = str(beat.get("overlay_text", "")).strip()
                if text:
                    frame = render_overlay(frame, text, position="bottom-left")
                target = frame_dir / f"frame_{index:04d}.png"
                frame.save(target)
                frame_paths.append((target, durations[index]))
            concat = frame_dir / "concat.txt"
            lines = []
            for path, duration in frame_paths:
                escaped = str(path).replace("'", "'\\''")
                lines.extend([f"file '{escaped}'", f"duration {duration:.3f}"])
            if frame_paths:
                lines.append(f"file '{str(frame_paths[-1][0]).replace(chr(39), chr(39)+chr(92)+chr(39)+chr(39)+chr(39))}'")
            concat.write_text("\n".join(lines) + "\n", encoding="utf-8")
            audio = next((p for p in (root / "voice" / "narration.mp3", root / "voice_job" / "narration.mp3", root / "narration.mp3") if p.exists()), None)
            command = [ffmpeg, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(concat)]
            if audio:
                command += ["-i", str(audio), "-shortest"]
            command += ["-vf", "format=yuv420p", "-movflags", "+faststart", str(output)]
            subprocess.run(command, check=True, capture_output=True, text=True)
    except Exception as exc:
        return {"video_file": None, "status": f"assembly failed: {type(exc).__name__}", "error": str(exc)[:300], "assembled": False}
    return {"video_file": str(output), "status": "assembled", "assembled": True, "beat_count": len(frame_paths)}


def run(job: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    base = Path(__import__("app.settings", fromlist=["settings"]).settings()["root"]) / "jobs" / job["id"]
    root = base / "engine" if (base / "engine").exists() else base
    result = assemble_video(root)
    return {"stage": "assemble", "status": "completed", "stub": not result.get("assembled", False),
            "summary": "ဗီဒီယို assemble လုပ်ပြီးပါပြီ။" if result.get("assembled") else "ဗီဒီယို assemble အတွက် media မပြည့်စုံသေးပါ။",
            "data": result}
