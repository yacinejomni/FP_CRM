import uuid

from sqlalchemy import BigInteger, Index, String, Uuid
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


class Attachment(
    UUIDPrimaryKey, PreciseCreatedAt, Timestamped, SoftDelete, CreatedBy, Audited, Base
):
    """A file on any record type with declared access (an activity included). The bytes are
    in the file storage under `storage_key`; deleting is a soft delete and keeps the file."""

    __tablename__ = "attachments"
    __audit_type__ = "attachment"
    __table_args__ = (Index("ix_attachments_record", "record_type", "record_id", "created_at"),)

    record_type: Mapped[str] = mapped_column(String(50))
    record_id: Mapped[uuid.UUID] = mapped_column(Uuid)  # no FK: any record type
    filename: Mapped[str] = mapped_column(String(255))  # cleaned, no path
    content_type: Mapped[str] = mapped_column(String(127))  # from the extension, not the client
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    storage_key: Mapped[str] = mapped_column(String(255), unique=True)
