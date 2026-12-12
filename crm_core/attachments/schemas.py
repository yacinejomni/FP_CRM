import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class AttachmentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    record_type: str
    record_id: uuid.UUID
    filename: str
    content_type: str
    size_bytes: int
    sha256: str
    created_by_id: uuid.UUID | None
    created_at: datetime
