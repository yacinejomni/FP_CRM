"""Pipelines, stages and deals. Business rules live here (see crm_core/contacts/service.py).

Invariants kept by this module:
- exactly one live pipeline is the default (once seeded), and every pipeline has >= 1 stage;
- a deal's `status`, `closed_at` and `lost_reason` always follow its stage's won/lost flags;
- every stage a deal enters is recorded in `deal_stage_history`.
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import Select, false, func, select
from sqlalchemy.orm import Session, selectinload

from crm_core.common.pagination import PageParams, paginate
from crm_core.config import get_settings
from crm_core.contacts import service as contacts_service
from crm_core.custom_fields.service import clean_custom_data
from crm_core.events import bus
from crm_core.iam.deps import Principal, scope_to_owner
from crm_core.iam.models import User
from crm_core.pipeline.models import (
    DEAL_RECORD_TYPE,
    Deal,
    DealStageHistory,
    DealStatus,
    Pipeline,
    Stage,
)
from crm_core.pipeline.schemas import (
    DealCreate,
    DealMove,
    DealUpdate,
    PipelineCreate,
    PipelineUpdate,
    StageCreate,
    StageUpdate,
)
from crm_core.tags.service import filter_by_tags


class PipelineError(ValueError):
    pass


class PipelineNotFound(LookupError):
    pass


class StageNotFound(LookupError):
    pass


class DealNotFound(LookupError):
    pass


class DealForbidden(PermissionError):
    pass


DEFAULT_PIPELINE_NAME = "Sales"
DEFAULT_STAGES: tuple[StageCreate, ...] = (
    StageCreate(name="New", probability=10),
    StageCreate(name="Qualified", probability=25),
    StageCreate(name="Proposal", probability=50),
    StageCreate(name="Negotiation", probability=75),
    StageCreate(name="Won", probability=100, is_won=True),
    StageCreate(name="Lost", probability=0, is_lost=True),
)


def _now() -> datetime:
    return datetime.now(UTC)


# --- pipelines ---------------------------------------------------------------------------


def _live_pipelines() -> Select:
    return select(Pipeline).where(Pipeline.deleted_at.is_(None))


def list_pipelines(db: Session) -> list[Pipeline]:
    return list(db.scalars(_live_pipelines().order_by(Pipeline.is_default.desc(), Pipeline.name)))


def get_pipeline(db: Session, pipeline_id: uuid.UUID) -> Pipeline:
    pipeline = db.scalar(_live_pipelines().where(Pipeline.id == pipeline_id))
    if pipeline is None:
        raise PipelineNotFound(pipeline_id)
    return pipeline


def _clear_default(db: Session) -> None:
    # Attribute changes, not a bulk UPDATE: bulk statements bypass the audit log.
    for pipeline in db.scalars(_live_pipelines().where(Pipeline.is_default.is_(True))):
        pipeline.is_default = False
    db.flush()  # before the new default is written, or the partial unique index rejects it


def _new_pipeline(db: Session, name: str, is_default: bool, stages) -> Pipeline:
    if is_default:
        _clear_default(db)
    pipeline = Pipeline(name=name, is_default=is_default)
    db.add(pipeline)
    db.flush()
    for position, stage in enumerate(stages):
        db.add(Stage(pipeline_id=pipeline.id, position=position, **stage.model_dump()))
    db.flush()
    db.expire(pipeline, ["stages"])
    return pipeline


def create_pipeline(db: Session, principal: Principal, data: PipelineCreate) -> Pipeline:
    pipeline = _new_pipeline(db, data.name, data.is_default, data.stages)
    db.commit()
    bus.emit("pipeline.created", id=pipeline.id, by=principal.id)
    return pipeline


def update_pipeline(
    db: Session, principal: Principal, pipeline_id: uuid.UUID, data: PipelineUpdate
) -> Pipeline:
    pipeline = get_pipeline(db, pipeline_id)
    changes = data.model_dump(exclude_unset=True)
    if "name" in changes and not changes["name"]:
        raise PipelineError("name cannot be empty")
    if "is_default" in changes:
        if not changes.pop("is_default"):
            raise PipelineError(
                "A default pipeline is required: make another pipeline the default instead"
            )
        if not pipeline.is_default:
            _clear_default(db)
            pipeline.is_default = True
    for field, value in changes.items():
        setattr(pipeline, field, value)
    db.commit()
    bus.emit(
        "pipeline.updated", id=pipeline.id, by=principal.id, fields=sorted(data.model_fields_set)
    )
    return pipeline


def _count_live_deals(db: Session, *conditions) -> int:
    stmt = select(func.count()).select_from(Deal).where(Deal.deleted_at.is_(None), *conditions)
    return db.scalar(stmt) or 0


def delete_pipeline(db: Session, principal: Principal, pipeline_id: uuid.UUID) -> None:
    pipeline = get_pipeline(db, pipeline_id)
    if pipeline.is_default:
        raise PipelineError("The default pipeline cannot be deleted")
    if _count_live_deals(db, Deal.pipeline_id == pipeline.id):
        raise PipelineError("The pipeline still has deals: move or delete them first")
    for stage in pipeline.stages:
        stage.soft_delete()
    pipeline.soft_delete()
    db.commit()
    bus.emit("pipeline.deleted", id=pipeline.id, by=principal.id)


def ensure_default_pipeline(db: Session) -> None:
    """`on_seed` hook: create the default pipeline on an empty database. Never touches
    existing pipelines, so an admin's renames and changes survive every seed."""
    if db.scalar(_live_pipelines().limit(1)) is not None:
        return
    _new_pipeline(db, DEFAULT_PIPELINE_NAME, True, DEFAULT_STAGES)
    db.commit()


