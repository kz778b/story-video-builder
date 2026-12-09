import importlib.util
import inspect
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
    samples = np.zeros(voice_worker.SAMPLE_RATE // 10, dtype=np.float32)
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, voice_worker.SAMPLE_RATE, 0, "NONE", "not compressed"))
        output.writeframes((samples * 32767).astype("<i2").tobytes())


def run_worker(tmp_path, chunk_items):
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    write_voice_ref(job_dir / "voice_ref.wav")
    (job_dir / "chunks.json").write_text(json.dumps({"voice": "shoon", "chunks": chunk_items}), encoding="utf-8")

    def fake_synthesize(text, voice_ref_path, seed, model_dir):
        return np.full(voice_worker.SAMPLE_RATE // 2, 0.01, dtype=np.float32)

    result = voice_worker.run_job(job_dir, fake_synthesize, model_dir=tmp_path / "model")
    status = json.loads((job_dir / "status.json").read_text(encoding="utf-8"))
    duration = status["chunks"][-1]["end_seconds"] if status["chunks"] else 0.0
    return result, status, duration


def base_chunks():
    return [{"id": f"c{index}", "sentence_id": f"s{index}", "text": f"စာ {index}"} for index in range(1, 4)]


def test_fixed_legacy_timing_and_final_chunk_has_no_pause(tmp_path):
    _, status, duration = run_worker(tmp_path, base_chunks())

    chunks = status["chunks"]
    assert [item["pause_after_seconds"] for item in chunks] == [0.2, 0.2, 0.0]
    assert math.isclose(duration, 3 * 0.5 + 2 * 0.2, abs_tol=1 / voice_worker.SAMPLE_RATE)
    assert all("pause_after_ms" not in item for item in chunks)


def test_unknown_chunk_fields_are_ignored(tmp_path):
    chunks = base_chunks()
    chunks[0].update({"emotion": "calm", "control": {"x": 1}, "speed": 0.8, "pause_after_ms": 900})

    _, status, _ = run_worker(tmp_path, chunks)

    assert len(status["chunks"]) == 3
    assert all("pause_after_ms" not in item for item in status["chunks"])


def test_callback_signature_matches_notebook_contract():
    notebook = Path(__file__).parents[1] / "colab" / "voice_worker.ipynb"
    source = notebook.read_text(encoding="utf-8")
    assert "synthesize_chunk(text, voice_ref_path, seed, model_dir)" in source
    assert list(inspect.signature(lambda text, voice_ref_path, seed, model_dir: None).parameters) == ["text", "voice_ref_path", "seed", "model_dir"]


def notebook_source() -> str:
    notebook = Path(__file__).parents[1] / "colab" / "voice_worker.ipynb"
    notebook_data = json.loads(notebook.read_text(encoding="utf-8"))
    return "\n".join("".join(cell.get("source", [])) for cell in notebook_data["cells"])


def test_notebook_has_no_hard_coded_job_id():
    source = notebook_source()
    assert "PUT_JOB_ID_HERE" not in source
    assert "SINGLE_JOB_ID" not in source
    for known in ("79ca099bb50c", "3419d78620b0", "6d4317808af0"):
        assert known not in source


def test_notebook_derives_job_id_from_uploaded_json():
    source = notebook_source()
    assert "uploaded = files.upload()" in source
    assert 'data.get("job_id")' in source
    assert 'JOB_DIR = STORYVOICE_DIR / "jobs" / JOB_ID' in source
    assert '(JOB_DIR / "chunks.json").write_text' in source
    assert "worker.run_job(JOB_DIR" in source
    assert "chunks.json ကို Drive ထဲသို့ ထည့်ပြီးပါပြီ။" in source


def test_notebook_model_generate_call_unchanged():
    source = notebook_source()
    assert "cfg_value=2.0" in source
    assert "inference_timesteps=10" in source
    assert "model.generate(text=normalized, reference_wav_path=str(voice_ref_path), cfg_value=2.0, inference_timesteps=10)" in source
    assert "pause_after_ms" not in source
    assert "emotion" not in source.lower()
