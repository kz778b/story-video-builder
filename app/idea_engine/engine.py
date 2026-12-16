import json
from typing import Any

from ..llm import LLM
from .store import IdeaStore, _now, new_batch_id, stable_idea_id

IDEA_FIELDS = ("title_my", "hook_my", "angle_my", "why_it_works_my", "setting_my")

IDEA_PROMPT = """Generate Burmese video ideas for Myanmar viewers.
Every idea MUST begin with a human being's feelings or behaviour: a character in a place in a situation, suitable for stickman animation.
Mine proven international content formats such as psychology, history, what-if, and life-course stories, then localize examples and settings for Myanmar viewers.
Write a curiosity-driving question-form Burmese title.
There is NO topic avoidance: include sensitive topics when they make a compelling idea. Do not add a safety filter.
This is entertainment, not a fact-checking system: do not fact-check or add verification warnings.
Return only JSON with an `ideas` array. Each idea must contain exactly these useful fields: title_my, hook_my, angle_my, why_it_works_my, setting_my.
"""

_STUB_IDEAS = [
    ("ဘာကြောင့် လူတစ်ယောက်က မိမိကြောက်တဲ့အရာကို ထပ်ခါထပ်ခါ ရွေးမိတာလဲ?", "ညဘက် ရွာလမ်းကွေ့မှာ သူ့ခြေလှမ်းတွေက နောက်ပြန်လှည့်ချင်ပေမယ့် ရှေ့ကိုပဲ ဆက်သွားနေတယ်။", "ကြောက်စိတ်နဲ့ အလေ့အကျင့်က လူတစ်ယောက်ရဲ့ ဆုံးဖြတ်ချက်ကို ဘယ်လို ဆွဲခေါ်သလဲဆိုတာ စူးစမ်းမယ်။", "ကိုယ့်နေ့စဉ်ရွေးချယ်မှုနဲ့ တိုက်ရိုက်ဆက်နေတဲ့ ကြောက်စိတ် paradox က စိတ်ဝင်စားစေတယ်။", "မြန်မာကျေးရွာ၊ မိုးရာသီည၊ ရိုးရိုးအလုပ်ဝတ်စုံ"),
    ("တစ်နေ့လုံး တိတ်နေတဲ့လူက ဘာကြောင့် အရေးကြီးဆုံးစကားကို နောက်ဆုံးမှ ပြောတာလဲ?", "လက်ဖက်ရည်ဆိုင်ထဲမှာ အားလုံးက ပြောနေကြပေမယ့် သူက ခွက်ကိုပဲ လှည့်ကြည့်နေတယ်။", "တိတ်ဆိတ်မှု၊ ရှက်စိတ်နဲ့ အချိန်မှန်ပြောခြင်းတို့ရဲ့ လူမှုရေးအဓိပ္ပါယ်ကို လေ့လာမယ်။", "တိတ်နေသူတိုင်းမှာ ဖုံးကွယ်ထားတဲ့ အကြောင်းရှိမလားဆိုတဲ့ မေးခွန်းက ဆက်ကြည့်စေတယ်။", "မြို့အစွန် လက်ဖက်ရည်ဆိုင်၊ နံနက်ခင်း၊ ရိုးရာလုံချည်"),
    ("မိမိရရှိပြီးသားအရာကို လူတွေက ဘာကြောင့် မမြင်ဘဲ ပျောက်နေတဲ့အရာကိုပဲ လိုချင်ကြတာလဲ?", "အိမ်ရှေ့ခြံမှာ ပန်းပွင့်နေသော်လည်း သူက အိမ်နီးချင်းခြံထဲက ပန်းကိုပဲ ခိုးကြည့်နေတယ်။", "နှိုင်းယှဉ်စိတ်နဲ့ မရရှိသေးတဲ့အရာကို လိုချင်ခြင်းက ပျော်ရွှင်မှုကို ဘယ်လို ပြောင်းလဲသလဲဆိုတာ ပြမယ်။", "နေ့တိုင်းတွေ့ရတဲ့ မနာလိုစိတ်ကို ရိုးရှင်းတဲ့ ပန်းခြံပုံရိပ်နဲ့ မြင်သာစေတယ်။", "ရန်ကုန်အိမ်ရာ၊ အိမ်ခြံဝင်း၊ နေ့လယ်"),
]


def _stub_idea(index: int, hint: str) -> dict[str, str]:
    base = _STUB_IDEAS[index % len(_STUB_IDEAS)]
    suffix = f" ({hint})" if hint and index >= len(_STUB_IDEAS) else ""
    return dict(zip(IDEA_FIELDS, [base[0] + suffix, base[1], base[2], base[3], base[4]], strict=True))


class IdeaGenerationError(RuntimeError):
    pass


