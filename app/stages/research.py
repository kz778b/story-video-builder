from typing import Any

def run(job: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    topic = job["input"].get("topic") or "မြန်မာ့ပုံပြင်တစ်ပုဒ်"
    return {"stage": "research", "status": "completed", "stub": True,
            "summary": "သုတေသနအဆင့်ကို စမ်းသပ် stub အဖြစ် ပြီးစီးပါပြီ။",
            "data": {"topic": topic, "notes": "နောက်ပိုင်းတွင် ရင်းမြစ်များကို ထည့်သွင်းမည်။"}}
