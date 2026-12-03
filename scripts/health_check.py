"""Local environment checks for Story Video Builder.

Run from the repository with: py -X utf8 scripts/health_check.py
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")


def check(label: str, ok: bool, hint: str) -> bool:
    print(f"{'OK' if ok else 'PROBLEM'}  {label}")
    if not ok:
        print(f"        ပြင်ရန်: {hint}")
    return ok


def command_version(command: str) -> str | None:
    path = shutil.which(command)
    if not path:
        return None
    try:
        result = subprocess.run([command, "-version"], capture_output=True, text=True, timeout=5)
        return (result.stdout or result.stderr).splitlines()[0][:120]
    except (OSError, subprocess.SubprocessError):
        return None


def font_found() -> bool:
    roots = [ROOT / "style", Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"]
    names = ("noto", "padauk", "myanmar", "burmese")
    for folder in roots:
        if folder.exists():
            for path in folder.rglob("*"):
                if path.is_file() and path.suffix.lower() in {".ttf", ".otf", ".ttc"} and any(name in path.name.lower() for name in names):
                    return True
    return False


def main() -> int:
    results: list[bool] = []
    results.append(check("Python version", sys.version_info >= (3, 11), "Python 3.11+ ကို install လုပ်ပါ။"))
    results.append(check("ffmpeg on PATH", command_version("ffmpeg") is not None, "ffmpeg ကို install လုပ်ပြီး PATH ထဲထည့်ပါ။"))
    results.append(check("ffprobe on PATH", command_version("ffprobe") is not None, "ffmpeg package ထဲက ffprobe ကို PATH ထဲထည့်ပါ။"))
    results.append(check("GEMINI_API_KEY present", bool(os.environ.get("GEMINI_API_KEY")), ".env ထဲ GEMINI_API_KEY ထည့်ပါ (key ကို မပြပါ)။"))

    try:
        config = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8")) or {}
        local_path = ROOT / "config.local.yaml"
        if local_path.exists():
            config.update(yaml.safe_load(local_path.read_text(encoding="utf-8")) or {})
        stub = bool(config.get("stub_mode", True))
        model = str(config.get("model", "(မသတ်မှတ်ရသေး)"))
        results.append(check(f"config.yaml stub_mode={stub}", True, "config.yaml ကို စစ်ပါ။"))
        results.append(check(f"config.yaml model={model}", bool(config.get("model")), "config.yaml ထဲ model သတ်မှတ်ပါ။"))
    except Exception:
        results.append(check("config.yaml readable", False, "config.yaml ကို UTF-8 YAML အဖြစ် ပြင်ပါ။"))

    for folder in ("app", "jobs", "scripts", "colab", "style"):
        results.append(check(f"required folder {folder}/", (ROOT / folder).is_dir(), f"{folder}/ folder ကို ပြန်ဖန်တီးပါ။"))
    style_files = [ROOT / "style" / "style_guide.md", ROOT / "style" / "style_stats.json", ROOT / "style" / "rhythm_refs.md"]
    present = [path.name for path in style_files if path.is_file()]
    results.append(check(f"style files present: {', '.join(present) or 'none'}", bool(present), "style_learn.py ကို run ပြီး style ဖိုင်များဖန်တီးပါ။"))

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 8000))
        free = True
    except OSError:
        free = False
    finally:
        sock.close()
    results.append(check("port 8000 free", free, "port 8000 သုံးနေသော process ကို ရပ်ပါ။"))

    try:
        status = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True, timeout=5)
        clean = status.returncode == 0 and not status.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        clean = False
    results.append(check("git status clean", clean, "ပြောင်းထားသောဖိုင်များကို commit သို့မဟုတ် သိမ်းပါ။"))
    results.append(check("Myanmar subtitle font found", font_found(), "Noto Sans Myanmar သို့မဟုတ် Padauk font install လုပ်ပါ။"))
    print("\nOK" if all(results) else "\nPROBLEM")
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
