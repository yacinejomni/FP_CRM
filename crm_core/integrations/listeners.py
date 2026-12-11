"""Outbox writer: a `before_flush` hook queues a sync job for every change to an Audited
record that a loaded adapter handles, in the same transaction as the change.

A record's pending job is reused ("merged") so many edits before the next sync give one
send. Only `pending` jobs are merged, and the job row is locked (FOR UPDATE) while doing so:
a worker claims jobs with SKIP LOCKED, so it can never claim a job between our merge and our
commit, and if it claimed the job first, the job is no longer pending and we add a new one.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import event, inspect, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from crm_core.db import get_actor
from crm_core.integrations.models import ExternalRef, JobAction, JobStatus, LinkStatus, SyncJob
from crm_core.mixins import Audited, record_type_of
from crm_core.modules import active_sync_adapters

# Bookkeeping columns: changing only these is not worth a sync.
IGNORED_FIELDS = frozenset({"created_at", "updated_at"})


def sync_source(system: str) -> str:
    """Actor source of changes made by the sync worker of `system` (never sent back to it)."""
    return f"sync:{system}"


def _record_id(obj: Audited) -> uuid.UUID:
    mapper = inspect(obj).mapper
    (column,) = mapper.primary_key
    key = mapper.get_property_by_column(column).key
    if getattr(obj, key) is None:  # assigned at INSERT otherwise: needed now
        setattr(obj, key, uuid.uuid4())
    return getattr(obj, key)


def _update_action(obj: Audited) -> JobAction | None:
    """UPDATE, DELETE (soft delete) or None when no column really changed."""
    state = inspect(obj)
    changed = False
    for attr in state.mapper.column_attrs:
        if attr.key in IGNORED_FIELDS:
            continue
        history = state.attrs[attr.key].history
        if history.has_changes() and list(history.added) != list(history.deleted):
            changed = True
    if not changed:
        return None
    if "deleted_at" in state.mapper.column_attrs:
        history = state.attrs["deleted_at"].history
        if history.added and history.added[0] is not None and not any(history.deleted):
            return JobAction.DELETE
    return JobAction.UPDATE


def _queue(
    session: Session,
    system: str,
    record_type: str,
    record_id: uuid.UUID,
    action: JobAction,
    now: datetime,
) -> None:
    if action != JobAction.CREATE:  # a new record has no job yet
        pending = session.scalars(
            select(SyncJob)
            .where(
                SyncJob.system == system,
                SyncJob.record_type == record_type,
                SyncJob.record_id == record_id,
                SyncJob.status == JobStatus.PENDING,
            )
            .order_by(SyncJob.created_at.desc())
            .limit(1)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).first()
        if pending is not None:
            if JobAction.DELETE in (action, pending.action):
                pending.action = action  # create/update + delete -> delete, and back
            return
    session.add(
        SyncJob(
            system=system,
            record_type=record_type,
            record_id=record_id,
            action=action,
            created_at=now,
            next_attempt_at=now,
        )
    )
    if action != JobAction.DELETE:
        # The record shows "pending" before its first sync. ON CONFLICT: the link may
        # already exist, or be created by a concurrent transaction.
        session.connection().execute(
            insert(ExternalRef)
            .values(
                id=uuid.uuid4(),
                system=system,
                record_type=record_type,
                record_id=record_id,
                sync_status=LinkStatus.PENDING,
            )
            .on_conflict_do_nothing(constraint="uq_external_refs_record")
        )


@event.listens_for(Session, "before_flush")
def _queue_sync_jobs(session: Session, flush_context, instances) -> None:
    adapters = active_sync_adapters()
    if not adapters:
        return

    changes: list[tuple[Audited, JobAction]] = []
    for obj in list(session.new):
        if isinstance(obj, Audited):
            changes.append((obj, JobAction.CREATE))
    for obj in list(session.dirty):
        if isinstance(obj, Audited) and session.is_modified(obj):
            action = _update_action(obj)
            if action is not None:
                changes.append((obj, action))
    for obj in list(session.deleted):
        if isinstance(obj, Audited):
            changes.append((obj, JobAction.DELETE))
    if not changes:
        return

    source = get_actor(session).source
    now = datetime.now(UTC)
    with session.no_autoflush:
        for obj, action in changes:
            record_type = record_type_of(type(obj))
            for system, adapter in adapters.items():
                if record_type in adapter.record_types and source != sync_source(system):
                    _queue(session, system, record_type, _record_id(obj), action, now)
