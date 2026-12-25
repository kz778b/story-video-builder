"""Visual prompts: beats (~4s) -> Gemini English scenes (stickman style)."""
import json
from pathlib import Path

from .image_prompts import _prompt_for_batch

BATCH = 25
MAX_OUTPUT_TOKENS = 12000


def _load_partial(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(key): str(value) for key, value in data.items() if str(value or "").strip()}


def _save_partial(path: Path, done: dict[str, str]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(done, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def generate_visual_prompts(folder: Path) -> list[dict]:
    from .beats import build_beats
    from .jobs import JobStore
    from .llm import LLM
    from .settings import settings

    folder = Path(folder)
    chunks_json = json.loads((folder / "voice_job" / "chunks.json").read_text(encoding="utf-8"))
    status_json = json.loads((folder / "voice_job" / "status.json").read_text(encoding="utf-8"))
    pairs = list(zip(chunks_json.get("chunks") or [], status_json.get("chunks") or []))
    total_secs = float(status_json.get("seconds") or 0)
    total_chars = sum(len(c.get("text", "")) for c, _ in pairs) or 1
    start = 0.0
    adapted = []
    for c, s in pairs:
        secs = float(s.get("seconds") or 0)
        if not secs and s.get("end_seconds") is not None:
            secs = float(s["end_seconds"]) - float(s.get("start_seconds") or 0)
        if not secs and total_secs:
            secs = total_secs * len(c.get("text", "")) / total_chars
        adapted.append({"sentence_id": c.get("sentence_id") or c.get("id"),
                        "text": c.get("text", ""), "start_seconds": round(start, 3),
                        "end_seconds": round(start + secs, 3), "pause_after_seconds": 0.2})
        start += secs + 0.2
    beats = build_beats(chunks_json, {**status_json, "chunks": adapted})
    beat_list = beats.get("beats") or []
    # Design A: beat text/prompts unchanged; Nara only corrects beat times
    # from the real narration. Failure keeps estimated times + warning.
    from .nara_timing import correct_beat_items
    timing_items = [{"beat_text": b["text"], "start": b["start_seconds"],
                     "end": b["end_seconds"]} for b in beat_list]
    timing_items, timing_info = correct_beat_items(folder, timing_items)
    for beat, timed in zip(beat_list, timing_items):
        beat["start_seconds"] = timed["start"]
        beat["end_seconds"] = timed["end"]
        beat["duration_seconds"] = round(timed["end"] - timed["start"], 3)
    beats["timing"] = timing_info
    if timing_info.get("duration_seconds"):
        beats["narration_seconds"] = timing_info["duration_seconds"]
    if timing_info.get("warning"):
        beats.setdefault("warnings", []).append(timing_info["warning"])
    (folder / "voice_job" / "beats.json").write_text(
        json.dumps(beats, ensure_ascii=False, indent=2), encoding="utf-8")

    batch_items = [{"id": f"b{b['beat']:03d}", "text": b["text"]} for b in beat_list]
    partial_path = folder / "visual_prompts_partial.json"
    done = _load_partial(partial_path)
    if done:
        print(f"ပြီးထားတာ {len(done)}/{len(batch_items)} ရှိတယ်၊ ကျန်တာပဲ ဆက်ထုတ်မယ်", flush=True)

    config = dict(settings())
    config["stub_mode"] = False
    config["provider"] = config.get("provider") or "gemini"
    llm = None
    batch_size = max(1, int(BATCH))
    for start in range(0, len(batch_items), batch_size):
        batch = batch_items[start:start + batch_size]
        missing = [item for item in batch if item["id"] not in done]
        if not missing:
            continue
        if llm is None:
            llm = LLM(JobStore(folder.parent), config=config)
        previous = ""
        for item in reversed(batch_items[:start]):
            if item["id"] in done:
                previous = f"Narration: {item['text']}\nPrompt: {done[item['id']]}"
                break
        result = llm.generate(
            folder.name, "image_prompts",
            _prompt_for_batch(missing, previous),
            json_mode=True, job_type="image_prompts",
            retry_empty=False, timeout_seconds=180,
            max_output_tokens=MAX_OUTPUT_TOKENS,
        )
        data = json.loads(result.text)
        entries = {e["id"]: e["prompt"] for e in data.get("prompts", [])
                   if e.get("id") and e.get("prompt")}
        for item in missing:
            if item["id"] in entries:
                done[item["id"]] = entries[item["id"]]
        _save_partial(partial_path, done)
        still_missing = [item["id"] for item in missing if item["id"] not in done]
        if still_missing:
            raise RuntimeError(
                f"Prompt {len(still_missing)} ခု မရလိုက်ဘူး ({', '.join(still_missing[:5])})။ "
                f"ပြီးထားတဲ့ {len(done)} ခုကို သိမ်းထားပြီးပြီ။"
            )
        print(f"Prompt {len(done)}/{len(batch_items)}", flush=True)

    items = []
    for b in beat_list:
        item_id = f"b{b['beat']:03d}"
        prompt = done.get(item_id, "")
        if not prompt:
            raise RuntimeError(f"Beat {b['beat']} prompt မရပါ။")
        items.append({"serial": b["beat"], "chunk": b["text"],
                      "beat_text": b["text"],
                      "seconds": round(b["end_seconds"] - b["start_seconds"], 3),
                      "start": b["start_seconds"], "end": b["end_seconds"],
                      "timing_source": timing_info.get("source", "estimated"),
                      "prompt": prompt})
    (folder / "visual_prompts.json").write_text(
        json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    return items
