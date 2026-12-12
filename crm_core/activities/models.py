import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from crm_core.db import Base
from crm_core.mixins import (
    Audited,
    CreatedBy,
    PreciseCreatedAt,
    SoftDelete,
    Timestamped,
    UUIDPrimaryKey,
)

# Record type of activities themselves (attachments can be put on an activity).
ACTIVITY_RECORD_TYPE = "activity"


class ActivityType(StrEnum):
    NOTE = "note"
    TASK = "task"
    CALL = "call"
    MEETING = "meeting"


class CallDirection(StrEnum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"


class CallOutcome(StrEnum):
    CONNECTED = "connected"
    NO_ANSWER = "no_answer"
    BUSY = "busy"
    VOICEMAIL = "voicemail"
    WRONG_NUMBER = "wrong_number"


def _enum(enum: type[StrEnum]) -> Enum:
    return Enum(enum, native_enum=False, length=20, values_callable=lambda e: [m.value for m in e])


class Activity(UUIDPrimaryKey, PreciseCreatedAt, Timestamped, SoftDelete, CreatedBy, Audited, Base):
    """A note, task, call or meeting, optionally linked to any record type with declared
    access (crm_core/records.py). One table: type-specific columns are NULL for other types
    (the service refuses them)."""

    __tablename__ = "activities"
    __audit_type__ = ACTIVITY_RECORD_TYPE
    __table_args__ = (
        CheckConstraint("(record_type IS NULL) = (record_id IS NULL)", name="record_pair"),
        Index("ix_activities_record", "record_type", "record_id", "created_at"),
        Index("ix_activities_assignee_open", "assignee_id", "done_at", "due_at"),
    )

    type: Mapped[ActivityType] = mapped_column(_enum(ActivityType))
    subject: Mapped[str] = mapped_column(String(255), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    # Linked record (optional for tasks). No FK: any record type.
    record_type: Mapped[str | None] = mapped_column(String(50))
    record_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    assignee_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    # Tasks and meetings.
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Calls.
    call_direction: Mapped[CallDirection | None] = mapped_column(_enum(CallDirection))
    call_outcome: Mapped[CallOutcome | None] = mapped_column(_enum(CallOutcome))
    call_duration_seconds: Mapped[int | None] = mapped_column(Integer)
