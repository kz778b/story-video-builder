from typing import Any

def run(job: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    title = previous.get("ideas", {}).get("data", {}).get("title", "ဇာတ်လမ်း")
    return {"stage": "script", "status": "completed", "stub": True,
            "summary": "မြန်မာဘာသာ ဇာတ်ညွှန်းကို stub အဖြစ် ပြင်ဆင်ထားပါပြီ။",
            "data": {"title": title, "narration": "တစ်ခါက မျှော်လင့်ချက်ကို မလွှတ်ခဲ့တဲ့ လူငယ်တစ်ယောက် ရှိခဲ့ပါတယ်။ ဒီဇာတ်လမ်းက သတ္တိနဲ့ ကြိုးစားမှုအကြောင်း ပြောပြမှာ ဖြစ်ပါတယ်။"}}
