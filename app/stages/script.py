from typing import Any
from pathlib import Path
import json

from ..llm import LLM
from ..jobs import JobStore
from ..settings import settings
from style_tools import load_style, style_prompt, self_check


def run(job: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    cfg = settings(); root = Path(cfg.get("root", Path(__file__).resolve().parents[2]))
    style_stats_data, guide, refs = load_style(root)
    target_words = round(float(job["input"].get("duration_minutes", 1)) * float(cfg.get("words_per_minute", 145)))
    topic = job["input"].get("topic") or "မြန်မာ့လျှို့ဝှက်ဇာတ်လမ်းတစ်ပုဒ်"
    context = json.dumps(previous.get("research", {}), ensure_ascii=False)[:12000]
    prompt = style_prompt(style_stats_data.get("stats", style_stats_data), guide, refs, topic, context, target_words)
    llm = LLM(JobStore(), config=cfg)
    if cfg.get("stub_mode", True) or not guide and not style_stats_data:
        script = "တစ်ခါက မိုးပြီးနောက် ရွာလေးအနားမှာ ထူးဆန်းတဲ့ ခြေရာတွေ ပေါ်လာခဲ့ပါတယ်။ အဲဒီခြေရာတွေက ဘယ်သူ့ခြေရာလဲဆိုတာ ဒီနေ့ထိ မသိရသေးပါဘူး။"
        return {"stage": "script", "status": "completed", "stub": True, "summary": "မြန်မာဘာသာ ဇာတ်ညွှန်းကို stub အဖြစ် ပြင်ဆင်ထားပါပြီ။", "data": {"title": topic, "narration": script, "style_check": {"ok": True, "stats": {}, "stats_issues": [], "overlap_runs": []}, "rewrites": 0}}
    result = llm.generate(job["id"], "script", prompt)
    script = result.text
    samples = []
    sample_dir = root / "style" / "samples"
    samples = [path.read_text(encoding="utf-8") for path in sample_dir.glob("*.txt")] if sample_dir.exists() else []
    check = self_check(script, samples, style_stats_data.get("stats", style_stats_data), float(cfg.get("style", {}).get("stats_tolerance", 0.35)))
    rewrites = 0
    while not check["ok"] and rewrites < 2:
        rewrites += 1
        fix = "Fix exactly these issues without borrowing sample wording: " + json.dumps(check, ensure_ascii=False)
        script = llm.generate(job["id"], f"script_rewrite_{rewrites}", prompt + "\n" + fix).text
        check = self_check(script, samples, style_stats_data.get("stats", style_stats_data), float(cfg.get("style", {}).get("stats_tolerance", 0.35)))
    return {"stage": "script", "status": "completed", "stub": cfg.get("stub_mode", True), "summary": "Original Burmese script generated with optional learned style guidance.", "data": {"title": topic, "narration": script, "style_check": check, "rewrites": rewrites}}
