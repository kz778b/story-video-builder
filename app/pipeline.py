import hashlib
from typing import Any, Callable

from .jobs import JobStore, lock_for, now
from .llm import sanitize_error
from .models import GATES, STAGES, JobStatus, StageStatus
from .stages import assemble, image_prompts, voice

RUNNERS: dict[str, Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]] = {
    "image_prompts": image_prompts.run, "voice": voice.run, "assemble": assemble.run,
}

class PipelineError(Exception):
    pass

class Pipeline:
    def __init__(self, store: JobStore):
        self.store = store

    def _previous(self, job_id: str, stage: str) -> dict[str, Any]:
        index = STAGES.index(stage)
        result: dict[str, Any] = {}
        for earlier in STAGES[:index]:
            try:
                result[earlier] = self.store.stage_result(job_id, earlier)
            except FileNotFoundError as exc:
                raise PipelineError(f"Missing prerequisite artifact: {earlier}") from exc
        return result

    def _next_pending(self, state: dict[str, Any]) -> str | None:
        for stage in STAGES:
            if state["stages"][stage]["status"] != StageStatus.COMPLETED.value:
                return stage
        return None

    def run_until_gate(self, job_id: str, start_stage: str | None = None) -> dict[str, Any]:
        with lock_for(job_id):
            state = self.store.load(job_id)
            if self.store.deletion_requested(job_id):
                return state
            stage = start_stage or self._next_pending(state)
            while stage:
                if self.store.deletion_requested(job_id):
                    return self.store.load(job_id)
                if self.store.load(job_id).get("cancel_requested"):
                    state = self.store.load(job_id)
                    state["status"] = "failed"
                    state["error"] = "cancelled by user"
                    self.store.update_progress(state, state.get("progress", {}).get("current", 0), "cancelled by user", len(STAGES))
                    return state
                self._run_one(state, stage)
                state = self.store.load(job_id)
                if state.get("cancel_requested"):
                    state["status"] = JobStatus.FAILED.value
                    state["error"] = "cancelled by user"
                    self.store.update_progress(state, state.get("progress", {}).get("current", 0), "cancelled by user", len(STAGES))
                    return state
                if stage in GATES:
                    state["status"] = JobStatus.WAITING.value
                    state["current_stage"] = stage
                    state["approval"] = {"stage": stage, "approved": False,
                                          "artifact_version": state["stages"][stage]["artifact_version"]}
                    state["stages"][stage]["approved"] = False
                    self.store.update_progress(state, STAGES.index(stage) + 1, f"Waiting for approval: {stage}", len(STAGES))
                    return state
                stage = self._next_pending(state)
            state["status"] = JobStatus.COMPLETED.value
            state["current_stage"] = None
            self.store.update_progress(state, len(STAGES), "finished", len(STAGES))
            return state

    def _run_one(self, state: dict[str, Any], stage: str) -> None:
        if stage not in STAGES:
            raise PipelineError(f"Unknown stage: {stage}")
        index = STAGES.index(stage)
        if any(state["stages"][prior]["status"] != StageStatus.COMPLETED.value for prior in STAGES[:index]):
            raise PipelineError("Prerequisite stages are not complete")
        if any(prior in GATES and not state["stages"][prior].get("approved", False) for prior in STAGES[:index]):
            raise PipelineError("Approval is required before continuing")
        if self.store.deletion_requested(state["id"]):
            raise PipelineError("ဤ job ကို ဖျက်ရန် တောင်းဆိုထားပြီးဖြစ်သောကြောင့် ဆက်လက်လုပ်ဆောင်၍မရပါ။")
        state["status"] = JobStatus.RUNNING.value
        state["current_stage"] = stage
        state["error"] = None
        state["cancel_requested"] = self.store.load(state["id"]).get("cancel_requested", state.get("cancel_requested", False))
        state["stages"][stage] = {"status": StageStatus.RUNNING.value, "error": None}
        self.store.update_progress(state, index, f"Running: {stage}", len(STAGES))
        try:
            previous = self._previous(state["id"], stage)
            state["_job_folder"] = str(self.store.path(state["id"]))
            try:
                result = RUNNERS[stage](state, previous)
            finally:
                state.pop("_job_folder", None)
            if self.store.deletion_requested(state["id"]):
                return
            self.store.save_stage(state, stage, result)
            digest = hashlib.sha256(str(result).encode("utf-8")).hexdigest()[:16]
            state["stages"][stage] = {"status": StageStatus.COMPLETED.value,
                                       "artifact_version": digest, "error": None}
            self.store.update_progress(state, index + 1, f"Completed: {stage}", len(STAGES))
        except Exception as exc:
            safe_error = sanitize_error(str(exc))
            state["status"] = JobStatus.FAILED.value
            state["error"] = f"{stage}: {type(exc).__name__}: {safe_error}"
            state["stages"][stage] = {"status": StageStatus.FAILED.value, "error": safe_error}
            self.store.update_progress(state, index, f"Failed: {stage}", len(STAGES))
            raise

    def approve(self, job_id: str, stage: str) -> dict[str, Any]:
        if stage not in GATES:
            raise PipelineError("Only voice is an approval gate")
        with lock_for(job_id):
            state = self.store.load(job_id)
            if self.store.deletion_requested(job_id):
                raise PipelineError("ဤ job ကို ဖျက်ရန် တောင်းဆိုထားပြီးဖြစ်သောကြောင့် ဆက်လက်လုပ်ဆောင်၍မရပါ။")
            stages = state.get("stages")
            if not isinstance(stages, dict):
                raise PipelineError("Invalid job state: stages are missing")
            stage_state = stages.get(stage)
            if not isinstance(stage_state, dict):
                raise PipelineError(f"Invalid job state: {stage} stage is missing")
            approval = state.get("approval")
            if not isinstance(approval, dict) or approval.get("stage") != stage:
                raise PipelineError("This stage is not waiting for approval")
            artifact_version = approval.get("artifact_version")
            if not artifact_version:
                raise PipelineError("This stage has no valid artifact to approve")
            if artifact_version != stage_state.get("artifact_version"):
                raise PipelineError("Approval is stale for the current artifact")
            state["approval"]["approved"] = True
            stage_state["approved"] = True
            self.store.save(state)
            next_index = STAGES.index(stage) + 1
            if next_index >= len(STAGES):
                return state
            state["approval"] = None
            self.store.save(state)
        try:
            return self.run_until_gate(job_id, STAGES[next_index])
        except Exception as exc:
            raise PipelineError(
                f"Could not continue after approving {stage}: {sanitize_error(str(exc))}"
            ) from exc

    def resume(self, job_id: str, stage: str) -> dict[str, Any]:
        if stage not in STAGES:
            raise PipelineError(f"Unknown stage: {stage}")
        with lock_for(job_id):
            state = self.store.load(job_id)
            if self.store.deletion_requested(job_id):
                raise PipelineError("ဤ job ကို ဖျက်ရန် တောင်းဆိုထားပြီးဖြစ်သောကြောင့် ဆက်လက်လုပ်ဆောင်၍မရပါ။")
            if state["stages"][stage]["status"] not in {StageStatus.FAILED.value, StageStatus.RUNNING.value}:
                raise PipelineError("Only failed or interrupted stages can be resumed")
            self._run_one(state, stage)
            return self.store.load(job_id)
