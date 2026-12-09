import importlib.util
import json
import math
import shutil
import wave
from pathlib import Path

import pytest

np = pytest.importorskip("numpy", reason="numpy is required for voice worker audio tests")
if shutil.which("ffmpeg") is None:
    pytest.skip("ffmpeg is required for voice worker audio tests", allow_module_level=True)

WORKER_PATH = Path(__file__).parents[1] / "colab" / "voice_worker.py"
_spec = importlib.util.spec_from_file_location("story_voice_worker_test", WORKER_PATH)
voice_worker = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(voice_worker)


def write_voice_ref(path: Path) -> None:
    samples = (np.zeros(voice_worker.SAMPLE_RATE // 10, dtype=np.float32) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, voice_worker.SAMPLE_RATE, 0, "NONE", "not compressed"))
        output.writeframes(samples.tobytes())


def run_worker(tmp_path, chunk_items):
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    write_voice_ref(job_dir / "voice_ref.wav")
    (job_dir / "chunks.json").write_text(json.dumps({"voice": "shoon", "chunks": chunk_items}, allow_nan=True), encoding="utf-8")

    def fake_synthesize(text, voice_ref_path, seed, model_dir):
        return np.full(voice_worker.SAMPLE_RATE // 2, 0.01, dtype=np.float32)

    result = voice_worker.run_job(job_dir, fake_synthesize, model_dir=tmp_path / "model")
    status = json.loads((job_dir / "status.json").read_text(encoding="utf-8"))
    duration = status["chunks"][-1]["end_seconds"] if status["chunks"] else 0.0
    return result, status, duration


def base_chunks():
    return [{"id": f"c{index}", "sentence_id": f"s{index}", "text": f"စာ {index}"} for index in range(1, 4)]


def test_absent_pause_keeps_legacy_timing_and_duration(tmp_path):
    _, status, duration = run_worker(tmp_path, base_chunks())

    chunks = status["chunks"]
    assert [item["pause_after_seconds"] for item in chunks] == [0.2, 0.2, 0.0]
    assert math.isclose(duration, 3 * 0.5 + 2 * 0.2, abs_tol=1 / voice_worker.SAMPLE_RATE)
    assert all(item["pause_after_ms"] == 200 for item in chunks)


def test_each_chunk_pause_controls_gap_and_timing(tmp_path):
    chunks = base_chunks()
    chunks[0]["pause_after_ms"] = 200
    chunks[1]["pause_after_ms"] = 800
    _, status, duration = run_worker(tmp_path, chunks)

    entries = status["chunks"]
    assert [item["pause_after_seconds"] for item in entries] == [0.2, 0.8, 0.0]
    assert [item["start_seconds"] for item in entries] == [0.0, 0.7, 2.0]
    assert [item["end_seconds"] for item in entries] == [0.5, 1.2, 2.5]
    assert math.isclose(duration, 3 * 0.5 + 0.2 + 0.8, abs_tol=1 / voice_worker.SAMPLE_RATE)


def test_invalid_pause_values_fallback_or_clamp(tmp_path):
    chunks = base_chunks()
    chunks[0]["pause_after_ms"] = "slow"
    chunks[1]["pause_after_ms"] = -20
    chunks[2]["pause_after_ms"] = 99999
    chunks.append({"id": "c4", "text": "စာ 4", "pause_after_ms": True})
    chunks.append({"id": "c5", "text": "စာ 5", "pause_after_ms": float("nan")})

    _, status, _ = run_worker(tmp_path, chunks)

    entries = status["chunks"]
    assert [item["pause_after_ms"] for item in entries] == [200, 0, 3000, 200, 200]
    assert [item["pause_after_seconds"] for item in entries] == [0.2, 0.0, 3.0, 0.2, 0.0]


def test_unknown_chunk_fields_are_ignored(tmp_path):
    chunks = base_chunks()
    chunks[0].update({"emotion": "calm", "control": {"x": 1}, "speed": 0.8})

    _, status, _ = run_worker(tmp_path, chunks)

    assert len(status["chunks"]) == 3
    assert status["chunks"][0]["pause_after_ms"] == 200
