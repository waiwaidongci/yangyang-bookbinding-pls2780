from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.domain.contract import Parameters
from src.enums import RunState


class RunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: UUID
    parameters: Parameters = Parameters()
    # Optional continuity baseline for a withdrawal-retrain submitted directly
    # through POST /runs; the dedicated retrain endpoint sets this automatically.
    baseline_run_id: UUID | None = None
    # Remediation override: keep these originally accepted whole lots as the
    # holdout instead of re-deriving the supplier quartile split.
    holdout_lots: list[str] | None = Field(default=None, max_length=64)


class RunItem(BaseModel):
    id: UUID
    dataset_id: UUID
    state: RunState
    parameters: Parameters
    attempts: int
    created_at: datetime
    finished_at: datetime | None
    failure: str | None


class RunDetail(RunItem):
    report: dict[str, Any] | None
