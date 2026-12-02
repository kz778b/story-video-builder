# Voice Stage and Colab Worker Design

This document designs the next Voice stage without changing the existing web app or starting a server. It keeps generated audio out of Git and minimizes local disk use by preferring MP3 for long-lived artifacts.

## 1. Notebook worker contract

The manually started Colab notebook is the first implementation target. It uses Google Drive as a mailbox:

```text
My Drive/
└── StoryVoice/
    ├── cache/                 # VoxCPM2 weights and metadata; downloaded once
    └── jobs/
        └── <job-id>/
            ├── chunks.json
            ├── regen.json     # optional: {"chunks": [{"id": "002", "seed": 9182}]}
            ├── status.json
            ├── audio/
            │   ├── 001_take01.mp3
            │   ├── 002_take01.mp3
            │   ├── 002_take02.mp3
            │   └── narration.mp3
            └── narration.wav  # temporary/rebuild input; delete after MP3 is made
```

Every chunk has a stable three-digit ID assigned from its original order (`001`, `002`, …). The ID never changes when a chunk is regenerated.

### `chunks.json`

```json
{
  "job_id": "example",
  "voice": "shoon",
  "chunks": [
    {"id": "001", "text": "..."},
    {"id": "002", "text": "..."}
  ]
}
```

### Regeneration

`regen.json` is written by the caller or mailbox UI:

```json
{
  "chunks": [
    {"id": "002", "seed": 9182},
    {"id": "004", "seed": 4410}
  ]
}
```

The worker must:

1. Validate IDs against `chunks.json`.
2. Process only listed chunks.
3. Keep all old files and increment the take number (`002_take02.mp3`, not overwrite `002_take01.mp3`).
4. Use the requested seed for the new take.
5. Rebuild `narration.wav` and `narration.mp3` in original chunk order, selecting the newest take for regenerated chunks and the current take for untouched chunks.
6. Update `status.json` atomically after every chunk and after the joined narration is written.
7. Clear or archive the consumed `regen.json` only after successful regeneration; leave it in place with an error status if the run fails.

### `status.json`

```json
{
  "job_id": "example",
  "state": "running",
  "setup_seconds": 12.4,
  "generation_seconds": 38.7,
  "updated_at": "2026-12-02T00:00:00Z",
  "chunks": [
    {
      "id": "001",
      "text": "...",
      "duration_seconds": 7.2,
      "seed": 1234,
      "take": 1,
      "file": "audio/001_take01.mp3",
      "state": "completed"
    }
  ],
  "error": null
}
```

The worker prints setup time separately from generation time. Setup includes Drive/cache discovery and model load; generation includes chunk synthesis and joining only.

## 2. Drive cache

Use `StoryVoice/cache` as the single cache location for VoxCPM2 weights and required tokenizer/config files. On notebook startup:

- Check for the complete expected file manifest and optional checksums.
- If complete, load from Drive and print `setup: cache hit`.
- If incomplete, download once into a temporary cache directory, verify the manifest, then atomically move it into `StoryVoice/cache` and print `setup: cache populated`.
- Never download directly over a usable cache.
- Do not copy model weights into the PC project or Git repository.

The worker should use a Drive-backed temporary working directory for WAV intermediates, encode the final deliverable as MP3, and delete chunk WAVs and the joined WAV after successful encoding. Keep chunk MP3 takes and the final MP3 because they support review/regeneration.

## 3. Backend abstraction for the web app (future; no web-app change now)

```python
class VoiceBackend(Protocol):
    def submit_job(self, job_id: str, chunks: list[dict], voice: str) -> None: ...
    def status(self, job_id: str) -> dict: ...
    def fetch_chunks(self, job_id: str) -> list[dict]: ...
    def regenerate(self, job_id: str, chunk_ids: list[str], seeds: list[int]) -> None: ...
```

### `drive_mailbox`

- `submit_job`: write `chunks.json` to the Drive mailbox and signal that the user should start/run the Colab notebook manually.
- `status`: read `status.json`.
- `fetch_chunks`: read metadata and download only selected MP3 chunks when needed.
- `regenerate`: write validated `regen.json` with IDs and seeds.
- Keep audio remote by default; cache only the currently previewed MP3 locally and delete it when no longer needed.

