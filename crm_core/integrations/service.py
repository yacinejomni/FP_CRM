"""Reading sync state. Jobs are written by listeners.py (flush hook) and worker.py."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from crm_core.common.pagination import PageParams, paginate
from crm_core.integrations.models import ExternalRef, JobStatus, SyncJob
from crm_core.integrations.schemas import SystemStatusRead
from crm_core.modules import active_sync_adapters


def systems_status(db: Session) -> list[SystemStatusRead]:
    """One entry per loaded system, plus systems that still have jobs but no adapter."""
    adapters = active_sync_adapters()
    counts: dict[str, dict[str, int]] = {}
    oldest_pending = dict(
        db.execute(
            select(SyncJob.system, func.min(SyncJob.created_at))
            .where(SyncJob.status == JobStatus.PENDING)
            .group_by(SyncJob.system)
        ).all()
    )
    for system, status, count in db.execute(
        select(SyncJob.system, SyncJob.status, func.count()).group_by(
            SyncJob.system, SyncJob.status
        )
    ):
        counts.setdefault(system, {})[status.value] = count

    result = []
    for system in sorted(set(adapters) | set(counts)):
        by_status = counts.get(system, {})
        adapter = adapters.get(system)
        result.append(
            SystemStatusRead(
                system=system,
                enabled=adapter is not None,
                record_types=sorted(adapter.record_types) if adapter else [],
                oldest_pending_at=oldest_pending.get(system),
                **{s.value: by_status.get(s.value, 0) for s in JobStatus},
            )
        )
    return result


def record_links(db: Session, record_type: str, record_id: uuid.UUID) -> list[ExternalRef]:
    stmt = (
        select(ExternalRef)
        .where(ExternalRef.record_type == record_type, ExternalRef.record_id == record_id)
        .order_by(ExternalRef.system)
    )
    return list(db.scalars(stmt))


def list_jobs(
    db: Session,
    params: PageParams,
    *,
    status: JobStatus | None = None,
    system: str | None = None,
    record_type: str | None = None,
    record_id: uuid.UUID | None = None,
) -> tuple[list[SyncJob], int]:
    """Newest first."""
    stmt = select(SyncJob).order_by(SyncJob.created_at.desc(), SyncJob.id.desc())
    if status is not None:
        stmt = stmt.where(SyncJob.status == status)
    if system is not None:
        stmt = stmt.where(SyncJob.system == system)
    if record_type is not None:
        stmt = stmt.where(SyncJob.record_type == record_type)
    if record_id is not None:
        stmt = stmt.where(SyncJob.record_id == record_id)
    return paginate(db, stmt, params)