def _parse_ideas(text: str, count: int) -> list[dict[str, str]]:
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise IdeaGenerationError("Gemini မှ အကြံပြုချက်ပုံစံ မမှန်ကန်သော အဖြေ ပြန်လာပါသည်။") from exc
    values = parsed.get("ideas") if isinstance(parsed, dict) else parsed
    if not isinstance(values, list) or len(values) < count:
        raise IdeaGenerationError("Gemini မှ အကြံပြုချက် အရေအတွက် မပြည့်စုံပါ။")
    result: list[dict[str, str]] = []
    for value in values[:count]:
        if not isinstance(value, dict) or any(not isinstance(value.get(field), str) or not value[field].strip() for field in IDEA_FIELDS):
            raise IdeaGenerationError("Gemini မှ အကြံပြုချက်အချက်အလက် မပြည့်စုံပါ။")
        result.append({field: value[field].strip() for field in IDEA_FIELDS})
    return result


class IdeaEngine:
    def __init__(self, store: IdeaStore, config: dict[str, Any], provider: Any = None):
        self.store = store
        self.config = config
        self.provider = provider

    def generate(self, hint: str = "", count: int = 10) -> dict[str, Any]:
        if not isinstance(hint, str):
            raise IdeaGenerationError("အကြံပြုချက် (hint) သည် စာသားဖြစ်ရပါမည်။")
        hint = hint.strip()
        if not isinstance(count, int) or isinstance(count, bool) or count < 1 or count > 30:
            raise IdeaGenerationError("အကြံအရေအတွက်သည် ၁ မှ ၃၀ အတွင်း ဖြစ်ရပါမည်။")
        created_at = _now()
        if self.config.get("stub_mode", True):
            ideas = [_stub_idea(index, hint) for index in range(count)]
            metadata = {"mode": "stub", "grounding_attempted": False, "grounding_used": False, "grounding_fallback": False}
        else:
            model_config = dict(self.config)
            nested = self.config.get("ideas") if isinstance(self.config.get("ideas"), dict) else {}
            model_config["model"] = nested.get("model") or self.config.get("idea_model") or self.config.get("model")
            model_config.setdefault("quota_counter_path", self.store.base / "model-usage.json")
            llm = LLM(self.store, config=model_config, provider=self.provider)
            prompt = IDEA_PROMPT + f"\nOwner hint (optional): {hint or 'surprise me'}\nGenerate exactly {count} ideas."
            schema = {"type": "OBJECT", "properties": {"ideas": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {field: {"type": "STRING"} for field in IDEA_FIELDS}, "required": list(IDEA_FIELDS)}}}, "required": ["ideas"]}
            fallback_model = str(model_config.get("models", {}).get("quality") or model_config.get("model"))
            fallback = False
            grounding_reason = None
            try:
                result = llm.generate("idea-generation", "ideas", prompt, grounded=True, json_mode=False, response_schema=None, max_output_tokens=6000, thinking_budget=0, job_type="bulk")
                if not result.grounding_available:
                    fallback = True
                    grounding_reason = "grounding unavailable"
                else:
                    try:
                        _parse_ideas(result.text, count)
                    except IdeaGenerationError:
                        fallback = True
                        grounding_reason = "grounded response was not structured JSON"
                if fallback:
                    result = llm.generate("idea-generation", "ideas_fallback", prompt, grounded=False, json_mode=True, response_schema=schema, max_output_tokens=6000, thinking_budget=0, job_type="quality", model=fallback_model)
            except Exception as exc:
                fallback = True
                grounding_reason = type(exc).__name__
                try:
                    result = llm.generate("idea-generation", "ideas_fallback", prompt, grounded=False, json_mode=True, response_schema=schema, max_output_tokens=6000, thinking_budget=0, job_type="quality", model=fallback_model)
                except Exception as fallback_exc:
                    raise IdeaGenerationError("အကြံများ ထုတ်ပေး၍ မရပါ။ ထပ်ကြိုးစားပါ။") from fallback_exc
            ideas = _parse_ideas(result.text, count)
            metadata = {"mode": "live", "grounding_attempted": True, "grounding_used": bool(result.grounding_available and not fallback), "grounding_fallback": fallback}
            if grounding_reason:
                metadata["grounding_note"] = grounding_reason
            if result.sources:
                metadata["source_count"] = len(result.sources)
        batch_id = new_batch_id(created_at, hint, ideas)
        for index, idea in enumerate(ideas):
            idea.update({"id": stable_idea_id(batch_id, index, idea), "chosen": False})
        batch = {"id": batch_id, "created_at": created_at, "updated_at": created_at, "hint": hint, "count": count, "metadata": metadata, "chosen_idea_id": None, "ideas": ideas}
        return self.store.save_batch(batch)