# --- stages ------------------------------------------------------------------------------


def _get_stage(db: Session, pipeline: Pipeline, stage_id: uuid.UUID) -> Stage:
    stage = db.scalar(
        select(Stage).where(
            Stage.id == stage_id, Stage.pipeline_id == pipeline.id, Stage.deleted_at.is_(None)
        )
    )
    if stage is None:
        raise StageNotFound(stage_id)
    return stage


def _status_for(stage: Stage) -> DealStatus:
    if stage.is_won:
        return DealStatus.WON
    if stage.is_lost:
        return DealStatus.LOST
    return DealStatus.OPEN


def apply_stage_status(deal: Deal, stage: Stage) -> bool:
    """Make the deal's status, closed_at and lost_reason follow the stage flags.
    Returns True if the status changed."""
    new_status = _status_for(stage)
    changed = new_status != deal.status
    if new_status == DealStatus.OPEN:
        deal.closed_at = None
    elif changed or deal.closed_at is None:
        deal.closed_at = _now()  # closed now (moving between two lost stages keeps the date)
    if new_status != DealStatus.LOST:
        deal.lost_reason = None
    deal.status = new_status
    return changed


def add_stage(
    db: Session, principal: Principal, pipeline_id: uuid.UUID, data: StageCreate
) -> Stage:
    pipeline = get_pipeline(db, pipeline_id)
    position = len(pipeline.stages)
    stage = Stage(pipeline_id=pipeline.id, position=position, **data.model_dump())
    db.add(stage)
    db.commit()
    db.expire(pipeline, ["stages"])
    bus.emit("stage.created", id=stage.id, pipeline_id=pipeline.id, by=principal.id)
    return stage


def update_stage(
    db: Session,
    principal: Principal,
    pipeline_id: uuid.UUID,
    stage_id: uuid.UUID,
    data: StageUpdate,
) -> Stage:
    pipeline = get_pipeline(db, pipeline_id)
    stage = _get_stage(db, pipeline, stage_id)
    changes = data.model_dump(exclude_unset=True)
    for required in ("name", "probability", "is_won", "is_lost"):
        if required in changes and changes[required] is None:
            raise PipelineError(f"{required} cannot be empty")
    if changes.get("is_won", stage.is_won) and changes.get("is_lost", stage.is_lost):
        raise PipelineError("A stage cannot be both won and lost")
    flags_changed = any(
        changes.get(flag, getattr(stage, flag)) != getattr(stage, flag)
        for flag in ("is_won", "is_lost")
    )
    for field, value in changes.items():
        setattr(stage, field, value)

    # Deals of every owner follow the stage: status, closed_at and lost_reason.
    updated_deals: list[uuid.UUID] = []
    if flags_changed:
        deals = db.scalars(select(Deal).where(Deal.stage_id == stage.id, Deal.deleted_at.is_(None)))
        for deal in deals:
            if apply_stage_status(deal, stage):
                updated_deals.append(deal.id)
    db.commit()
    db.expire(pipeline, ["stages"])
    bus.emit(
        "stage.updated",
        id=stage.id,
        pipeline_id=pipeline.id,
        by=principal.id,
        fields=sorted(changes),
    )
    for deal_id in updated_deals:
        bus.emit(
            "deal.updated",
            id=deal_id,
            by=principal.id,
            fields=["closed_at", "lost_reason", "status"],
        )
    return stage


