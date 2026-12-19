import os
from functools import lru_cache
from pathlib import Path
from typing import Any
import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}

@lru_cache
def settings() -> dict[str, Any]:
    config = _load_yaml(ROOT / "config.yaml")
    local = _load_yaml(ROOT / "config.local.yaml")
    config.update(local)
    config["root"] = ROOT
    config["gemini_api_key"] = os.getenv("GEMINI_API_KEY")
    config["openrouter_api_key"] = os.getenv("OPENROUTER_API_KEY")
    config["youtube_api_key"] = os.getenv("YOUTUBE_API_KEY")
    config["exa_api_key"] = os.getenv("EXA_API_KEY")
    config["stub_mode"] = bool(config.get("stub_mode", True))
    config.setdefault("provider", "gemini")
    config.setdefault("model", "gemini-2.5-flash")
    return config

def jobs_path() -> Path:
    path = ROOT / settings().get("paths", {}).get("jobs", "jobs")
    path.mkdir(parents=True, exist_ok=True)
    return path


def ideas_path() -> Path:
    path = ROOT / settings().get("paths", {}).get("ideas", "ideas")
    path.mkdir(parents=True, exist_ok=True)
    return path


def model_usage_path() -> Path:
    path = ROOT / settings().get("paths", {}).get("model_usage", "model-usage.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def cost_usage_path() -> Path:
    path = ROOT / settings().get("paths", {}).get("cost_usage", "model-costs.jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path
