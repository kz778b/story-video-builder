"""Run exactly one production research scout and write a UTF-8 diagnostic report."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.jobs import JobStore
from app.llm import LLM, provider_from_config, sanitize_error
from app.settings import settings
from app.stages.research import SCOUT_ANGLES, run_scout


def main() -> int:
    config = dict(settings())
    if os.getenv("STORY_VIDEO_BUILDER_MOCK", "").lower() in {"1", "true", "yes"}:
        config["stub_mode"] = True
    else:
        config["stub_mode"] = False
    if not config.get("gemini_api_key") and not config.get("stub_mode"):
        report = {"error_type": "ConfigurationError", "error_message": "GEMINI_API_KEY is not configured"}
    else:
        store = JobStore()
        job = store.create({"genres": ["folklore", "local beliefs"], "duration_minutes": 1, "topic": "one scout diagnostic"})
        try:
            llm = LLM(store, config=config, provider=provider_from_config(config))
            result = run_scout(job, 0, SCOUT_ANGLES[0], config, store, llm)
            report = {"job_id": job["id"], "angle": SCOUT_ANGLES[0], "result_summary": {
                "error_type": result.get("error_type"), "error_message": result.get("error_message"),
                "grounding_used": result.get("grounding_used"), "source_count": result.get("source_count"),
                "candidate_count": len(result.get("candidates", [])), "elapsed_seconds": result.get("elapsed_seconds"),
            }}
        except Exception as exc:
            report = {"error_type": type(exc).__name__, "error_message": sanitize_error(str(exc))}
    output_dir = ROOT / "diagnostic_reports"
    output_dir.mkdir(exist_ok=True)
    path = output_dir / f"scout-call-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