def _renumber(stages: list[Stage]) -> None:
    for position, stage in enumerate(stages):
        stage.position = position


def delete_stage(
    db: Session, principal: Principal, pipeline_id: uuid.UUID, stage_id: uuid.UUID
) -> None:
    pipeline = get_pipeline(db, pipeline_id)
    stage = _get_stage(db, pipeline, stage_id)
    if len(pipeline.stages) <= 1:
        raise PipelineError("A pipeline needs at least one stage")
    if _count_live_deals(db, Deal.stage_id == stage.id):
        raise PipelineError("The stage still has deals: move them first")
    stage.soft_delete()
    _renumber([s for s in pipeline.stages if s.id != stage.id])
    db.commit()
    db.expire(pipeline, ["stages"])
    bus.emit("stage.deleted", id=stage.id, pipeline_id=pipeline.id, by=principal.id)


def reorder_stages(
    db: Session, principal: Principal, pipeline_id: uuid.UUID, stage_ids: list[uuid.UUID]
) -> Pipeline:
    pipeline = get_pipeline(db, pipeline_id)
    by_id = {stage.id: stage for stage in pipeline.stages}
    if len(stage_ids) != len(set(stage_ids)) or set(stage_ids) != set(by_id):
        raise PipelineError("stage_ids must list every stage of the pipeline exactly once")
    _renumber([by_id[stage_id] for stage_id in stage_ids])
    db.commit()
    db.expire(pipeline, ["stages"])
    bus.emit("pipeline.stages_reordered", id=pipeline.id, by=principal.id)
    return pipeline


# --- deals -------------------------------------------------------------------------------


def _visible(principal: Principal) -> Select:
    stmt = select(Deal).where(Deal.deleted_at.is_(None))
    return scope_to_owner(stmt, Deal, principal, "deals.view_all")


def visible_ids(principal: Principal) -> Select:
    """Deals this principal can see (record access for tags, activities, files)."""
    if not principal.has("deals.read"):
        return select(Deal.id).where(false())
    return _visible(principal).with_only_columns(Deal.id)


def _filtered(
    stmt: Select,
    *,
    q: str | None = None,
    pipeline_id: uuid.UUID | None = None,
    stage_id: uuid.UUID | None = None,
    status: DealStatus | None = None,
    contact_id: uuid.UUID | None = None,
    owner_id: uuid.UUID | None = None,
    tag_ids: Sequence[uuid.UUID] = (),
) -> Select:
    stmt = filter_by_tags(stmt, DEAL_RECORD_TYPE, Deal.id, tag_ids)
    if q:
        stmt = stmt.where(Deal.title.ilike(f"%{q.strip()}%"))
    if pipeline_id:
        stmt = stmt.where(Deal.pipeline_id == pipeline_id)
    if stage_id:
        stmt = stmt.where(Deal.stage_id == stage_id)
    if status:
        stmt = stmt.where(Deal.status == status)
    if contact_id:
        stmt = stmt.where(Deal.contact_id == contact_id)
    if owner_id:
        stmt = stmt.where(Deal.owner_id == owner_id)
    return stmt


def list_deals(
    db: Session,
    principal: Principal,
    params: PageParams,
    **filters,
) -> tuple[list[Deal], int]:
    stmt = _filtered(_visible(principal), **filters).options(selectinload(Deal.tags))
    return paginate(db, stmt.order_by(Deal.created_at.desc(), Deal.id), params)


