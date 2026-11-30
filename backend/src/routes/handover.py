from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from src.cache import wake_worker
from src.enums import Role
from src.handover_enums import OrderState
from src.principal import current_user, require_any
from src.schemas.handover import (
    BatchItem, CorrectionAccepted, CorrectionInput, SignInput, SignResult,
)
from src.services import handover


router = APIRouter(prefix="/runs/{run_id}", tags=["Handover"])
operator = require_any(Role.ANALYST, Role.REVIEWER)


@router.get("/batch", response_model=BatchItem)
def read_batch(run_id: UUID, _user=Depends(current_user)):
    return handover.summary(run_id)


@router.get("/orders")
def list_orders(
    run_id: UUID,
    state: OrderState | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return handover.list_orders(run_id, state.value if state else None, limit, offset)


@router.get("/ledger")
def read_ledger(
    run_id: UUID,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return handover.ledger(run_id, limit, offset)


@router.get("/paddles/{paddle_id}")
def read_paddle(run_id: UUID, paddle_id: str, _user=Depends(current_user)):
    return handover.paddle_readback(run_id, paddle_id)


@router.post("/corrections", response_model=CorrectionAccepted, status_code=202)
def register_correction(
    run_id: UUID,
    data: CorrectionInput,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(operator),
):
    result = handover.register_correction(run_id, user["id"], data, key)
    if not result["replayed"]:
        wake_worker()
    return result


@router.post("/orders/{order_id}/sign", response_model=SignResult)
def sign_order(
    run_id: UUID,
    order_id: UUID,
    data: SignInput | None = None,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(operator),
):
    return handover.sign(run_id, order_id, user["id"], key or "")


@router.post("/orders/{order_id}/settle")
def settle_order(
    run_id: UUID,
    order_id: UUID,
    user=Depends(operator),
):
    return handover.settle(run_id, order_id, user["id"])
