import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from crm_core.custom_fields.models import CustomFieldType

KEY_PATTERN = r"^[a-z][a-z0-9_]*$"


class ChoiceOption(BaseModel):
    value: str = Field(min_length=1, max_length=100)  # stored in records
    label: str = Field(min_length=1, max_length=100)  # shown in forms, can be renamed


def _unique_values(options: list[ChoiceOption] | None) -> list[ChoiceOption] | None:
    if options is not None:
        values = [o.value for o in options]
        if len(values) != len(set(values)):
            raise ValueError("Option values must be unique")
    return options


class DefinitionCreate(BaseModel):
    record_type: str = Field(min_length=1, max_length=50)
    key: str = Field(min_length=1, max_length=63, pattern=KEY_PATTERN)
    label: str = Field(min_length=1, max_length=100)
    field_type: CustomFieldType
    required: bool = False
    options: list[ChoiceOption] = []
    is_active: bool = True

    @field_validator("options")
    @classmethod
    def _unique_options(cls, options):
        return _unique_values(options)

    @model_validator(mode="after")
    def _options_match_type(self):
        if self.field_type == CustomFieldType.CHOICE and not self.options:
            raise ValueError("A choice field needs at least one option")
        if self.field_type != CustomFieldType.CHOICE and self.options:
            raise ValueError("Only choice fields have options")
        return self


class DefinitionUpdate(BaseModel):
    """PATCH semantics. `record_type`, `key` and `field_type` cannot change (rejected as
    extra fields): deactivate the field and create a new one instead."""

    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(default=None, min_length=1, max_length=100)
    required: bool | None = None
    options: list[ChoiceOption] | None = None
    is_active: bool | None = None

    @field_validator("options")
    @classmethod
    def _unique_options(cls, options):
        return _unique_values(options)


class DefinitionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    record_type: str
    key: str
    label: str
    field_type: CustomFieldType
    required: bool
    options: list[ChoiceOption]
    position: int
    is_active: bool
    created_at: datetime
    updated_at: datetime


class RecordTypeRead(BaseModel):
    record_type: str
    label: str


class FieldOrder(BaseModel):
    """Every field of the record type (active and inactive), in the new form order."""

    field_ids: list[uuid.UUID] = Field(min_length=1)