def get_deal(db: Session, principal: Principal, deal_id: uuid.UUID) -> Deal:
    deal = db.scalar(_visible(principal).where(Deal.id == deal_id))
    if deal is None:  # same answer whether it doesn't exist or isn't yours
        raise DealNotFound(deal_id)
    return deal


def _check_owner(db: Session, principal: Principal, owner_id: uuid.UUID) -> None:
    if owner_id != principal.id and not principal.has("deals.assign"):
        raise DealForbidden("Assigning a deal to another user requires deals.assign")
    if db.get(User, owner_id) is None:
        raise PipelineError("Owner user not found")


def _check_contact(db: Session, principal: Principal, contact_id: uuid.UUID | None) -> None:
    if contact_id is None:
        return
    try:
        contacts_service.get_contact(db, principal, contact_id)
    except contacts_service.ContactNotFound:
        raise PipelineError("Contact not found") from None


def _live_stage(db: Session, stage_id: uuid.UUID) -> Stage:
    """A stage referenced in a request body: unknown -> 400, not 404."""
    stage = db.scalar(
        select(Stage)
        .join(Pipeline, Pipeline.id == Stage.pipeline_id)
        .where(Stage.id == stage_id, Stage.deleted_at.is_(None), Pipeline.deleted_at.is_(None))
    )
    if stage is None:
        raise PipelineError("Stage not found")
    return stage


def _initial_stage(db: Session, pipeline_id: uuid.UUID | None, stage_id: uuid.UUID | None) -> Stage:
    if stage_id:
        stage = _live_stage(db, stage_id)
        if pipeline_id and stage.pipeline_id != pipeline_id:
            raise PipelineError("The stage does not belong to this pipeline")
        return stage
    if pipeline_id:
        pipeline = db.scalar(_live_pipelines().where(Pipeline.id == pipeline_id))
        if pipeline is None:
            raise PipelineError("Pipeline not found")
    else:
        pipeline = db.scalar(_live_pipelines().where(Pipeline.is_default.is_(True)))
        if pipeline is None:
            raise PipelineError("No default pipeline: run `seed` or pass pipeline_id")
    return pipeline.stages[0]  # every pipeline has at least one stage


def create_deal(db: Session, principal: Principal, data: DealCreate) -> Deal:
    owner_id = data.owner_id or principal.id
    _check_owner(db, principal, owner_id)
    _check_contact(db, principal, data.contact_id)
    stage = _initial_stage(db, data.pipeline_id, data.stage_id)
    custom_data = clean_custom_data(db, DEAL_RECORD_TYPE, data.custom_data)
    deal = Deal(
        **data.model_dump(
            exclude={"owner_id", "pipeline_id", "stage_id", "currency", "custom_data"}
        ),
        custom_data=custom_data,
        currency=data.currency or get_settings().default_currency.upper(),
        pipeline_id=stage.pipeline_id,
        stage_id=stage.id,
        owner_id=owner_id,
        created_by_id=principal.id,
        status=DealStatus.OPEN,
    )
    apply_stage_status(deal, stage)
    db.add(deal)
    db.flush()
    db.add(DealStageHistory(deal_id=deal.id, to_stage_id=stage.id, changed_by_id=principal.id))
    db.commit()
    bus.emit("deal.created", id=deal.id, by=principal.id)
    return deal


def update_deal(db: Session, principal: Principal, deal_id: uuid.UUID, data: DealUpdate) -> Deal:
    deal = get_deal(db, principal, deal_id)
    changes = data.model_dump(exclude_unset=True)
    for required in ("title", "currency", "owner_id", "custom_data"):
        if required in changes and not changes[required] and changes[required] != {}:
            raise PipelineError(f"{required} cannot be empty")
    if "owner_id" in changes:
        _check_owner(db, principal, changes["owner_id"])
    if "contact_id" in changes:
        _check_contact(db, principal, changes["contact_id"])
    if "custom_data" in changes:  # merged into the current values, then validated
        changes["custom_data"] = clean_custom_data(
            db, DEAL_RECORD_TYPE, changes["custom_data"], current=deal.custom_data
        )
    for field, value in changes.items():
        setattr(deal, field, value)
    db.commit()
    bus.emit("deal.updated", id=deal.id, by=principal.id, fields=sorted(changes))
    return deal


