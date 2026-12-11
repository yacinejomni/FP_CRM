from enum import StrEnum
from typing import Any

from sqlalchemy import Enum, String, UniqueConstraint, false, true
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from crm_core.db import Base
from crm_core.mixins import Audited, SoftDelete, Timestamped, UUIDPrimaryKey


class CustomFieldType(StrEnum):
    TEXT = "text"
    NUMBER = "number"
    BOOLEAN = "boolean"
    DATE = "date"
    CHOICE = "choice"


class CustomFieldDefinition(UUIDPrimaryKey, Timestamped, SoftDelete, Audited, Base):
    """An admin-defined field of a record type (contact, deal, ...). Values live in the
    record's `custom_data` JSONB under `key`; this row only describes and validates them.

    Record types are declared by the modules that own them (`CRMModule.record_types`)."""

    __tablename__ = "custom_field_definitions"
    __audit_type__ = "custom_field"
    __table_args__ = (
        # Covers deleted rows too: a key is never reused, so values stored under it are
        # never reinterpreted by a new field of another type.
        UniqueConstraint("record_type", "key", name="uq_custom_field_definitions_record_type_key"),
    )

    # No separate index: the (record_type, key) unique constraint already serves lookups.
    record_type: Mapped[str] = mapped_column(String(50))
    key: Mapped[str] = mapped_column(String(63))
    label: Mapped[str] = mapped_column(String(100))
    # Immutable after creation: change a type by creating a new field.
    field_type: Mapped[CustomFieldType] = mapped_column(
        Enum(
            CustomFieldType,
            native_enum=False,
            length=20,
            values_callable=lambda e: [m.value for m in e],
        )
    )
    required: Mapped[bool] = mapped_column(default=False, server_default=false())
    # Choice fields only: [{"value": "villa", "label": "Villa"}, ...]. Records store `value`.
    options: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    # Form order inside the record type (0 = first). Kept dense by the service.
    position: Mapped[int] = mapped_column(default=0)
    is_active: Mapped[bool] = mapped_column(default=True, server_default=true())
