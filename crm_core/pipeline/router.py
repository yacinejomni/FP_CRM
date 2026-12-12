import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from crm_core.common.pagination import Page, PageParams
from crm_core.custom_fields.service import CustomDataInvalid
from crm_core.db import DbSession
from crm_core.iam.deps import Principal, require
from crm_core.pipeline import service
from crm_core.pipeline.models import DealStatus
from crm_core.pipeline.schemas import (
    DealCreate,
    DealHistoryRead,
    DealMove,
    DealRead,
    DealUpdate,
    KanbanColumn,
    KanbanRead,
    PipelineCreate,
    PipelineRead,
    PipelineUpdate,
    StageCreate,
    StageOrder,
    StageRead,
    StageUpdate,
)

pipelines_router = APIRouter(prefix="/pipelines", tags=["pipelines"])
deals_router = APIRouter(prefix="/deals", tags=["deals"])

NOT_FOUND = {
    service.PipelineNotFound: "Pipeline not found",
    service.StageNotFound: "Stage not found",
    service.DealNotFound: "Deal not found",
}
ERRORS = (
    service.PipelineNotFound,
    service.StageNotFound,
    service.DealNotFound,
    service.DealForbidden,
    service.PipelineError,
    CustomDataInvalid,
)


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, CustomDataInvalid):
        return HTTPException(status_code=422, detail=exc.errors)
    if type(exc) in NOT_FOUND:
        return HTTPException(status_code=404, detail=NOT_FOUND[type(exc)])
    if isinstance(exc, service.DealForbidden):
        return HTTPException(status_code=403, detail=str(exc))
    return HTTPException(status_code=400, detail=str(exc))


# --- pipelines & stages --------------------------------------------------------------------


@pipelines_router.get("", response_model=list[PipelineRead])
def list_pipelines(
    db: DbSession,
    principal: Annotated[Principal, Depends(require("pipelines.read"))],
):
    return service.list_pipelines(db)


@pipelines_router.post("", response_model=PipelineRead, status_code=status.HTTP_201_CREATED)
def create_pipeline(
    db: DbSession,
    body: PipelineCreate,
    principal: Annotated[Principal, Depends(require("pipelines.manage"))],
):
    try:
        return service.create_pipeline(db, principal, body)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@pipelines_router.get("/{pipeline_id}", response_model=PipelineRead)
def get_pipeline(
    db: DbSession,
    pipeline_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require("pipelines.read"))],
):
    try:
        return service.get_pipeline(db, pipeline_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@pipelines_router.patch("/{pipeline_id}", response_model=PipelineRead)
def update_pipeline(
    db: DbSession,
    pipeline_id: uuid.UUID,
    body: PipelineUpdate,
    principal: Annotated[Principal, Depends(require("pipelines.manage"))],
):
    try:
        return service.update_pipeline(db, principal, pipeline_id, body)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@pipelines_router.delete("/{pipeline_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_pipeline(
    db: DbSession,
    pipeline_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require("pipelines.manage"))],
) -> Response:
    try:
        service.delete_pipeline(db, principal, pipeline_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@pipelines_router.post(
    "/{pipeline_id}/stages", response_model=StageRead, status_code=status.HTTP_201_CREATED
)
def add_stage(
    db: DbSession,
    pipeline_id: uuid.UUID,
    body: StageCreate,
    principal: Annotated[Principal, Depends(require("pipelines.manage"))],
):
    try:
        return service.add_stage(db, principal, pipeline_id, body)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@pipelines_router.put("/{pipeline_id}/stages/order", response_model=PipelineRead)
def reorder_stages(
    db: DbSession,
    pipeline_id: uuid.UUID,
    body: StageOrder,
    principal: Annotated[Principal, Depends(require("pipelines.manage"))],
):
    try:
        return service.reorder_stages(db, principal, pipeline_id, body.stage_ids)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@pipelines_router.patch("/{pipeline_id}/stages/{stage_id}", response_model=StageRead)
def update_stage(
    db: DbSession,
    pipeline_id: uuid.UUID,
    stage_id: uuid.UUID,
    body: StageUpdate,
    principal: Annotated[Principal, Depends(require("pipelines.manage"))],
):
    try:
        return service.update_stage(db, principal, pipeline_id, stage_id, body)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@pipelines_router.delete("/{pipeline_id}/stages/{stage_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_stage(
    db: DbSession,
    pipeline_id: uuid.UUID,
    stage_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require("pipelines.manage"))],
) -> Response:
    try:
        service.delete_stage(db, principal, pipeline_id, stage_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@pipelines_router.get("/{pipeline_id}/kanban", response_model=KanbanRead)
def kanban(
    db: DbSession,
    pipeline_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require("pipelines.read", "deals.read"))],
    deals_per_stage: Annotated[int, Query(ge=1, le=200)] = 50,
    owner_id: uuid.UUID | None = None,
    contact_id: uuid.UUID | None = None,
    tag: Annotated[list[uuid.UUID] | None, Query(description="Tag ids; deals having all")] = None,
) -> KanbanRead:
    try:
        pipeline, columns = service.kanban(
            db,
            principal,
            pipeline_id,
            deals_per_stage=deals_per_stage,
            owner_id=owner_id,
            contact_id=contact_id,
            tag_ids=tag or [],
        )
    except ERRORS as exc:
        raise _http_error(exc) from exc
    return KanbanRead(
        pipeline_id=pipeline.id,
        columns=[
            KanbanColumn(
                stage=StageRead.model_validate(stage),
                count=count,
                totals=totals,
                deals=[DealRead.model_validate(d) for d in deals],
            )
            for stage, count, totals, deals in columns
        ],
    )


