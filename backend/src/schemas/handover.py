from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.handover_enums import BatchState, OrderAction, OrderOrigin, OrderState


class CorrectionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    paddle_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    reason: str = Field(min_length=4, max_length=300)


class CorrectionItem(BaseModel):
    id: UUID
    batch_run_id: UUID
    generation: int
    paddle_id: str
    reason: str
    run_id: UUID
    created_at: datetime


class BatchItem(BaseModel):
    batch_run_id: UUID
    state: BatchState
    generation: int
    published_generation: int
    current_run_id: UUID
    previous_run_id: UUID | None = None
    previous_generation: int | None = None
    latest_refit_run_id: UUID | None = None
    refit_pending: bool = False
    counts: dict[str, int]
    corrections: list[CorrectionItem] = []
    updated_at: datetime


class CorrectionAccepted(BaseModel):
    correction: CorrectionItem
    batch: BatchItem
    run_id: UUID
    excluded_ids: list[str]
    replayed: bool


class OrderItem(BaseModel):
    id: UUID
    batch_run_id: UUID
    paddle_id: str
    action: OrderAction
    state: OrderState
    generation: int
    origin: OrderOrigin
    supersedes_order_id: UUID | None = None
    pending_action: str | None = None
    pending_run_id: UUID | None = None
    created_at: datetime
    updated_at: datetime


class SignInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    outcome: Literal["acknowledge"] = "acknowledge"
    note: str | None = Field(default=None, max_length=300)


class ReceiptItem(BaseModel):
    id: UUID
    order_id: UUID
    batch_run_id: UUID
    paddle_id: str
    action: OrderAction
    created_at: datetime

    model_config = ConfigDict(extra="forbid")


class SignResult(BaseModel):
    receipt: ReceiptItem
    order: OrderItem
    replayed: bool


class LedgerItem(BaseModel):
    seq: int
    kind: str
    paddle_id: str | None = None
    order_id: UUID | None = None
    run_id: UUID | None = None
    details: dict
    created_at: datetime
