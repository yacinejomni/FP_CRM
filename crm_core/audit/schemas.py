import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from crm_core.audit.models import AuditAction


class ActorRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    full_name: str
    email: str


class AuditEntryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    occurred_at: datetime
    record_type: str
    record_id: uuid.UUID
    action: AuditAction
    # None for changes made by the system or the CLI (see `source`).
    actor_id: uuid.UUID | None
    actor: ActorRead | None = None
    source: str
    changes: dict[str, Any]
