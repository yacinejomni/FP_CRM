"""Reusable column sets. Compose them on any model, core or module.

class Property(UUIDPrimaryKey, Timestamped, SoftDelete, Owned, CustomData, Base):
    __tablename__ = "re_properties"
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, declared_attr, mapped_column


class UUIDPrimaryKey:
    # UUIDs (not auto-increment ints) so records can be synced with Odoo or other systems
    # and created offline without id collisions.
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)


class Timestamped:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class SoftDelete:
    """Rows are never physically deleted by the API: CRMs need history."""

    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)

    def soft_delete(self) -> None:
        self.deleted_at = datetime.now(UTC)


class Owned:
    """The user responsible for the record (the agent / salesperson).

    Used by record-level scoping: users without `<resource>.view_all` only see their own.
    """

    @declared_attr
    def owner_id(cls) -> Mapped[uuid.UUID | None]:
        return mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)


class CreatedBy:
    @declared_attr
    def created_by_id(cls) -> Mapped[uuid.UUID | None]:
        return mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class CustomData:
    """Client-specific extra fields without a migration (validated later by custom_fields)."""

    custom_data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
