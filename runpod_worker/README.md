# RunPod Serverless Voice Worker

Build and push this folder as a RunPod Serverless endpoint image. The worker
runs VoxCPM2 (`openbmb/VoxCPM2`, `load_denoiser=False`, cfg 2.0, 10 timesteps)
and returns one MP3 plus measured per-chunk timings.

## Model / voice placement

- Bake the model into the image by setting `VOXCPM_MODEL_DIR` (for example
  `/models/VoxCPM2`), or let `VOXCPM_MODEL` (default `openbmb/VoxCPM2`) load it
  on the first request.
- Put reference voices on a RunPod network volume (mounted at
  `/runpod-volume` by default):
  `/runpod-volume/voices/<voice>.wav` and `<voice>.txt`.
  The default voice is `na_ngal`.
- The backend normally sends `reference_wav_b64` and `reference_text` directly
  in the request, so a volume is optional.

## Request / response

Input:

```json
{
  "chunks": [{"id": "s001", "text": "စာကြောင်း..."}],
  "voice": "na_ngal",
  "reference_wav_b64": "...",
  "reference_text": "..."
}
```

Output:

```json
{
  "audio_mp3_b64": "...",
  "timings": [{"id": "s001", "dur_sec": 4.21}],
  "duration_seconds": 690.7,
  "sample_rate": 48000,
  "voice": "na_ngal"
}
```

## Endpoint setup

1. Build/push this directory to a container registry.
2. In RunPod console create a Serverless endpoint using that image.
3. Put `RUNPOD_API_KEY` and `RUNPOD_ENDPOINT_ID` in the Story Video Builder
   `.env` (never commit). Then select **RunPod Serverless** on the Voice page.
