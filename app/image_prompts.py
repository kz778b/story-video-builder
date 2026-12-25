"""Documentary image prompts, one per voice chunk (~4 seconds of narration).

Reads <job>/voice_job/chunks.json, asks Gemini for one cinematic
documentary-style image prompt per chunk, writes <job>/image_prompts.json
and <job>/image_prompts.txt (numbered, for Flow generation).

Resume-safe: every finished prompt is saved to
<job>/image_prompts_partial.json as soon as its batch returns. If a batch
fails or Gemini leaves some ids out, re-running asks only for the missing
ids, so finished batches are never paid for twice.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

BATCH = 25

STYLE = (
    "Cute stick figure characters with round white heads and thick black "
    "outlines, simple dot eyes, expressive eyebrows, wearing colorful "
    "costume fitting the topic, detailed painted background, storybook "
    "illustration, 16:9. The scene must match the "
    "narration moment exactly. Connected scenes keep the same people, "
    "clothing and place: repeat the same physical description word for word. "
    "EVERY prompt MUST explicitly name each character's clothing, "
    "chosen to fit that scene's place, time, role and era (bedroom "
    "at night = pajamas, teashop = daytime clothes, office = office "
    "clothes, hospital = patient gown or doctor's coat, battlefield "
    "= soldier's uniform). Never omit clothing, and a blanket, bed "
    "or shadow is never a substitute for naming it. When place or "
    "time changes (teashop to bedroom, day to night, flashback), "
    "clothing MUST change to fit the new place and time (never "
    "daytime clothes in bed). "
    "If text appears in the scene (sign, phone message, title), write it "
    "exactly as given: Burmese text for Myanmar scenes, English otherwise. "
    "No watermark."
)


def _prompt_for_batch(chunks: list[dict], previous: str) -> str:
    lines = "\n".join(f"{c['id']}: {c['text']}" for c in chunks)
    return f"""You write image prompts for a Burmese narrated documentary video.
For each narration chunk below, write ONE image prompt in English.

Style rules: {STYLE}
Vary shot types: wide, close-up, over-shoulder, object detail, environment.
Each prompt 40-70 words. One clear focal subject. No text unless the
narration naturally implies a sign, message or title; then quote the exact
text to render.

Previous scene (keep the same people, clothing and place if the story
continues there; repeat their physical description word for word):
{previous or "none"}

Narration chunks:
{lines}

Reply with JSON only: {{"prompts": [{{"id": "s001", "prompt": "..."}}, ...]}}
One entry per chunk, same ids, same order."""


def _load_partial(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    if isinstance(data, dict):
        return {str(k): str(v) for k, v in data.items() if v}
    return {}


def _save_partial(path: Path, done: dict[str, str]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(done, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def generate(job_folder: str) -> Path:
    from .jobs import JobStore
    from .llm import LLM
    from .settings import settings

    folder = Path(job_folder)
    payload = json.loads((folder / "voice_job" / "chunks.json").read_text(encoding="utf-8"))
    chunks = payload["chunks"]
    partial_path = folder / "image_prompts_partial.json"
    done = _load_partial(partial_path)
    if done:
        print(f"ပြီးထားတာ {len(done)}/{len(chunks)} ရှိတယ်၊ ကျန်တာပဲ ဆက်ထုတ်မယ်", flush=True)

    llm = None
    for start in range(0, len(chunks), BATCH):
        batch = chunks[start:start + BATCH]
        missing = [c for c in batch if c["id"] not in done]
        if not missing:
            continue
        if llm is None:
            llm = LLM(JobStore(), config=settings())
        # Consistency across batch boundaries: hand Gemini the actual last
        # prompt before this batch, not just the last narration line.
        previous = ""
        for chunk in reversed(chunks[:start]):
            if chunk["id"] in done:
                previous = f"Narration: {chunk['text']}\nPrompt: {done[chunk['id']]}"
                break
        result = llm.generate(
            f"image-prompts-{start // BATCH + 1}", "image_prompts",
            _prompt_for_batch(missing, previous),
            json_mode=True, job_type="image_prompts",
            retry_empty=False, timeout_seconds=180,
        )
        data = json.loads(result.text)
        entries = {e["id"]: e["prompt"] for e in data.get("prompts", [])
                   if e.get("id") and e.get("prompt")}
        for chunk in missing:
            if chunk["id"] in entries:
                done[chunk["id"]] = entries[chunk["id"]]
        _save_partial(partial_path, done)
        print(f"Prompt {len(done)}/{len(chunks)}", flush=True)
        still_missing = [c["id"] for c in missing if c["id"] not in done]
        if still_missing:
            raise SystemExit(
                f"Prompt {len(still_missing)} ခု မရလိုက်ဘူး ({', '.join(still_missing[:5])})။ "
                f"ပြီးထားတဲ့ {len(done)} ခုကို သိမ်းထားပြီးပြီ။ "
                "ဒီ command ကိုပဲ ပြန် run ရင် မရသေးတာပဲ ဆက်ထုတ်မယ်၊ "
                "ပြီးထားတာအတွက် ပိုက်ဆံ ထပ်မကုန်ဘူး။"
            )

    prompts = [{"id": c["id"], "text": c["text"], "prompt": done[c["id"]]}
               for c in chunks]
    out_json = folder / "image_prompts.json"
    out_json.write_text(json.dumps(prompts, ensure_ascii=False, indent=2), encoding="utf-8")
    out_txt = folder / "image_prompts.txt"
    out_txt.write_text(
        "\n\n".join(f"{i}. {p['prompt']}" for i, p in enumerate(prompts, 1)),
        encoding="utf-8")
    print(f"ပြီးပြီ: {out_txt} ({len(prompts)} prompts)", flush=True)
    return out_txt


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("သုံးနည်း: python -m app.image_prompts <job_folder>")
    generate(sys.argv[1])
