import uuid
from datetime import datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from crm_core.activities.models import ActivityType, CallDirection, CallOutcome

# Type-specific rules (which fields each type accepts, required subject/body/record) are
# checked in service.py, for create and update alike.


class ActivityCreate(BaseModel):
    type: ActivityType
    subject: str = Field(default="", max_length=255)
    body: str = Field(default="", max_length=50_000)
    record_type: str | None = Field(default=None, max_length=50)
    record_id: uuid.UUID | None = None
    assignee_id: uuid.UUID | None = None  # tasks/meetings: defaults to you
    due_at: AwareDatetime | None = None
    call_direction: CallDirection | None = None
    call_outcome: CallOutcome | None = None
    call_duration_seconds: int | None = Field(default=None, ge=0, le=7 * 24 * 3600)


class ActivityUpdate(BaseModel):
    """PATCH. The type and the linked record never change (extra fields are refused);
    done_at changes only through /complete and /reopen."""

    model_config = ConfigDict(extra="forbid")

    subject: str | None = Field(default=None, max_length=255)
    body: str | None = Field(default=None, max_length=50_000)
    assignee_id: uuid.UUID | None = None
    due_at: AwareDatetime | None = None
    call_direction: CallDirection | None = None
    call_outcome: CallOutcome | None = None
    call_duration_seconds: int | None = Field(default=None, ge=0, le=7 * 24 * 3600)


class ActivityRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    type: ActivityType
    subject: str
    body: str
    record_type: str | None
    record_id: uuid.UUID | None
    assignee_id: uuid.UUID | None
    due_at: datetime | None
    done_at: datetime | None
    call_direction: CallDirection | None
    call_outcome: CallOutcome | None
    call_duration_seconds: int | None
    created_by_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class MyTasksRead(BaseModel):
    """Open tasks assigned to you, earliest due first in each group."""

    timezone: str
    overdue: list[ActivityRead]  # due before now
    today: list[ActivityRead]  # due between now and the end of today (in `timezone`)
    upcoming: list[ActivityRead]  # due after today
    no_due_date: list[ActivityRead]
