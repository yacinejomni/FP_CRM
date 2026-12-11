"""Read-only: there are deliberately no POST/PATCH/PUT/DELETE routes on the audit log."""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends

from crm_core.audit import service
from crm_core.audit.models import AuditAction
from crm_core.audit.schemas import AuditEntryRead
from crm_core.common.pagination import Page, PageParams
from crm_core.db import DbSession
from crm_core.iam.deps import Principal, require

router = APIRouter(prefix="/audit", tags=["audit"])


def _page(items: list[AuditEntryRead], total: int, params: PageParams) -> Page[AuditEntryRead]:
    return Page[AuditEntryRead](items=items, total=total, page=params.page, size=params.size)


@router.get("", response_model=Page[AuditEntryRead])
def list_entries(
    db: DbSession,
    principal: Annotated[Principal, Depends(require("audit.read"))],
    params: Annotated[PageParams, Depends()],
    record_type: str | None = None,
    record_id: uuid.UUID | None = None,
    actor_id: uuid.UUID | None = None,
    action: AuditAction | None = None,
    source: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> Page[AuditEntryRead]:
    """Newest first. `since` is inclusive, `until` exclusive."""
    items, total = service.list_entries(
        db,
        params,
        record_type=record_type,
        record_id=record_id,
        actor_id=actor_id,
        action=action,
        source=source,
        since=since,
        until=until,
    )
    return _page(items, total, params)


@router.get("/record-types", response_model=list[str])
def list_record_types(
    principal: Annotated[Principal, Depends(require("audit.read"))],
) -> list[str]:
    return service.audited_record_types()


@router.get("/{record_type}/{record_id}", response_model=Page[AuditEntryRead])
def record_history(
    db: DbSession,
    record_type: str,
    record_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require("audit.read"))],
    params: Annotated[PageParams, Depends()],
) -> Page[AuditEntryRead]:
    """History of one record, newest first."""
    items, total = service.record_history(db, params, record_type, record_id)
    return _page(items, total, params)
