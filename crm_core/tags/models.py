import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from crm_core.db import Base
from crm_core.mixins import Audited, Timestamped, UUIDPrimaryKey

DEFAULT_COLOR = "#64748b"


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Tag(UUIDPrimaryKey, Timestamped, Audited, Base):
    """A label that can be put on any record type with declared access (records.py)."""

    __tablename__ = "tags"
    __audit_type__ = "tag"

    name: Mapped[str] = mapped_column(String(50))  # unique ignoring case: see index below
    color: Mapped[str] = mapped_column(String(7), default=DEFAULT_COLOR)  # "#RRGGBB"


# Declared on the model (not only in the migration) so `alembic check` compares it.
Index("uq_tags_name_lower", func.lower(Tag.name), unique=True)


class Tagging(UUIDPrimaryKey, Base):
    """A tag on a record. Not audited (labels, high volume): who and when are kept here, and
    `record.tagged` / `record.untagged` events are emitted."""

    __tablename__ = "taggings"
    __table_args__ = (
        UniqueConstraint("tag_id", "record_type", "record_id", name="uq_taggings_tag_record"),
        Index("ix_taggings_record_type_record_id", "record_type", "record_id"),
    )

    # Deleting a tag removes it from every record (database cascade).
    tag_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tags.id", ondelete="CASCADE"))
    record_type: Mapped[str] = mapped_column(String(50))
    record_id: Mapped[uuid.UUID] = mapped_column(Uuid)  # no FK: any record type
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now()
    )


def tagged_relationship(record_type: str, model_name: str):
    """Read-only `tags` collection for a taggable model, loaded with selectinload:

    class Contact(...):
        tags: Mapped[list[Tag]] = tagged_relationship("contact", "Contact")
    """
    return relationship(
        Tag,
        secondary="taggings",
        primaryjoin=(
            f"and_({model_name}.id == foreign(Tagging.record_id), "
            f"Tagging.record_type == '{record_type}')"
        ),
        secondaryjoin="Tag.id == foreign(Tagging.tag_id)",
        order_by=func.lower(Tag.name),
        viewonly=True,
    )
