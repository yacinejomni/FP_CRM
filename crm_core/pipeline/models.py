import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Numeric,
    String,
    false,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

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

# Record type under which custom fields are defined for deals (see custom_fields).
DEAL_RECORD_TYPE = "deal"


class DealStatus(StrEnum):
    OPEN = "open"
    WON = "won"
    LOST = "lost"


class Pipeline(UUIDPrimaryKey, Timestamped, SoftDelete, Audited, Base):
    """A sales process: an ordered list of stages. Exactly one pipeline is the default
    (used when a deal is created without a pipeline)."""

    __tablename__ = "pipelines"
    __audit_type__ = "pipeline"
    __table_args__ = (
        # At most one live default pipeline, enforced by the DB (partial unique index).
        Index(
            "uq_pipelines_is_default",
            "is_default",
            unique=True,
            postgresql_where=text("is_default AND deleted_at IS NULL"),
        ),
    )

    name: Mapped[str] = mapped_column(String(100))
    is_default: Mapped[bool] = mapped_column(default=False, server_default=false())

    # Live stages only, in board order. Read-only: stages are managed by the service.
    stages: Mapped[list["Stage"]] = relationship(
        primaryjoin="and_(Stage.pipeline_id == Pipeline.id, Stage.deleted_at.is_(None))",
        order_by="Stage.position",
        lazy="selectin",
        viewonly=True,
    )


class Stage(UUIDPrimaryKey, Timestamped, SoftDelete, Audited, Base):
    """A column of a pipeline. `is_won` / `is_lost` stages close the deals they contain."""

    __tablename__ = "pipeline_stages"
    __audit_type__ = "pipeline_stage"
    __table_args__ = (
        CheckConstraint("probability BETWEEN 0 AND 100", name="probability_range"),
        CheckConstraint("NOT (is_won AND is_lost)", name="not_won_and_lost"),
    )

    pipeline_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("pipelines.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(100))
    # Board order inside the pipeline (0 = first). Kept dense by the service.
    position: Mapped[int] = mapped_column(default=0)
    # Win probability in percent, for weighted forecasts.
    probability: Mapped[int] = mapped_column(default=0, server_default="0")
    is_won: Mapped[bool] = mapped_column(default=False, server_default=false())
    is_lost: Mapped[bool] = mapped_column(default=False, server_default=false())


class Deal(UUIDPrimaryKey, Timestamped, SoftDelete, Owned, CreatedBy, CustomData, Audited, Base):
    """An opportunity moving through a pipeline. Business details (property, budget...)
    belong to module tables or `custom_data`, never here.

    Roughly maps to Odoo's `crm.lead` (type opportunity)."""

    __tablename__ = "deals"
    __audit_type__ = DEAL_RECORD_TYPE
    __table_args__ = (CheckConstraint("value >= 0", name="value_not_negative"),)

    title: Mapped[str] = mapped_column(String(255), index=True)
    value: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3))  # ISO 4217, upper case

    contact_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("contacts.id", ondelete="SET NULL"), index=True
    )
    # Denormalised from the stage (always kept equal to stage.pipeline_id) for cheap filters.
    pipeline_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("pipelines.id", ondelete="RESTRICT"), index=True
    )
    stage_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("pipeline_stages.id", ondelete="RESTRICT"), index=True
    )

    # Derived from the stage flags by the service; stored so lists and reports can filter.
    status: Mapped[DealStatus] = mapped_column(
        Enum(
            DealStatus,
            native_enum=False,
            length=20,
            values_callable=lambda e: [m.value for m in e],
        ),
        default=DealStatus.OPEN,
        index=True,
    )
    # Only set while the deal is lost.
    lost_reason: Mapped[str | None] = mapped_column(String(255))
    expected_close_date: Mapped[date | None] = mapped_column(Date)
    # When the deal became won/lost; cleared when it reopens.
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Read-only; load with selectinload(Deal.tags) in lists (no N+1).
    tags: Mapped[list[Tag]] = tagged_relationship(DEAL_RECORD_TYPE, "Deal")


def _utcnow() -> datetime:
    return datetime.now(UTC)


class DealStageHistory(UUIDPrimaryKey, Base):
    """One row per stage a deal entered (from_stage_id is NULL for the creation).
    Not Audited: it is itself a history, and the deal's own audit entry covers the move."""

    __tablename__ = "deal_stage_history"

    deal_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("deals.id", ondelete="CASCADE"), index=True
    )
    from_stage_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("pipeline_stages.id", ondelete="SET NULL")
    )
    to_stage_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("pipeline_stages.id", ondelete="RESTRICT")
    )
    changed_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    # Python-side default: now() is frozen for a whole transaction, which would give every
    # move of one transaction the same timestamp.
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now()
    )