def delete_deal(db: Session, principal: Principal, deal_id: uuid.UUID) -> None:
    deal = get_deal(db, principal, deal_id)
    deal.soft_delete()
    db.commit()
    bus.emit("deal.deleted", id=deal.id, by=principal.id)


def move_deal(db: Session, principal: Principal, deal_id: uuid.UUID, data: DealMove) -> Deal:
    deal = get_deal(db, principal, deal_id)
    stage = _live_stage(db, data.stage_id)
    if data.lost_reason is not None and not stage.is_lost:
        raise PipelineError("lost_reason can only be set when moving to a lost stage")

    if stage.id == deal.stage_id:
        # Not a move. The only thing to do is to correct the reason of a lost deal.
        if data.lost_reason is not None and data.lost_reason != deal.lost_reason:
            deal.lost_reason = data.lost_reason
            db.commit()
            bus.emit("deal.updated", id=deal.id, by=principal.id, fields=["lost_reason"])
        return deal

    from_stage_id = deal.stage_id
    deal.stage_id = stage.id
    deal.pipeline_id = stage.pipeline_id
    apply_stage_status(deal, stage)
    if stage.is_lost:
        deal.lost_reason = data.lost_reason
    db.add(
        DealStageHistory(
            deal_id=deal.id,
            from_stage_id=from_stage_id,
            to_stage_id=stage.id,
            changed_by_id=principal.id,
        )
    )
    db.commit()
    bus.emit(
        "deal.stage_changed",
        id=deal.id,
        by=principal.id,
        from_stage_id=from_stage_id,
        to_stage_id=stage.id,
        status=deal.status.value,
    )
    return deal


def deal_history(db: Session, principal: Principal, deal_id: uuid.UUID) -> list[DealStageHistory]:
    deal = get_deal(db, principal, deal_id)
    stmt = (
        select(DealStageHistory)
        .where(DealStageHistory.deal_id == deal.id)
        .order_by(DealStageHistory.changed_at, DealStageHistory.id)
    )
    return list(db.scalars(stmt))


# --- kanban ------------------------------------------------------------------------------


def kanban(
    db: Session,
    principal: Principal,
    pipeline_id: uuid.UUID,
    *,
    deals_per_stage: int,
    owner_id: uuid.UUID | None = None,
    contact_id: uuid.UUID | None = None,
    tag_ids: Sequence[uuid.UUID] = (),
) -> tuple[Pipeline, list[tuple[Stage, int, dict[str, Decimal], list[Deal]]]]:
    """Deals of the pipeline grouped by stage, scoped like the deal list. `count` and
    `totals` cover every matching deal; `deals` is capped at `deals_per_stage`."""
    pipeline = get_pipeline(db, pipeline_id)
    base = _filtered(
        _visible(principal),
        pipeline_id=pipeline.id,
        owner_id=owner_id,
        contact_id=contact_id,
        tag_ids=tag_ids,
    )

    counts: dict[uuid.UUID, int] = {}
    totals: dict[uuid.UUID, dict[str, Decimal]] = {}
    rows = db.execute(
        base.with_only_columns(Deal.stage_id, Deal.currency, func.count(), func.sum(Deal.value))
        .group_by(Deal.stage_id, Deal.currency)
        .order_by(None)
    )
    for stage_id, currency, count, total in rows:
        counts[stage_id] = counts.get(stage_id, 0) + count
        if total is not None:
            totals.setdefault(stage_id, {})[currency] = total

    columns = []
    for stage in pipeline.stages:
        deals = list(
            db.scalars(
                base.where(Deal.stage_id == stage.id)
                .options(selectinload(Deal.tags))
                .order_by(Deal.created_at.desc(), Deal.id)
                .limit(deals_per_stage)
            )
        )
        columns.append((stage, counts.get(stage.id, 0), totals.get(stage.id, {}), deals))
    return pipeline, columns
