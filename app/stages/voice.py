from typing import Any

def run(job: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    return {"stage": "voice", "status": "completed", "stub": True,
            "summary": "အသံဖန်တီးမှုကို stub အဖြစ် မှတ်တမ်းတင်ထားပါပြီ။",
            "data": {"status": "voice adapter pending", "audio_file": None}}
