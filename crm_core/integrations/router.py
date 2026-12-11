"""Read-only view of the sync state, for admins (`integrations.read`)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from crm_core.common.pagination import Page, PageParams
from crm_core.db import DbSession
from crm_core.iam.deps import Principal, require
from crm_core.integrations import service
from crm_core.integrations.models import JobStatus
from crm_core.integrations.schemas import ExternalRefRead, SyncJobRead, SystemStatusRead

router = APIRouter(prefix="/integrations", tags=["integrations"])

CanRead = Annotated[Principal, Depends(require("integrations.read"))]


@router.get("/status", response_model=list[SystemStatusRead])
def systems_status(db: DbSession, principal: CanRead) -> list[SystemStatusRead]:
    return service.systems_status(db)


@router.get("/refs/{record_type}/{record_id}", response_model=list[ExternalRefRead])
def record_links(
    record_type: str, record_id: uuid.UUID, db: DbSession, principal: CanRead
) -> list[ExternalRefRead]:
    """A record's links to external systems (empty when it was never queued)."""
    return [
        ExternalRefRead.model_validate(r) for r in service.record_links(db, record_type, record_id)
    ]


@router.get("/outbox", response_model=Page[SyncJobRead])
def list_jobs(
    db: DbSession,
    principal: CanRead,
    params: Annotated[PageParams, Depends()],
    status: JobStatus | None = None,
    system: str | None = None,
    record_type: str | None = None,
    record_id: uuid.UUID | None = None,
) -> Page[SyncJobRead]:
    """The sync queue, newest first."""
    items, total = service.list_jobs(
        db, params, status=status, system=system, record_type=record_type, record_id=record_id
    )
    return Page[SyncJobRead](
        items=[SyncJobRead.model_validate(j) for j in items],
        total=total,
        page=params.page,
        size=params.size,
    )
