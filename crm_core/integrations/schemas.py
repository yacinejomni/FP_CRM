import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from crm_core.integrations.models import JobAction, JobStatus, LinkStatus


class ExternalRefRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    system: str
    record_type: str
    record_id: uuid.UUID
    external_id: str | None
    sync_status: LinkStatus
    last_synced_at: datetime | None
    last_error: str | None


class SyncJobRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    system: str
    record_type: str
    record_id: uuid.UUID
    action: JobAction
    status: JobStatus
    attempts: int
    created_at: datetime
    next_attempt_at: datetime
    claimed_at: datetime | None
    processed_at: datetime | None
    last_error: str | None


class SystemStatusRead(BaseModel):
    system: str
    enabled: bool  # an adapter is loaded (jobs of a disabled system wait, untouched)
    record_types: list[str]
    pending: int
    processing: int
    done: int
    failed: int
    oldest_pending_at: datetime | None
