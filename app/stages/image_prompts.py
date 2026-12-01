from typing import Any

def run(job: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    return {"stage": "image_prompts", "status": "completed", "stub": True,
            "summary": "ပုံဖော်ရန် prompt များကို stub အဖြစ် ပြင်ဆင်ထားပါပြီ။",
            "data": {"prompts": ["A peaceful Myanmar village after rain, cinematic illustration", "A hopeful traveler walking toward warm sunrise"]}}
