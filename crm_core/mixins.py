"""Reusable column sets. Compose them on any model, core or module.

class Property(UUIDPrimaryKey, Timestamped, SoftDelete, Owned, CustomData, Base):
    __tablename__ = "re_properties"
"""

import uuid
from datetime import UTC, datetime
from typing import Any, ClassVar

from sqlalchemy import DateTime, ForeignKey, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, declared_attr, mapped_column

from crm_core.db import Base


class UUIDPrimaryKey:
    # UUIDs (not auto-increment ints) so records can be synced with Odoo or other systems
    # and created offline without id collisions.
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)


def utcnow() -> datetime:
    return datetime.now(UTC)


class Timestamped:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PreciseCreatedAt:
    """`created_at` from the Python clock: Postgres now() is frozen for a whole transaction,
    so rows created together would tie. Put it BEFORE Timestamped in the bases of models
    listed newest first (activities, attachments)."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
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


class Audited:
    """Every create, update and delete of this model is written to `audit_log` in the same
    transaction as the change (session hooks in crm_core/audit). Adding the mixin is all a
    model needs; the audit package never imports it.

    - `__audit_type__`: record type in the log (default: the table name).
    - `__audit_exclude__`: fields whose values are never stored; a change to them is
      recorded as {"redacted": true}. Names containing password/secret/token/api_key are
      always treated this way.
    - `__audit_relationships__`: many-to-many collections to record as added/removed ids.

    Never change audited rows with bulk `update()` / `delete()` statements: they bypass
    the session hooks, so they are refused.
    """

    __audit_type__: ClassVar[str | None] = None
    __audit_exclude__: ClassVar[frozenset[str]] = frozenset()
    __audit_relationships__: ClassVar[tuple[str, ...]] = ()


# Record types of Audited models, shared by the audit log and the sync queue so neither
# has to import the features (or each other).


def record_type_of(cls: type) -> str:
    """Record type of an Audited model: `__audit_type__`, else its table name."""
    return cls.__audit_type__ or cls.__tablename__


def audited_models() -> list[type]:
    """Every loaded model using the Audited mixin."""
    return [m.class_ for m in Base.registry.mappers if issubclass(m.class_, Audited)]


def model_for_record_type(record_type: str) -> type | None:
    return next((m for m in audited_models() if record_type_of(m) == record_type), None)
