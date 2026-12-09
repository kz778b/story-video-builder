from pathlib import Path
import pytest
from app.jobs import JobStore
from app.pipeline import Pipeline, PipelineError

def make_pipeline(tmp_path: Path):
    store = JobStore(tmp_path)
    state = store.create({"genres": ["Adventure", "Folklore"], "duration_minutes": 5, "topic": "မျှော်လင့်ချက်", "script": "တစ်ခါက ရွာလေးတစ်ရွာမှာ ဇာတ်လမ်းတစ်ပုဒ် ရှိခဲ့ပါတယ်။"})
    return store, Pipeline(store), state["id"]

def test_pipeline_stops_at_both_approval_gates(tmp_path):
    store, pipeline, job_id = make_pipeline(tmp_path)
    state = pipeline.run_until_gate(job_id)
    assert state["status"] == "waiting_for_approval"
    assert state["approval"]["stage"] == "ideas"
    assert state["stages"]["research"]["status"] == "completed"
    state = pipeline.approve(job_id, "ideas")
    assert state["approval"]["stage"] == "script"
    assert state["stages"]["image_prompts"]["status"] == "pending"
    state = pipeline.approve(job_id, "script")
    assert state["status"] == "completed"
    assert all(item["status"] == "completed" for item in state["stages"].values())

def test_approval_is_required(tmp_path):
    store, pipeline, job_id = make_pipeline(tmp_path)
    pipeline.run_until_gate(job_id)
    with pytest.raises(PipelineError):
        pipeline.run_until_gate(job_id, "image_prompts")

def test_resume_only_runs_selected_stage(tmp_path):
    store, pipeline, job_id = make_pipeline(tmp_path)
    state = pipeline.run_until_gate(job_id)
    state["stages"]["research"]["status"] = "failed"
    store.save(state)
    resumed = pipeline.resume(job_id, "research")
    assert resumed["stages"]["research"]["status"] == "completed"
    assert resumed["stages"]["ideas"]["status"] == "completed"
    assert resumed["approval"]["stage"] == "ideas"
    assert not (tmp_path / job_id / "script.json").exists()

def test_unknown_gate_rejected(tmp_path):
    _, pipeline, job_id = make_pipeline(tmp_path)
    with pytest.raises(PipelineError):
        pipeline.approve(job_id, "research")


def test_approval_rejects_missing_state_without_key_error(tmp_path):
    store, pipeline, job_id = make_pipeline(tmp_path)
    state = store.load(job_id)
    state["approval"] = {"stage": "ideas", "artifact_version": "version"}
    state["stages"].pop("ideas")
    store.save(state)

    with pytest.raises(PipelineError, match="ideas stage is missing"):
        pipeline.approve(job_id, "ideas")
