from pathlib import Path
import json
import pytest
from app.jobs import JobStore
from app.models import STAGES, GATES
from app.pipeline import Pipeline, PipelineError


def make_pipeline(tmp_path: Path):
    store = JobStore(tmp_path)
    state = store.create({"genres": ["Adventure", "Folklore"], "duration_minutes": 5, "topic": "မျှော်လင့်ချက်", "script": "တစ်ခါက ရွာလေးတစ်ရွာမှာ ဇာတ်လမ်းတစ်ပုဒ် ရှိခဲ့ပါတယ်။"})
    return store, Pipeline(store), state["id"]


def test_script_first_pipeline_stops_at_voice_gate(tmp_path):
    store, pipeline, job_id = make_pipeline(tmp_path)
    state = pipeline.run_until_gate(job_id)
    assert STAGES == ["voice", "image_prompts", "assemble"]
    assert GATES == {"voice"}
    assert state["status"] == "waiting_for_approval"
    assert state["approval"]["stage"] == "voice"
    assert state["stages"]["voice"]["status"] == "completed"
    assert state["stages"]["image_prompts"]["status"] == "pending"
    assert not (tmp_path / job_id / "research.json").exists()
    assert not (tmp_path / job_id / "ideas.json").exists()
    assert not (tmp_path / job_id / "script.json").exists()
    chunks = json.loads((tmp_path / job_id / "voice_job" / "chunks.json").read_text(encoding="utf-8"))
    assert chunks["chunks"][-1]["text"] == "တစ်ခါက ရွာလေးတစ်ရွာမှာ ဇာတ်လမ်းတစ်ပုဒ် ရှိခဲ့ပါတယ်။"
    assert all(set(item) == {"id", "sentence_id", "text"} for item in chunks["chunks"])


def test_approving_voice_continues_to_completion(tmp_path):
    store, pipeline, job_id = make_pipeline(tmp_path)
    pipeline.run_until_gate(job_id)
    state = pipeline.approve(job_id, "voice")
    assert state["status"] == "completed"
    assert state["approval"] is None
    assert all(item["status"] == "completed" for item in state["stages"].values())


def test_approval_is_required(tmp_path):
    store, pipeline, job_id = make_pipeline(tmp_path)
    pipeline.run_until_gate(job_id)
    with pytest.raises(PipelineError):
        pipeline.run_until_gate(job_id, "image_prompts")


def test_resume_only_runs_selected_stage(tmp_path):
    store, pipeline, job_id = make_pipeline(tmp_path)
    state = pipeline.run_until_gate(job_id)
    state["stages"]["voice"]["status"] = "failed"
    store.save(state)
    resumed = pipeline.resume(job_id, "voice")
    assert resumed["stages"]["voice"]["status"] == "completed"
    assert resumed["approval"]["stage"] == "voice"
    assert not (tmp_path / job_id / "research.json").exists()


def test_unknown_gate_rejected(tmp_path):
    _, pipeline, job_id = make_pipeline(tmp_path)
    with pytest.raises(PipelineError):
        pipeline.approve(job_id, "ideas")


def test_approval_rejects_missing_state_without_key_error(tmp_path):
    store, pipeline, job_id = make_pipeline(tmp_path)
    state = store.load(job_id)
    state["approval"] = {"stage": "voice", "artifact_version": "version"}
    state["stages"].pop("voice")
    store.save(state)

    with pytest.raises(PipelineError, match="voice stage is missing"):
        pipeline.approve(job_id, "voice")
