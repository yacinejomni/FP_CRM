import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status

from crm_core.activities import service
from crm_core.activities.models import ActivityType
from crm_core.activities.schemas import ActivityCreate, ActivityRead, ActivityUpdate, MyTasksRead
from crm_core.common.pagination import Page, PageParams
from crm_core.config import AppSettings
from crm_core.db import DbSession
from crm_core.iam.deps import Principal, require
from crm_core.records import RecordNotFound, UnknownRecordType

router = APIRouter(prefix="/activities", tags=["activities"])

CanRead = Annotated[Principal, Depends(require("activities.read"))]

ERRORS = (
    service.ActivityNotFound,
    service.ActivityForbidden,
    service.ActivityInvalid,
    RecordNotFound,
    UnknownRecordType,
)


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, service.ActivityNotFound):
        return HTTPException(status_code=404, detail="Activity not found")
    if isinstance(exc, service.ActivityForbidden):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, service.ActivityInvalid):
        detail = [{"type": "value_error", "loc": list(exc.loc), "msg": exc.message}]
        return HTTPException(status_code=422, detail=detail)
    # A linked record you cannot see, or an unknown record type in the URL.
    return HTTPException(status_code=404, detail="Record not found")


def _page(items, total: int, params: PageParams) -> Page[ActivityRead]:
    return Page[ActivityRead](
        items=[ActivityRead.model_validate(a) for a in items],
        total=total,
        page=params.page,
        size=params.size,
    )


@router.get("", response_model=Page[ActivityRead])
def list_activities(
    db: DbSession,
    principal: CanRead,
    params: Annotated[PageParams, Depends()],
    type: ActivityType | None = None,
    record_type: str | None = None,
    record_id: uuid.UUID | None = None,
    assignee_id: uuid.UUID | None = None,
    open: bool | None = None,
) -> Page[ActivityRead]:
    """Activities you can see, newest first. `open=true`: tasks and meetings not done."""
    items, total = service.list_activities(
        db,
        principal,
        params,
        type=type,
        record_type=record_type,
        record_id=record_id,
        assignee_id=assignee_id,
        open=open,
    )
    return _page(items, total, params)


@router.post("", response_model=ActivityRead, status_code=status.HTTP_201_CREATED)
def create_activity(
    db: DbSession,
    body: ActivityCreate,
    principal: Annotated[Principal, Depends(require("activities.create"))],
):
    try:
        return service.create_activity(db, principal, body)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@router.get("/my-tasks", response_model=MyTasksRead)
def my_tasks(
    db: DbSession, principal: CanRead, settings: AppSettings, tz: str | None = None
) -> MyTasksRead:
    """Your open tasks: overdue, today, upcoming, no due date. `tz`: IANA timezone for
    "today" (default: the DEFAULT_TIMEZONE setting)."""
    timezone = tz or settings.default_timezone
    try:
        groups = service.my_tasks(db, principal, timezone)
    except ERRORS as exc:
        raise _http_error(exc) from exc
    return MyTasksRead(
        timezone=timezone,
        **{name: [ActivityRead.model_validate(a) for a in tasks] for name, tasks in groups.items()},
    )


@router.get("/timeline/{record_type}/{record_id}", response_model=Page[ActivityRead])
def timeline(
    record_type: str,
    record_id: uuid.UUID,
    db: DbSession,
    principal: CanRead,
    params: Annotated[PageParams, Depends()],
) -> Page[ActivityRead]:
    """One record's activities, newest first."""
    try:
        items, total = service.timeline(db, principal, params, record_type, record_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc
    return _page(items, total, params)


@router.get("/{activity_id}", response_model=ActivityRead)
def get_activity(db: DbSession, activity_id: uuid.UUID, principal: CanRead):
    try:
        return service.get_activity(db, principal, activity_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@router.patch("/{activity_id}", response_model=ActivityRead)
def update_activity(
    db: DbSession,
    activity_id: uuid.UUID,
    body: ActivityUpdate,
    principal: Annotated[Principal, Depends(require("activities.update"))],
):
    try:
        return service.update_activity(db, principal, activity_id, body)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@router.delete("/{activity_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_activity(
    db: DbSession,
    activity_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require("activities.delete"))],
) -> Response:
    try:
        service.delete_activity(db, principal, activity_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{activity_id}/complete", response_model=ActivityRead)
def complete_activity(
    db: DbSession,
    activity_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require("activities.update"))],
):
    """Tasks and meetings: sets done_at (unchanged if already done)."""
    try:
        return service.complete_activity(db, principal, activity_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@router.post("/{activity_id}/reopen", response_model=ActivityRead)
def reopen_activity(
    db: DbSession,
    activity_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require("activities.update"))],
):
    try:
        return service.reopen_activity(db, principal, activity_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc
