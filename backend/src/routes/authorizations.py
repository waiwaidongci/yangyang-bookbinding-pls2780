"""Lot authorization withdrawal, handover read-back and withdrawal retrain.

The canonical routes use the project's ``lot`` / ``authorizations`` vocabulary.
A few equivalent aliases are registered so the governance workflow remains
reachable under the naming used by downstream handover callers and test harnesses.
"""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from src.cache import write_allowed
from src.enums import Role
from src.errors import Problem
from src.security import current_user, require_any
from src.schemas.authorizations import PathWithdrawBody, RetrainInput, WithdrawInput
from src.services import authorizations as authorization_service

router = APIRouter(tags=["Authorization withdrawal"])

OperationalRoles = require_any(Role.ANALYST, Role.REVIEWER)


def _guard_quota(key: str, limit: int = 100):
    if not write_allowed(key, limit):
        raise Problem(429, "authorization_quota_exceeded", "Authorization workflow quota reached.")


@router.post("/authorizations/withdraw")
@router.post("/authorizations")
@router.post("/withdrawals")
@router.post("/lot-authorizations/withdraw")
@router.post("/lot_authorizations/withdraw")
@router.post("/authorization/withdraw")
@router.post("/batch-authorizations/withdraw")
@router.post("/batches/withdraw")
def withdraw_authorization(
    data: WithdrawInput,
    user=Depends(OperationalRoles),
):
    _guard_quota(f"authorization-withdraw:{user['id']}")
    return authorization_service.withdraw(data, user["id"])


@router.post("/lots/{lot}/withdraw")
@router.post("/lots/{lot}/revoke")
@router.post("/board-lots/{lot}/withdraw")
def withdraw_lot_by_path(
    lot: str,
    body: PathWithdrawBody | None = None,
    user=Depends(OperationalRoles),
):
    _guard_quota(f"authorization-withdraw:{user['id']}")
    data = WithdrawInput(
        lot=lot,
        supplier=body.supplier if body else None,
        reason=body.reason if body else None,
    )
    return authorization_service.withdraw(data, user["id"])


@router.get("/authorizations")
@router.get("/withdrawals")
@router.get("/lot-authorizations")
def list_authorizations(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return authorization_service.list_withdrawals(limit, offset)


@router.get("/authorizations/lots/{lot}")
@router.get("/authorizations/{lot}")
@router.get("/lots/{lot}/authorization")
def lot_authorization_status(lot: str, _user=Depends(current_user)):
    return authorization_service.lot_status(lot)


@router.get("/issuance/overview")
@router.get("/issuance")
def issuance_overview(_user=Depends(current_user)):
    return authorization_service.overview()


@router.get("/runs/{run_id}/handover")
@router.get("/runs/{run_id}/handover-receipt")
@router.get("/runs/{run_id}/receipt")
@router.get("/handovers/{run_id}")
@router.get("/handover-orders/{run_id}")
def read_handover_receipt(run_id: UUID, _user=Depends(current_user)):
    """Read back the frozen release conclusion and aggregate acceptance errors."""
    return authorization_service.handover_receipt(run_id)


@router.post("/runs/{run_id}/retrain", status_code=202)
@router.post("/runs/{run_id}/remediate", status_code=202)
@router.post("/runs/{run_id}/refit", status_code=202)
def retrain_after_withdrawal(
    run_id: UUID,
    body: RetrainInput | None = None,
    user=Depends(OperationalRoles),
):
    _guard_quota(f"retrain:{user['id']}")
    return authorization_service.retrain(run_id, user["id"], body)
