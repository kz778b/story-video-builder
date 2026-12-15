from enum import StrEnum
from typing import Any
from pydantic import BaseModel, Field, field_validator

STAGES = ["voice", "image_prompts", "assemble"]
GATES = {"voice"}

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
    # Script-only creation is the default: genres/duration/topic stay optional
    # for backward compatibility with existing API callers that still supply
    # them. Absent genres are inferred inside H2; absent duration is never
    # faked (real duration comes from the uploaded MP3/timing timeline).
    genres: list[str] = Field(default_factory=list)
    duration_minutes: float | None = Field(default=None, gt=0, le=180)
    topic: str | None = Field(default=None, max_length=500)
    script: str = Field(min_length=1)
    # No style/presentation fields: every job uses the single unified
    # stickman style. Legacy clients sending style_id/presentation have
    # those extras ignored by pydantic (never a 422, never stored).

    @field_validator("genres")
    @classmethod
    def clean_genres(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value if item.strip()]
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
