import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from crm_core.tags.models import DEFAULT_COLOR

TagName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]
Color = Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$", to_lower=True)]


class TagBrief(BaseModel):
    """How tags appear in other records' responses (contacts, deals...)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    color: str


class TagRead(TagBrief):
    created_at: datetime


class TagCreate(BaseModel):
    name: TagName
    color: Color = DEFAULT_COLOR


class TagUpdate(BaseModel):
    name: TagName | None = None
    color: Color | None = None


class RecordTagsSet(BaseModel):
    tag_ids: list[uuid.UUID] = Field(max_length=100)
