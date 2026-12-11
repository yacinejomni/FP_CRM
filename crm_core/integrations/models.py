import uuid
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import DateTime, Enum, Index, Integer, String, Text, UniqueConstraint, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from crm_core.db import Base
from crm_core.mixins import Timestamped, UUIDPrimaryKey

ERROR_MAX_LENGTH = 2000


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _enum(enum: type[StrEnum]) -> Enum:
    return Enum(enum, native_enum=False, length=20, values_callable=lambda e: [m.value for m in e])


class LinkStatus(StrEnum):
    PENDING = "pending"  # queued, never sent yet
    SYNCED = "synced"  # last sync succeeded
    ERROR = "error"  # the sync gave up: see last_error
    DELETED = "deleted"  # deleted in the external system (or never sent before deletion)


class JobAction(StrEnum):
    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"  # soft or hard delete


class JobStatus(StrEnum):
    PENDING = "pending"  # waiting for next_attempt_at
    PROCESSING = "processing"  # claimed by a worker (committed before the adapter call)
    DONE = "done"
    FAILED = "failed"  # gave up: max attempts or a permanent error


class ExternalRef(UUIDPrimaryKey, Timestamped, Base):
    """A core record's id in an external system. One per (system, record): a record can be
    linked to several systems. Written by the sync hook (created) and the worker."""

    __tablename__ = "external_refs"
    __table_args__ = (
        UniqueConstraint("system", "record_type", "record_id", name="uq_external_refs_record"),
        # Two of our records can never point to the same external record.
        UniqueConstraint(
            "system", "record_type", "external_id", name="uq_external_refs_external_id"
        ),
        Index("ix_external_refs_record_type_record_id", "record_type", "record_id"),
    )

    system: Mapped[str] = mapped_column(String(50))
    record_type: Mapped[str] = mapped_column(String(50))
    # No foreign key: links outlive deleted records (the external side may still exist).
    record_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    external_id: Mapped[str | None] = mapped_column(String(255))  # set by the first push
    sync_status: Mapped[LinkStatus] = mapped_column(_enum(LinkStatus), default=LinkStatus.PENDING)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)


class SyncJob(UUIDPrimaryKey, Base):
    """Outbox: "send this record's current state to this system". Written by the flush hook
    in the same transaction as the change, so a committed change always has its job."""

    __tablename__ = "sync_outbox"
    __table_args__ = (
        Index("ix_sync_outbox_due", "status", "next_attempt_at"),
        Index("ix_sync_outbox_record", "system", "record_type", "record_id"),
    )

    system: Mapped[str] = mapped_column(String(50))
    record_type: Mapped[str] = mapped_column(String(50))
    record_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    action: Mapped[JobAction] = mapped_column(_enum(JobAction))  # informative: the worker
    # sends the record's state at processing time (or deletes it if it is gone)
    status: Mapped[JobStatus] = mapped_column(_enum(JobStatus), default=JobStatus.PENDING)
    attempts: Mapped[int] = mapped_column(Integer, default=0)  # counted when claimed
    # Python-side clock (now() is frozen for a whole transaction): jobs are processed
    # oldest first, so a record's jobs keep the order of its changes.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now()
    )
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now()
    )
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
