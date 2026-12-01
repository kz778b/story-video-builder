import os
from functools import lru_cache
from pathlib import Path
from typing import Any
import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

@lru_cache
def settings() -> dict[str, Any]:
    with (ROOT / "config.yaml").open("r", encoding="utf-8") as handle:
        config = yaml.safe_load(handle) or {}
    config["root"] = ROOT
    config["gemini_api_key"] = os.getenv("GEMINI_API_KEY")
    config["stub_mode"] = bool(config.get("stub_mode", True))
    config.setdefault("provider", "gemini")
    config.setdefault("model", "gemini-2.5-flash")
    return config

def jobs_path() -> Path:
    path = ROOT / settings().get("paths", {}).get("jobs", "jobs")
    path.mkdir(parents=True, exist_ok=True)
    return path
