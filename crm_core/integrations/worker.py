"""Sync worker: sends queued jobs to their external system (`python -m crm_core.cli sync`).

For each job, oldest first:
1. claim it: status `processing`, attempts + 1, COMMIT (rows taken with SKIP LOCKED, so two
   workers never take the same job, and a change made meanwhile gets a new pending job);
2. call the adapter with the record's current state, outside that transaction;
3. on success store the external id and mark the job done; on failure schedule a retry
   (exponential delay) or, after the last attempt or a PermanentSyncError, mark it failed
   and emit `integration.sync_failed`.
A job left `processing` longer than the claim timeout (worker crash) is claimed again.
"""

import logging
import uuid
from collections.abc import Callable, Collection, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import Select, and_, or_, select
from sqlalchemy.orm import Session

from crm_core.config import Settings
from crm_core.db import get_actor, set_actor
from crm_core.events import bus
from crm_core.integrations.adapters import (
    PermanentSyncError,
    SyncAdapter,
    SyncContext,
    SyncError,
)
from crm_core.integrations.listeners import sync_source
from crm_core.integrations.models import (
    ERROR_MAX_LENGTH,
    ExternalRef,
    JobStatus,
    LinkStatus,
    SyncJob,
)
from crm_core.mixins import model_for_record_type
from crm_core.modules import active_sync_adapters

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], AbstractContextManager[Session]]


@dataclass
class SyncSummary:
    done: int = 0
    retried: int = 0
    failed: int = 0

    @property
    def total(self) -> int:
        return self.done + self.retried + self.failed

    def __str__(self) -> str:
        return f"{self.done} done, {self.retried} to retry, {self.failed} failed"


def build_adapters(settings: Settings, system: str | None = None) -> dict[str, SyncAdapter]:
    """Create the adapters of the loaded modules (optionally only one system)."""
    return {
        name: factory(settings)
        for name, factory in active_sync_adapters().items()
        if system is None or name == system
    }


def due_jobs(now: datetime, settings: Settings, systems: Collection[str]) -> Select:
    """Jobs a worker may take now, oldest first, locked (SKIP LOCKED)."""
    stale = now - timedelta(seconds=settings.sync_claim_timeout_seconds)
    return (
        select(SyncJob)
        .where(
            SyncJob.system.in_(list(systems)),
            or_(
                and_(SyncJob.status == JobStatus.PENDING, SyncJob.next_attempt_at <= now),
                and_(SyncJob.status == JobStatus.PROCESSING, SyncJob.claimed_at < stale),
            ),
        )
        .order_by(SyncJob.created_at, SyncJob.id)
        .limit(1)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )


def claim_next(
    db: Session, now: datetime, settings: Settings, systems: Collection[str]
) -> SyncJob | None:
    job = db.scalars(due_jobs(now, settings, systems)).first()
    if job is None:
        db.rollback()
        return None
    job.status = JobStatus.PROCESSING
    job.claimed_at = now
    job.attempts += 1
    db.commit()  # before calling the adapter: new changes now get a new pending job
    return job


def _link(db: Session, job: SyncJob) -> ExternalRef | None:
    return db.scalar(
        select(ExternalRef).where(
            ExternalRef.system == job.system,
            ExternalRef.record_type == job.record_type,
            ExternalRef.record_id == job.record_id,
        )
    )


def _send(db: Session, job: SyncJob, adapter: SyncAdapter, now: datetime) -> None:
    model = model_for_record_type(job.record_type)
    if model is None:
        raise PermanentSyncError(f"Unknown record type '{job.record_type}'")
    record = db.get(model, job.record_id)
    live = record is not None and getattr(record, "deleted_at", None) is None
    link = _link(db, job)

    if live:
        if link is None:
            link = ExternalRef(
                system=job.system, record_type=job.record_type, record_id=job.record_id
            )
            db.add(link)
            db.flush()
        ctx = SyncContext(db, job.system, job.record_type, job.record_id, link.id, link.external_id)
        external_id = adapter.push(ctx, record)
        if not external_id:
            raise PermanentSyncError("The adapter returned no external id")
        link.external_id = str(external_id)
        link.sync_status = LinkStatus.SYNCED
    elif link is not None:  # deleted: remove it there too, if it was ever sent
        if link.external_id is not None and link.sync_status != LinkStatus.DELETED:
            ctx = SyncContext(
                db, job.system, job.record_type, job.record_id, link.id, link.external_id
            )
            adapter.delete(ctx)
        link.sync_status = LinkStatus.DELETED
    if link is not None:
        link.last_synced_at = now
        link.last_error = None


def _record_failure(
    db: Session, job_id: uuid.UUID, error: str, permanent: bool, settings: Settings, now: datetime
) -> str:
    job = db.get(SyncJob, job_id)
    assert job is not None
    job.last_error = error[:ERROR_MAX_LENGTH]
    if not permanent and job.attempts < settings.sync_max_attempts:
        delay = settings.sync_retry_base_seconds * 2 ** (job.attempts - 1)
        job.status = JobStatus.PENDING
        job.next_attempt_at = now + timedelta(seconds=min(delay, settings.sync_retry_max_seconds))
        db.commit()
        return "retried"

    job.status = JobStatus.FAILED
    job.processed_at = now
    link = _link(db, job)
    if link is not None:
        link.sync_status = LinkStatus.ERROR
        link.last_error = job.last_error
    db.commit()
    bus.emit(
        "integration.sync_failed",
        job_id=job.id,
        system=job.system,
        record_type=job.record_type,
        record_id=job.record_id,
        error=job.last_error,
    )
    return "failed"


def process_job(
    db: Session, job: SyncJob, adapter: SyncAdapter, settings: Settings, now: datetime
) -> str:
    """Send one claimed job. Returns "done", "retried" or "failed"."""
    job_id = job.id
    if job.attempts > settings.sync_max_attempts:  # claimed again after a worker crash
        return _record_failure(
            db, job_id, "Gave up: the worker stopped while processing it", True, settings, now
        )
    previous = get_actor(db)
    # Changes the adapter makes (e.g. fields it brings back) are never sent back to it.
    set_actor(db, None, sync_source(job.system))
    try:
        _send(db, job, adapter, now)
        job.status = JobStatus.DONE
        job.processed_at = now
        job.last_error = None
        db.commit()
        return "done"
    except Exception as exc:
        db.rollback()
        error = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, SyncError):
            logger.warning(
                "Sync %s %s -> %s: %s", job.record_type, job.record_id, job.system, error
            )
        else:
            logger.exception("Sync %s %s -> %s failed", job.record_type, job.record_id, job.system)
        return _record_failure(
            db, job_id, error, isinstance(exc, PermanentSyncError), settings, now
        )
    finally:
        set_actor(db, previous.user_id, previous.source)


def run_once(
    session_factory: SessionFactory,
    adapters: Mapping[str, SyncAdapter],
    settings: Settings,
    *,
    now: datetime | None = None,
    limit: int = 100,
) -> SyncSummary:
    """Process up to `limit` due jobs of the given systems, one transaction each."""
    summary = SyncSummary()
    for _ in range(limit):
        current = now or datetime.now(UTC)
        with session_factory() as db:
            job = claim_next(db, current, settings, adapters.keys())
            if job is None:
                break
            outcome = process_job(db, job, adapters[job.system], settings, current)
        setattr(summary, outcome, getattr(summary, outcome) + 1)
    return summary