### `colab_api` (later)

- `submit_job`: create/reuse an eligible Colab runtime and execute the notebook worker.
- `status`: use the runtime/session status and the Drive mailbox status.
- `fetch_chunks`: retrieve selected MP3s through the documented runtime proxy or Drive.
- `regenerate`: write `regen.json` and execute the worker again.
- Must be opt-in and must not be implemented by the current web-app change.

## 4. Future UI design

The voice sample upload belongs in the same story-creation step as topic, duration, and genre selection. The selected sample is a style/reference input, not a secret; validate type and size and store it outside Git.

After script approval, the Voice stage shows:

- A chunk list with stable ID, Burmese text, duration, seed, take number, and status.
- An MP3 audio player per chunk.
- `mark as bad` per chunk.
- A seed field or generated replacement seed for each marked chunk.
- `regenerate marked`, which writes only those IDs to `regen.json`.
- A progress/status view from `status.json`.
- A final `approve narration` button that records the selected take set and final `narration.mp3` version.

Do not load all audio into memory or store large audio in the app repository. Keep only the final/preview MP3 locally; leave source and historical takes in Drive.

## 5. Official Colab API research only

Sources consulted:

- [Google Colab API](https://developers.google.com/colab/api) — the requested top-level URL returned 404 in the fetch environment, so details below come from its official Google Developers reference pages.
- [Official Colab MCP reference](https://developers.google.com/colab/api/reference/mcp)
- [`list_runtime_specs` MCP tool](https://developers.google.com/colab/api/reference/mcp/tools_list/list_runtime_specs)
- [`create_runtime` MCP tool](https://developers.google.com/colab/api/reference/mcp/tools_list/create_runtime)
- [Official REST reference](https://developers.google.com/colab/api/reference/rest)
- [REST `runtimespecs.list`](https://developers.google.com/colab/api/reference/rest/v1beta/runtimespecs/list)

Plain-language findings:

- **Authentication:** The REST `runtimespecs.list` reference says OAuth 2.0 is required and lists these scopes: `https://www.googleapis.com/auth/colaboratory` and `https://www.googleapis.com/auth/colaboratory.readonly`. The MCP page describes connecting an MCP client to `https://colaboratory.googleapis.com/mcp` but does not specify the credential flow on that page.
- **Google Cloud setup:** The official REST pages consulted do not document project creation, API enablement, billing setup, or client registration steps. Do not assume those steps from unofficial guides; obtain them from the current Google Cloud/Colab account setup flow before implementing `colab_api`.
- **GPU/free-tier eligibility:** Call `list_runtime_specs` before `create_runtime`. It returns CPU/GPU/TPU variants, accelerator, shape, and an `eligible` boolean. A free-tier user can create a GPU runtime only if the returned GPU spec has `eligible: true`; the docs do not promise that free accounts are eligible or guarantee capacity.
- **Runtime creation limits:** The MCP reference says runtime creation is slow and quota-limited. Reuse an existing runtime where possible. Failure can mean unavailable capacity, exhausted usage quota, or too many active runtimes. `RESOURCE_EXHAUSTED` means rate limiting; use exponential backoff. A `DEADLINE_EXCEEDED` create may continue; repeating the identical request waits for the pending creation.
- **Execution:** The MCP reference documents reusable sessions (`create_session`) and `execute_code`; session execution can run up to 600 seconds. A timeout does not necessarily stop underlying code. Session calls need a fresh UUID execution ID; reuse the same ID to reattach after timeout/temporary unavailability. The consulted pages do not document a separate billing rate.
- **File movement:** The MCP reference says to get temporary runtime connection details with `get_runtime`, then transfer through the runtime proxy: `GET /files/{path}` for downloads and `PUT /api/contents/{path}` for uploads, with a proxy-token header. Individual requests should remain below 50 MB; larger files can be numbered chunks ending with chunk `-1`. Connection tokens expire after roughly an hour. Runtime files persist across sessions but disappear when the runtime is deleted.
- **Quotas and cost:** The official pages consulted explicitly mention quota-limited runtime creation and usage/rate-limit failures, but do not publish numeric quotas, free-tier GPU guarantees, or prices. Treat GPU availability and cost as account/subscription-specific. No Colab API call was made for this research.
