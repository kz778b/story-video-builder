# Story Video Builder

## Purpose

Generate Burmese (Myanmar Unicode) narrated story videos for YouTube. This first version is narrator-mode only and uses deterministic stage stubs by default.

## Pipeline

The stages are separate modules and run in this order:

`research -> ideas -> script -> image_prompts -> voice -> assemble`

Every run is a job under `jobs/<id>/`. Each completed stage saves both `<stage>.json` and readable `<stage>.md` using UTF-8. A failed stage may be resumed explicitly; resuming a stage runs only that stage and never silently reruns other stages.

## Configuration and secrets

- Non-secret settings belong in `config.yaml`.
- API keys belong only in `.env`; use `GEMINI_API_KEY` for the Gemini provider.
- Never put keys in source code, job artifacts, logs, prompts saved to disk, or error responses.
- The default provider is Gemini through the official `google-genai` SDK. `app/llm.py` remains provider-agnostic so a local OpenAI-compatible adapter can be added later.
- Stub mode is enabled by default, so tests and local development do not need a key or network access.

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
