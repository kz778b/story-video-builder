import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..llm import LLM
from .store import IdeaStore

LENGTHS = {"short": 6000, "normal": 11000, "long": 14000}
BURMESE_RE = re.compile(r"[က-႟]")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ScriptWriterError(RuntimeError):
    pass


SCRIPT_PROMPT = """Write an original Burmese narration script for a YouTube stickman animation.
The viewer is the protagonist and address them as ခင်ဗျား. The narrator may occasionally say ကျွန်တော် as a friend telling a story, never as a lecturer.
Use a spoken register, as if telling a friend aloud in a Myanmar tea shop. Naturally use spoken particles such as နော်, ပေါ့, ဗျ, သိလား, and လေ several times across the script. Avoid essay or bookish connectors and stacked descriptive clauses. If a sentence would not be said aloud in a tea shop, rewrite it shorter. Example style: "ဒီလိုဖြစ်တာ နော်။ ခင်ဗျားလည်း ကြုံဖူးမှာပေါ့။"
Open inside a concrete scene or strange question, never with a greeting, definition, or 'today we will learn'. The first 2-3 sentences should feel personal and ask a question answered late.
Use curiosity loops: answer a small question, then open a bigger one, with frequent ဒါပေမဲ့ pivots where the obvious explanation is incomplete.
Use concrete everyday Myanmar scenes such as a tea shop, bus, family, or a phone at midnight. Every abstract claim needs a drawable stickman scene.
Most sentences must be 5-12 words, with a hard aim of no sentence over about 18 words. Use one idea per sentence and put a short punch sentence after a longer one. For တို aim for 70-90 sentences, ပုံမှန် 120-160 sentences, and ရှည် 150-190 sentences. Spread 9-17 rhetorical questions through a full script, not in one cluster; scale down for တို.
A science/history layer is REQUIRED: name at least one real psychology concept, experiment, or historical mechanism relevant to the idea, and explain what it predicts the protagonist feels or does through a scene, not as a definition-first lecture. Model knowledge and hearsay are allowed; no citations or source lists; do not add a fact-checking system.
Do not recycle scenes: every paragraph must add a new layer, place, or fact. The opening scene may return only once at the end, changed; reuse the same prop, sound, or image at most twice in the whole script.
End with energy, never a fade: a conclusion marker (ဆိုတော့ conclusion ပြောရရင်), then 4-6 short lively sentences returning to the opening scene, ending on a direct question to the viewer. Honest limits come before this final lift, never as the last word. No lecture, moral, lesson summary, or CTA.
Keep Myanmar Unicode script, occasional English concept names, and digits only. Never output Korean, Chinese, Cyrillic, Thai, or another writing system.
No headings, bullets, markdown, stage directions, or [pause]. Return narration only, with no JSON wrapper.
"""


def _length_choice(value: str | None) -> tuple[str, int]:
    choice = (value or "normal").strip().lower()
    if choice not in LENGTHS:
        raise ScriptWriterError("အရှည်ရွေးချယ်မှု မမှန်ကန်ပါ။")
    return choice, LENGTHS[choice]


def _counts(text: str) -> dict[str, int | float]:
    sentences = [part.strip() for part in re.split(r"[။!?！？]+", text) if part.strip()]
    words = [word for word in re.split(r"\s+", text.strip()) if word]
    sentence_count = len(sentences)
    return {"char_count": len(text), "sentence_count": sentence_count, "average_words_per_sentence": round(len(words) / sentence_count, 2) if sentence_count else 0.0}


_FOREIGN_SCRIPT_RE = re.compile(r"[ᄀ-ᇿ⺀-鿿぀-ヿ가-힯Ѐ-ӿ฀-๿]")


def _clean_foreign_glitches(text: str) -> tuple[str, list[str]]:
    found = _FOREIGN_SCRIPT_RE.findall(text)
    if not found:
        return text, []
    if len(found) <= 5:
        return _FOREIGN_SCRIPT_RE.sub("", text), ["အခြားစာရေးစနစ်မှ စာလုံးအနည်းငယ်ကို ဖယ်ရှားထားပါသည်။"]
    raise ScriptWriterError("Script တွင် မြန်မာစာမဟုတ်သော စာရေးစနစ်များ ပါဝင်နေပါသည်။")


