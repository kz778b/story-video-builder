from typing import Any

def run(job: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    genres = ", ".join(job.get("input", {}).get("genres") or [])
    return {"stage": "ideas", "status": "completed", "stub": True,
            "summary": "ဇာတ်လမ်းအကြံဉာဏ်များကို stub အဖြစ် ပြင်ဆင်ထားပါပြီ။",
            "data": {"title": "မိုးပြီးနောက်က အလင်းရောင်", "genres": genres,
                     "ideas": ["သတ္တိနှင့် မျှော်လင့်ချက်အကြောင်း ဇာတ်လမ်း"]}}
