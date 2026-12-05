# Story Video Builder

## Purpose

Generate Burmese (Myanmar Unicode) narrated story videos for YouTube. This version has a real Gemini-grounded research stage and deterministic stubs for offline tests; later stages remain stubs by default.

## Research scouts

The research stage runs up to eight angle-specific scouts, with `max_scouts` and `research.concurrency` configured in `config.yaml`. Real mode requests Gemini Google Search grounding and records only grounding metadata URLs. If grounding is unavailable, the research artifact says so and keeps source URLs empty; it never invents citations. Stub mode returns eight offline uncertain results.

The stages are separate modules and run in this order:

`research -> ideas -> script -> image_prompts -> voice -> assemble`

Every run is a job under `jobs/<id>/`. Each completed stage saves both `<stage>.json` and readable `<stage>.md` using UTF-8. A failed stage may be resumed explicitly; resuming a stage runs only that stage and never silently reruns other stages.

## Configuration and secrets

- Non-secret settings belong in `config.yaml`.
- API keys belong only in `.env`; use `GEMINI_API_KEY` for the Gemini provider.
- Never put keys in source code, job artifacts, logs, prompts saved to disk, or error responses.
- The default provider is Gemini through the official `google-genai` SDK. `app/llm.py` remains provider-agnostic so a local OpenAI-compatible adapter can be added later.
- Stub mode is enabled by default, so tests and local development do not need a key or network access.
- The research stage uses a plain-text grounded search call followed by an ungrounded JSON conversion call. Empty model responses are errors, and every call logs finish reason, thought tokens, source count, and error type.
- Job creation is asynchronous; the API returns immediately, progress is persisted in `job.json`, and `/api/jobs/{id}/cancel` requests cancellation.
- Do not start the web server automatically; the user runs Uvicorn manually.
- Scene planning and Flow import are offline/manual: `story_engine.py --resume out/<id> --plan-scenes` writes self-contained prompts under `engine/scenes/`; never call an image-generation API. Imported files are copied, never deleted.
- Scene prompts must not mention aspect ratio and must end with `no text, no letters, no numbers, no watermark`; Burmese overlay text is rendered later.
- Voice chunks are sentence-keyed (`s001`, `s002`, ...) and Colab `status.json` records measured duration plus start/end and pause metadata.
- The local browser UI exposes job script editing, scene planning, Flow prompt artifacts, image import, contact sheets, overlay previews, and video assembly through `/api/jobs/{id}/...`. Media operations reuse `scene_planner.py` and `overlay.py`; image folders are copied into the job and never deleted. Assembly uses imported beat images, measured voice timing when available, fallback beat estimates, ffmpeg, and Burmese overlays.

## Unicode

All Burmese text must remain valid Unicode (UTF-8) end to end. Use explicit UTF-8 file I/O and JSON serialization with readable Unicode. Do not transliterate Burmese text.

## Approval gates

The server enforces approval gates after `ideas` and `script`. The next stage cannot run until the user approves the current artifact through the API/UI. Approval is tied to the current artifact version.

## LLM calls and accounting

All future model calls go through `app/llm.py`, which owns provider selection, timeout, retries, and per-job token/cost records. Stage modules must not create SDK clients directly. Tests mock provider calls and remain offline.

## Existing TTS model

`nara-mini-v1/` is existing read-only model data. Do not modify, move, regenerate, clean, or include it in commits. The voice stage is a stub adapter in this version.

## Run and test

PowerShell:

```powershell
cd C:\Users\Kyaw Htay Aung\Documents\story-video-builder
py -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m pytest -q
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>. Create a job with multiple genres, approve the ideas gate, approve the script gate, and inspect `jobs/<id>/`.

Git Bash:

```bash
cd /c/Users/Kyaw\ Htay\ Aung/Documents/story-video-builder
source .venv/Scripts/activate
python -m pytest -q
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Tests are offline and must not require Gemini credentials, network access, or TTS model inference.
