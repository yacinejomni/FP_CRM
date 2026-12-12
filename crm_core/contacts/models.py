import uuid
from enum import StrEnum

from sqlalchemy import Enum, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from crm_core.db import Base
from crm_core.mixins import (
    Audited,
    CreatedBy,
    CustomData,
    Owned,
    SoftDelete,
    Timestamped,
    UUIDPrimaryKey,
)
from crm_core.tags.models import Tag, tagged_relationship

# Record type under which custom fields are defined for contacts (see custom_fields).
CONTACT_RECORD_TYPE = "contact"


class ContactKind(StrEnum):
    PERSON = "person"
    COMPANY = "company"


class Contact(UUIDPrimaryKey, Timestamped, SoftDelete, Owned, CreatedBy, CustomData, Audited, Base):
    """A person or a company. Business roles (buyer, seller, tenant, supplier...) are NOT
    stored here: modules add them in their own tables, so the core stays generic.

    Roughly maps to Odoo's `res.partner` (see crm_core/integrations later)."""

    __tablename__ = "contacts"
    __audit_type__ = CONTACT_RECORD_TYPE

    # native_enum=False -> stored as VARCHAR: adding a value later needs no enum migration.
    kind: Mapped[ContactKind] = mapped_column(
        Enum(
            ContactKind,
            native_enum=False,
            length=20,
            values_callable=lambda e: [m.value for m in e],
        ),
        default=ContactKind.PERSON,
    )
    name: Mapped[str] = mapped_column(String(255), index=True)  # display name
    first_name: Mapped[str | None] = mapped_column(String(100))
    last_name: Mapped[str | None] = mapped_column(String(100))
    job_title: Mapped[str | None] = mapped_column(String(150))

    # A person can belong to a company contact.
    company_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("contacts.id", ondelete="SET NULL"), index=True
    )

    email: Mapped[str | None] = mapped_column(String(255), index=True)
    phone: Mapped[str | None] = mapped_column(String(50))
    mobile: Mapped[str | None] = mapped_column(String(50))

    street: Mapped[str | None] = mapped_column(String(255))
    city: Mapped[str | None] = mapped_column(String(100))
    zip_code: Mapped[str | None] = mapped_column(String(20))
    country: Mapped[str | None] = mapped_column(String(100))

    # Read-only; load with selectinload(Contact.tags) in lists (no N+1).
    tags: Mapped[list[Tag]] = tagged_relationship(CONTACT_RECORD_TYPE, "Contact")
