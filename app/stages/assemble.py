from typing import Any

def run(job: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    return {"stage": "assemble", "status": "completed", "stub": True,
            "summary": "ဗီဒီယို assemble အဆင့်ကို stub အဖြစ် ပြီးစီးပါပြီ။",
            "data": {"video_file": None, "status": "video assembler pending"}}
