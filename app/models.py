from enum import StrEnum
from typing import Any
from pydantic import BaseModel, Field, field_validator

STAGES = ["research", "ideas", "script", "image_prompts", "voice", "assemble"]
GATES = {"ideas", "script"}

class StageStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING = "waiting_for_approval"
    COMPLETED = "completed"
    FAILED = "failed"

class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING = "waiting_for_approval"
    FAILED = "failed"
    COMPLETED = "completed"

class CreateJobRequest(BaseModel):
    genres: list[str] = Field(min_length=1)
    duration_minutes: float = Field(gt=0, le=180)
    topic: str | None = Field(default=None, max_length=500)
    script: str = Field(min_length=1)

    @field_validator("genres")
    @classmethod
    def clean_genres(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value if item.strip()]
        if not cleaned:
            raise ValueError("Select at least one genre")
        return list(dict.fromkeys(cleaned))

    @field_validator("script")
    @classmethod
    def clean_script(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Please paste your story script")
        return cleaned

class JobState(BaseModel):
    id: str
    created_at: str
    updated_at: str
    input: dict[str, Any]
    status: JobStatus
    current_stage: str | None = None
    stages: dict[str, dict[str, Any]]
    approval: dict[str, Any] | None = None
    error: str | None = None

class StageResult(BaseModel):
    stage: str
    status: str = "completed"
    stub: bool = True
    summary: str
    data: dict[str, Any] = Field(default_factory=dict)