def validate_script(text: str) -> tuple[str, dict[str, int | float], list[str]]:
    cleaned = text.strip()
    if cleaned.startswith("```") or re.search(r"(?m)^\s*(#{1,6}|[-*]\s|\[pause\])", cleaned, re.I):
        raise ScriptWriterError("Script တွင် heading သို့မဟုတ် markdown မပါရပါ။")
    if not cleaned:
        raise ScriptWriterError("Script ဗလာဖြစ်နေပါသည်။")
    cleaned, foreign_warnings = _clean_foreign_glitches(cleaned)
    counts = _counts(cleaned)
    burmese = len(BURMESE_RE.findall(cleaned))
    warnings: list[str] = list(foreign_warnings)
    if burmese < max(20, len(cleaned) // 20):
        warnings.append("မြန်မာစာအချိုး နည်းနေပါသည်။")
    if counts["average_words_per_sentence"] > 18:
        warnings.append("တစ်ဝါကျ ပျမ်းမျှ စာလုံးရေ များနေပါသည်။")
    return cleaned, counts, warnings


_STUB = """ညဘက် လက်ဖက်ရည်ဆိုင်ပိတ်ပြီး အိမ်ပြန်တဲ့လမ်းမှာ ခင်ဗျားက ဖုန်းကို တစ်ခါထပ်ဖွင့်ကြည့်မိတယ်။ ဘာသတင်းမှ မဝင်သေးတာ သိလျက်နဲ့ ဘာကြောင့် ဖွင့်ကြည့်မိတာလဲ။

ဒီအလေ့အကျင့်က ခင်ဗျားတစ်ယောက်တည်းရဲ့ အားနည်းချက်မဟုတ်ဘူး။ မနက်ဘတ်စ်ကားပေါ်မှာလည်း ခင်ဗျားက လူတွေကို မကြည့်ဘဲ စကရင်ကိုပဲ ကြည့်နေတတ်တယ်။ တစ်ခါတလေ ဖုန်းထဲမှာ ဘာမှမရှိတာထက် အသစ်တစ်ခုခု ရှိမလားဆိုတဲ့ မျှော်လင့်ချက်က ပိုကြီးနေတတ်တယ်။

ဒါပေမဲ့ စိတ်ဝင်စားစရာက မျှော်လင့်ချက်ရလို့သာ ခင်ဗျားဖွင့်ကြည့်တာ မဟုတ်ဘူး။ မရသေးတဲ့ဆုလာဘ်ကို စောင့်ရတဲ့အချိန်က ဦးနှောက်ကို ပိုပြီးချည်နှောင်ထားတာ။ လက်ဖက်ရည်ခွက်အောက်က ဖုန်းလေး လင်းလာမလားဆိုပြီး စောင့်နေတဲ့ အခိုက်အတန့်ဟာ ဇာတ်လမ်းရဲ့အစပဲ။

နောက်တစ်ခါ အိမ်ပြန်လမ်းမှာ ဖုန်းကို ဖွင့်မိရင် ကိုယ့်ကိုယ်ကို မအပြစ်တင်ပါနဲ့။ ဖုန်းထဲက အဖြေကိုသာ မစောင့်နေတာ ဖြစ်နိုင်တယ်။ ခင်ဗျားက မသေချာမှုကို ခဏလောက် သက်သာစေမယ့် အလင်းရောင်လေးကို စောင့်နေတာ ဖြစ်နိုင်တယ်။"""


class ScriptWriter:
    def __init__(self, idea_store: IdeaStore, config: dict[str, Any], provider: Any = None):
        self.idea_store, self.config, self.provider = idea_store, config, provider
        self.base = idea_store.base / "scripts"
        self.base.mkdir(parents=True, exist_ok=True)

    def _idea(self, idea_id: str) -> dict[str, Any]:
        _, idea = self.idea_store.find_idea(idea_id)
        return idea

    def _path(self, idea_id: str) -> Path:
        if not idea_id or Path(idea_id).name != idea_id:
            raise FileNotFoundError(idea_id)
        return self.base / f"{idea_id}.json"

    def get(self, idea_id: str) -> dict[str, Any]:
        path = self._path(idea_id)
        if not path.is_file():
            raise FileNotFoundError(idea_id)
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)

    def _save(self, document: dict[str, Any]) -> dict[str, Any]:
        path = self._path(document["idea_id"])
        temp = path.with_name(f".{path.name}.tmp")
        temp.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temp.replace(path)
        return document

    def _version(self, text: str, choice: str, route: str, notes_used: bool, warnings: list[str]) -> dict[str, Any]:
        clean, counts, validation_warnings = validate_script(text)
        return {"id": f"v{int(datetime.now(timezone.utc).timestamp() * 1000)}", "text": clean, "length": choice, "created_at": _now(), "route": route, "notes_used": notes_used, "warnings": warnings + validation_warnings, **counts}

    def generate(self, idea_id: str, length: str = "normal") -> dict[str, Any]:
        idea = self._idea(idea_id)
        choice, target = _length_choice(length)
        route = "stub" if self.config.get("stub_mode", True) else "quality"
        notes_used = False
        if self.config.get("stub_mode", True):
            text = _STUB
        else:
            prompt = SCRIPT_PROMPT + f"\nTarget length: approximately {target} characters (acceptable range ±20%).\nChosen idea:\n{json.dumps({key: idea.get(key, '') for key in ('title_my', 'hook_my', 'angle_my', 'setting_my')}, ensure_ascii=False)}"
            llm = LLM(self.idea_store, config=self.config, provider=self.provider)
            result = llm.generate("script-writer", "script_writer", prompt, grounded=False, json_mode=False, job_type="quality", max_output_tokens=max(5000, target // 2), thinking_budget=0)
            text = result.text
            try:
                text, _, _ = validate_script(text)
            except ScriptWriterError:
                repair = llm.generate("script-writer", "script_writer_repair", prompt + "\nContinue or repair this into narration only; return no markdown.", grounded=False, json_mode=False, job_type="quality", max_output_tokens=max(5000, target // 2), thinking_budget=0)
                text = repair.text
        version = self._version(text, choice, route, notes_used, [])
        try:
            document = self.get(idea_id)
        except FileNotFoundError:
            document = {"idea_id": idea_id, "created_at": _now(), "current_version_id": None, "versions": [], "sent_job_id": None}
        document["updated_at"] = _now()
        document["current_version_id"] = version["id"]
        document["versions"].append(version)
        return self._save(document)

    def save_edit(self, idea_id: str, text: str) -> dict[str, Any]:
        document = self.get(idea_id)
        current = next((item for item in document["versions"] if item["id"] == document.get("current_version_id")), None)
        if current is None:
            raise ScriptWriterError("လက်ရှိ script မတွေ့ပါ။")
        version = self._version(text, current["length"], "edited", current.get("notes_used", False), [])
        document["updated_at"] = _now()
        document["current_version_id"] = version["id"]
        document["versions"].append(version)
        return self._save(document)

    def restore(self, idea_id: str, version_id: str) -> dict[str, Any]:
        document = self.get(idea_id)
        if not any(item["id"] == version_id for item in document["versions"]):
            raise FileNotFoundError(version_id)
        document["current_version_id"] = version_id
        document["updated_at"] = _now()
        return self._save(document)

    def current(self, idea_id: str) -> dict[str, Any]:
        document = self.get(idea_id)
        current = next((item for item in document["versions"] if item["id"] == document.get("current_version_id")), None)
        if current is None:
            raise ScriptWriterError("လက်ရှိ script မတွေ့ပါ။")
        return {"idea_id": idea_id, "current": current, "versions": document["versions"], "sent_job_id": document.get("sent_job_id")}
