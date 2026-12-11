import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import DateTime, Enum, Index, String, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from crm_core.db import Base
from crm_core.mixins import UUIDPrimaryKey


class AuditAction(StrEnum):
    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"  # soft delete (deleted_at set) or hard delete


def _utcnow() -> datetime:
    return datetime.now(UTC)


class AuditLog(UUIDPrimaryKey, Base):
    """One row per audited create/update/delete, written in the same transaction as the
    change. Append-only: no API writes, and the ORM refuses to update or delete rows."""

    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_record", "record_type", "record_id", "occurred_at"),)

    # Python-side clock: now() is frozen for a whole transaction, which would give every
    # change of one request the same timestamp.
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), index=True
    )
    record_type: Mapped[str] = mapped_column(String(50))
    # No foreign keys: the history outlives records, users and disabled modules.
    record_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    action: Mapped[AuditAction] = mapped_column(
        Enum(
            AuditAction,
            native_enum=False,
            length=20,
            values_callable=lambda e: [m.value for m in e],
        )
    )
    actor_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True)
    source: Mapped[str] = mapped_column(String(50))  # api, cli:seed, cli:demo, system...
    # {"field": {"old": ..., "new": ...}}, {"field": {"redacted": true}},
    # {"collection": {"added": [...], "removed": [...]}}; JSON-safe values only.
    changes: Mapped[dict[str, Any]] = mapped_column(JSONB)
