"""Reading the audit log. Writing happens only in listeners.py, inside the flush."""

import uuid
from datetime import datetime

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from crm_core.audit.models import AuditAction, AuditLog
from crm_core.audit.schemas import ActorRead, AuditEntryRead
from crm_core.common.pagination import PageParams, paginate
from crm_core.iam.models import User
from crm_core.mixins import audited_models, record_type_of


def audited_record_types() -> list[str]:
    """Record types of every loaded model using the Audited mixin."""
    return sorted({record_type_of(model) for model in audited_models()})


def _with_actors(db: Session, entries: list[AuditLog]) -> list[AuditEntryRead]:
    actor_ids = {e.actor_id for e in entries if e.actor_id}
    users = (
        {u.id: u for u in db.scalars(select(User).where(User.id.in_(actor_ids)))}
        if actor_ids
        else {}
    )
    result = []
    for entry in entries:
        read = AuditEntryRead.model_validate(entry)
        user = users.get(entry.actor_id)
        read.actor = ActorRead.model_validate(user) if user else None
        result.append(read)
    return result


def _newest_first(stmt: Select) -> Select:
    return stmt.order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())


def list_entries(
    db: Session,
    params: PageParams,
    *,
    record_type: str | None = None,
    record_id: uuid.UUID | None = None,
    actor_id: uuid.UUID | None = None,
    action: AuditAction | None = None,
    source: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> tuple[list[AuditEntryRead], int]:
    stmt = select(AuditLog)
    if record_type:
        stmt = stmt.where(AuditLog.record_type == record_type)
    if record_id:
        stmt = stmt.where(AuditLog.record_id == record_id)
    if actor_id:
        stmt = stmt.where(AuditLog.actor_id == actor_id)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if source:
        stmt = stmt.where(AuditLog.source == source)
    if since:
        stmt = stmt.where(AuditLog.occurred_at >= since)
    if until:
        stmt = stmt.where(AuditLog.occurred_at < until)
    entries, total = paginate(db, _newest_first(stmt), params)
    return _with_actors(db, entries), total


def record_history(
    db: Session, params: PageParams, record_type: str, record_id: uuid.UUID
) -> tuple[list[AuditEntryRead], int]:
    """Entries of one record. Empty (not 404) for unknown records: the audit package does
    not know the feature models, and history outlives deleted records."""
    return list_entries(db, params, record_type=record_type, record_id=record_id)
