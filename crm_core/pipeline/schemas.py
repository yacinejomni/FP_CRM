import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from crm_core.pipeline.models import DealStatus
from crm_core.tags.schemas import TagBrief

# --- stages ------------------------------------------------------------------------------


class StageFields(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    probability: int = Field(default=0, ge=0, le=100)
    is_won: bool = False
    is_lost: bool = False

    @model_validator(mode="after")
    def _won_or_lost(self):
        if self.is_won and self.is_lost:
            raise ValueError("A stage cannot be both won and lost")
        return self


class StageCreate(StageFields):
    pass


class StageUpdate(BaseModel):
    """PATCH semantics: only fields sent are changed."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    probability: int | None = Field(default=None, ge=0, le=100)
    is_won: bool | None = None
    is_lost: bool | None = None


class StageRead(StageFields):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    pipeline_id: uuid.UUID
    position: int


class StageOrder(BaseModel):
    """Every live stage of the pipeline, in the new board order."""

    stage_ids: list[uuid.UUID] = Field(min_length=1)


# --- pipelines ---------------------------------------------------------------------------


class PipelineCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    # True makes this the default pipeline (the previous default loses the flag).
    is_default: bool = False
    # A pipeline always has at least one stage; listed in board order.
    stages: list[StageCreate] = Field(min_length=1)


class PipelineUpdate(BaseModel):
    """PATCH semantics. Stages have their own endpoints."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    # Only `true` is accepted: to change the default, make another pipeline the default.
    is_default: bool | None = None


class PipelineRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    is_default: bool
    stages: list[StageRead]
    created_at: datetime
    updated_at: datetime


# --- deals -------------------------------------------------------------------------------

CURRENCY_PATTERN = r"^[A-Za-z]{3}$"


class DealFields(BaseModel):
    value: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    contact_id: uuid.UUID | None = None
    expected_close_date: date | None = None
    # Validated against the "deal" custom field definitions.
    custom_data: dict[str, Any] = {}

    @field_validator("value")
    @classmethod
    def _two_decimals(cls, value: Decimal | None) -> Decimal | None:
        # Same representation before and after a DB round trip: "1000.00", never "1000".
        return None if value is None else value.quantize(Decimal("0.01"))


class DealCreate(DealFields):
    title: str = Field(min_length=1, max_length=255)
    # ISO 4217. Defaults to the DEFAULT_CURRENCY setting.
    currency: str | None = Field(default=None, pattern=CURRENCY_PATTERN)
    # Both optional: default pipeline, then its first stage.
    pipeline_id: uuid.UUID | None = None
    stage_id: uuid.UUID | None = None
    # Assigning to someone else requires `deals.assign`. Defaults to the current user.
    owner_id: uuid.UUID | None = None

    @field_validator("currency")
    @classmethod
    def _upper(cls, value: str | None) -> str | None:
        return value.upper() if value else value


class DealUpdate(DealFields):
    """PATCH semantics. `custom_data` is merged: keys sent are set, keys left out are kept,
    `null` removes a value. The stage (and so the status) only changes through
    `POST /deals/{id}/move`, so history and events are never skipped: unknown fields such
    as `stage_id` are rejected instead of silently ignored."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=255)
    currency: str | None = Field(default=None, pattern=CURRENCY_PATTERN)
    owner_id: uuid.UUID | None = None
    custom_data: dict[str, Any] | None = None

    @field_validator("currency")
    @classmethod
    def _upper(cls, value: str | None) -> str | None:
        return value.upper() if value else value


class DealMove(BaseModel):
    stage_id: uuid.UUID
    # Only allowed when the target stage is a lost stage.
    lost_reason: str | None = Field(default=None, min_length=1, max_length=255)


class DealRead(DealFields):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    currency: str
    pipeline_id: uuid.UUID
    stage_id: uuid.UUID
    status: DealStatus
    lost_reason: str | None
    closed_at: datetime | None
    owner_id: uuid.UUID | None
    created_by_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
    tags: list[TagBrief] = []


class DealHistoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    deal_id: uuid.UUID
    from_stage_id: uuid.UUID | None
    to_stage_id: uuid.UUID
    changed_by_id: uuid.UUID | None
    changed_at: datetime


# --- kanban ------------------------------------------------------------------------------


class KanbanColumn(BaseModel):
    stage: StageRead
    # Over every matching deal of the stage, not only the `deals` returned.
    count: int
    # Sum of deal values per currency, e.g. {"TND": "150000.00"}.
    totals: dict[str, Decimal]
    deals: list[DealRead]


class KanbanRead(BaseModel):
    pipeline_id: uuid.UUID
    columns: list[KanbanColumn]
