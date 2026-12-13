from pathlib import Path
from typing import Any

from ..beats import build_beats_for_job
from ..flow_prompts import build_flow_prompts_for_job, read_flow_prompts_for_job
from ..jobs import JobStore
from ..llm import LLM
from ..settings import settings
from ..story_bible import build_story_bible_for_job, require_style


def run(job: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    folder = Path(job["_job_folder"])
    config = dict(settings())
    mode = job.get("image_prompts_mode")
    adapter = job.get("image_prompts_adapter")
    if mode is not None and mode not in {"stub", "live"}:
        raise ValueError("image_prompts_mode must be stub or live")
    if mode == "live" and adapter is None:
        adapter = LLM(JobStore(folder.parent), config=config)

    # The normal UI path waits for uploaded timings before this stage. Existing
    # offline pipeline tests may advance directly after the voice gate; preserve
    # that legacy completion behavior without presenting prompts as ready.
    if not (folder / "voice_job" / "status.json").is_file():
        return {
            "stage": "image_prompts", "status": "completed", "stub": True,
            "summary": "Voice timing upload is required before Flow prompts are generated.",
            "data": {"mode": "unavailable", "flow_prompts_ready": False},
        }

    # Build beats first: this validates chunks.json/status.json before any bible or
    # Flow call, so a mismatched upload cannot trigger paid generation.
    try:
        beats = build_beats_for_job(folder)
    except (FileNotFoundError, ValueError) as exc:
        raise ValueError(f"အသံ timing ဖိုင်များ မကိုက်ညီပါ။ chunks.json နှင့် status.json ကို ဤ job အတွက် ပြန်စစ်ပြီး ပြန်တင်ပါ။ ({exc})") from exc
    saved_style = job.get("flow_style") if isinstance(job, dict) else None
    saved_preset_id = saved_style.get("preset_id") if isinstance(saved_style, dict) else None
    # A saved but unknown style is a clear Burmese error, never a silent
    # fallback to a model-chosen style and never a KeyError crash.
    selected_style = require_style(saved_preset_id) if saved_preset_id is not None else None
    bible = build_story_bible_for_job(folder, adapter=adapter, config=config, mode=mode, style_preset=selected_style)
    flow = build_flow_prompts_for_job(folder, adapter=adapter, config=config, mode=mode)
    view = read_flow_prompts_for_job(folder, config=config, mode=mode)
    if not view["ready"]:
        raise ValueError(view["error"] or "Flow prompt artifact is incomplete")
    return {
        "stage": "image_prompts",
        "status": "completed",
        "stub": flow["mode"] != "live",
        "summary": "Google Flow still-image prompts are ready." if flow["mode"] == "live" else "Offline Google Flow still-image prompts are ready.",
        "data": {
            "mode": flow["mode"],
            "model": flow["model"],
            "total_beats": flow["total_beats"],
            "beats_artifact": "voice_job/beats.json",
            "story_bible_artifact": "voice_job/story_bible.json",
            "flow_prompts_artifact": "voice_job/flow_prompts.json",
            "beat_count": beats["stats"]["count"],
            "story_bible_mode": bible.get("mode"),
        },
    }
