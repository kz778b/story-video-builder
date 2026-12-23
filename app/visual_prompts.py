"""Visual prompts: beats (~4s) -> Gemini English scenes (stickman style)."""
import json
from pathlib import Path


def generate_visual_prompts(folder: Path) -> list[dict]:
    from .beats import build_beats
    from .image_prompts import _prompt_for_batch
    from .jobs import JobStore
    from .llm import LLM
    from .settings import settings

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
                        "end_seconds": round(start + secs, 3),
                        "pause_after_seconds": 0.2})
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
    batch = [{"id": f"b{b['beat']:03d}", "text": b["text"]} for b in beat_list]
    config = dict(settings())
    config["stub_mode"] = False
    config["provider"] = config.get("provider") or "gemini"
    llm = LLM(JobStore(folder.parent), config=config)
    result = llm.generate(folder.name, "image_prompts",
                          _prompt_for_batch(batch, ""),
                          json_mode=True, job_type="image_prompts",
                          retry_empty=False, timeout_seconds=180)
    data = json.loads(result.text)
    entries = {e["id"]: e["prompt"] for e in data.get("prompts", [])
               if e.get("id") and e.get("prompt")}
    items = []
    for b in beat_list:
        prompt = entries.get(f"b{b['beat']:03d}", "")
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