# --- deals ---------------------------------------------------------------------------------


@deals_router.get("", response_model=Page[DealRead])
def list_deals(
    db: DbSession,
    principal: Annotated[Principal, Depends(require("deals.read"))],
    params: Annotated[PageParams, Depends()],
    q: str | None = None,
    pipeline_id: uuid.UUID | None = None,
    stage_id: uuid.UUID | None = None,
    status: DealStatus | None = None,
    contact_id: uuid.UUID | None = None,
    owner_id: uuid.UUID | None = None,
    tag: Annotated[list[uuid.UUID] | None, Query(description="Tag ids; deals having all")] = None,
) -> Page[DealRead]:
    items, total = service.list_deals(
        db,
        principal,
        params,
        q=q,
        pipeline_id=pipeline_id,
        stage_id=stage_id,
        status=status,
        contact_id=contact_id,
        owner_id=owner_id,
        tag_ids=tag or [],
    )
    return Page[DealRead](
        items=[DealRead.model_validate(d) for d in items],
        total=total,
        page=params.page,
        size=params.size,
    )


@deals_router.post("", response_model=DealRead, status_code=status.HTTP_201_CREATED)
def create_deal(
    db: DbSession,
    body: DealCreate,
    principal: Annotated[Principal, Depends(require("deals.create"))],
):
    try:
        return service.create_deal(db, principal, body)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@deals_router.get("/{deal_id}", response_model=DealRead)
def get_deal(
    db: DbSession,
    deal_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require("deals.read"))],
):
    try:
        return service.get_deal(db, principal, deal_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@deals_router.patch("/{deal_id}", response_model=DealRead)
def update_deal(
    db: DbSession,
    deal_id: uuid.UUID,
    body: DealUpdate,
    principal: Annotated[Principal, Depends(require("deals.update"))],
):
    try:
        return service.update_deal(db, principal, deal_id, body)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@deals_router.delete("/{deal_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_deal(
    db: DbSession,
    deal_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require("deals.delete"))],
) -> Response:
    try:
        service.delete_deal(db, principal, deal_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@deals_router.post("/{deal_id}/move", response_model=DealRead)
def move_deal(
    db: DbSession,
    deal_id: uuid.UUID,
    body: DealMove,
    principal: Annotated[Principal, Depends(require("deals.update"))],
):
    try:
        return service.move_deal(db, principal, deal_id, body)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@deals_router.get("/{deal_id}/history", response_model=list[DealHistoryRead])
def deal_history(
    db: DbSession,
    deal_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require("deals.read"))],
):
    try:
        return service.deal_history(db, principal, deal_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc
