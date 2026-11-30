from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from src.domain.contract import Parameters
from src.enums import RunState
from src.handover_enums import RunKind


class RunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: UUID
    parameters: Parameters = Parameters()


class RunItem(BaseModel):
    id: UUID
    dataset_id: UUID
    state: RunState
    parameters: Parameters
    attempts: int
    kind: RunKind = RunKind.BASE
    basis_run_id: UUID | None = None
    correction_generation: int | None = None
    excluded_ids: list[str] = []
    created_at: datetime
    finished_at: datetime | None
    failure: str | None


class RunDetail(RunItem):
    report: dict[str, Any] | None
