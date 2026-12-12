import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator

from crm_core.contacts.models import ContactKind
from crm_core.tags.schemas import TagBrief


class ContactFields(BaseModel):
    first_name: str | None = Field(default=None, max_length=100)
    last_name: str | None = Field(default=None, max_length=100)
    job_title: str | None = Field(default=None, max_length=150)
    company_id: uuid.UUID | None = None
    email: EmailStr | None = None
    phone: str | None = Field(default=None, max_length=50)
    mobile: str | None = Field(default=None, max_length=50)
    street: str | None = Field(default=None, max_length=255)
    city: str | None = Field(default=None, max_length=100)
    zip_code: str | None = Field(default=None, max_length=20)
    country: str | None = Field(default=None, max_length=100)
    # Validated against the "contact" custom field definitions.
    custom_data: dict[str, Any] = {}


class ContactCreate(ContactFields):
    kind: ContactKind = ContactKind.PERSON
    # Optional for a person: built from first/last name when omitted.
    name: str | None = Field(default=None, min_length=1, max_length=255)
    # Assigning to someone else requires `contacts.assign`. Defaults to the current user.
    owner_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _fill_name(self):
        if not self.name:
            full = " ".join(p for p in (self.first_name, self.last_name) if p).strip()
            if not full:
                raise ValueError("`name` is required (or first_name/last_name for a person)")
            self.name = full
        return self


class ContactUpdate(ContactFields):
    """PATCH semantics: only fields sent are changed. `custom_data` is merged: keys sent
    are set, keys left out are kept, `null` removes a value."""

    kind: ContactKind | None = None
    name: str | None = Field(default=None, min_length=1, max_length=255)
    owner_id: uuid.UUID | None = None
    custom_data: dict[str, Any] | None = None


class ContactRead(ContactFields):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: ContactKind
    name: str
    owner_id: uuid.UUID | None
    created_by_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
    tags: list[TagBrief] = []
