"""Activities: notes, tasks, calls and meetings on any record type with declared access.

Who sees an activity: users with `activities.view_all`; otherwise anyone who can see its
linked record (crm_core.records), is its assignee, or created it."""

import uuid
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Select, false, or_, select
from sqlalchemy.orm import Session

from crm_core.activities.models import ACTIVITY_RECORD_TYPE, Activity, ActivityType
from crm_core.activities.schemas import ActivityCreate, ActivityUpdate
from crm_core.common.pagination import PageParams, paginate
from crm_core.events import bus
from crm_core.iam.deps import Principal
from crm_core.iam.models import User
from crm_core.records import UnknownRecordType, check_record_type, ensure_visible, visible_clause

# Fields only some types accept (the others must leave them empty).
TYPE_FIELDS: dict[str, frozenset[ActivityType]] = {
    "due_at": frozenset({ActivityType.TASK, ActivityType.MEETING}),
    "call_direction": frozenset({ActivityType.CALL}),
    "call_outcome": frozenset({ActivityType.CALL}),
    "call_duration_seconds": frozenset({ActivityType.CALL}),
}
COMPLETABLE = frozenset({ActivityType.TASK, ActivityType.MEETING})
EDITABLE_FIELDS = ("subject", "body", "assignee_id", *TYPE_FIELDS)


class ActivityNotFound(LookupError):
    pass


class ActivityForbidden(PermissionError):
    pass


class ActivityInvalid(ValueError):
    """Becomes a 422 in FastAPI's error format, at `loc`."""

    def __init__(self, field: str, message: str, location: str = "body") -> None:
        super().__init__(message)
        self.loc = (location, field)
        self.message = message


def _now() -> datetime:
    return datetime.now(UTC)


# --- visibility --------------------------------------------------------------------------


def _visible(principal: Principal) -> Select:
    stmt = select(Activity).where(Activity.deleted_at.is_(None))
    if principal.has("activities.view_all"):
        return stmt
    return stmt.where(
        or_(
            Activity.assignee_id == principal.id,
            Activity.created_by_id == principal.id,
            visible_clause(
                principal,
                Activity.record_type,
                Activity.record_id,
                exclude=[ACTIVITY_RECORD_TYPE],
            ),
        )
    )


def visible_ids(principal: Principal) -> Select:
    """Activities this principal can see (record access: attachments on activities)."""
    if not principal.has("activities.read"):
        return select(Activity.id).where(false())
    return _visible(principal).with_only_columns(Activity.id)


def get_activity(db: Session, principal: Principal, activity_id: uuid.UUID) -> Activity:
    activity = db.scalar(_visible(principal).where(Activity.id == activity_id))
    if activity is None:  # same answer whether it doesn't exist or isn't visible
        raise ActivityNotFound(activity_id)
    return activity


# --- validation --------------------------------------------------------------------------


def _validate(activity_type: ActivityType, values: dict[str, Any]) -> None:
    for field, types in TYPE_FIELDS.items():
        if values.get(field) is not None and activity_type not in types:
            names = " and ".join(sorted(t.value for t in types))
            raise ActivityInvalid(field, f"Only {names} activities have this field")
    if activity_type == ActivityType.NOTE:
        if not (values.get("body") or "").strip():
            raise ActivityInvalid("body", "A note needs a body")
    elif not (values.get("subject") or "").strip():
        raise ActivityInvalid("subject", "Required")


def _check_record(
    db: Session,
    principal: Principal,
    activity_type: ActivityType,
    record_type: str | None,
    record_id: uuid.UUID | None,
) -> None:
    if (record_type is None) != (record_id is None):
        raise ActivityInvalid("record_id", "record_type and record_id go together")
    if record_type is None:
        if activity_type != ActivityType.TASK:
            raise ActivityInvalid("record_type", "Only tasks can exist without a linked record")
        return
    if record_type == ACTIVITY_RECORD_TYPE:
        raise ActivityInvalid("record_type", "An activity cannot be linked to another activity")
    try:
        check_record_type(record_type)
    except UnknownRecordType as exc:
        raise ActivityInvalid("record_type", str(exc)) from exc
    ensure_visible(db, principal, record_type, record_id)  # RecordNotFound -> 404


def _check_assignee(db: Session, principal: Principal, assignee_id: uuid.UUID | None) -> None:
    if assignee_id is None or assignee_id == principal.id:
        return
    if not principal.has("activities.assign"):
        raise ActivityForbidden("You can only assign activities to yourself")
    user = db.get(User, assignee_id)
    if user is None or not user.is_active:
        raise ActivityInvalid("assignee_id", "Unknown or inactive user")


# --- CRUD --------------------------------------------------------------------------------


def list_activities(
    db: Session,
    principal: Principal,
    params: PageParams,
    *,
    type: ActivityType | None = None,
    record_type: str | None = None,
    record_id: uuid.UUID | None = None,
    assignee_id: uuid.UUID | None = None,
    open: bool | None = None,
) -> tuple[list[Activity], int]:
    """Newest first. `open`: tasks/meetings not done (true) or done (false)."""
    stmt = _visible(principal)
    if type is not None:
        stmt = stmt.where(Activity.type == type)
    if record_type is not None:
        stmt = stmt.where(Activity.record_type == record_type)
    if record_id is not None:
        stmt = stmt.where(Activity.record_id == record_id)
    if assignee_id is not None:
        stmt = stmt.where(Activity.assignee_id == assignee_id)
    if open is True:
        stmt = stmt.where(Activity.type.in_(COMPLETABLE), Activity.done_at.is_(None))
    elif open is False:
        stmt = stmt.where(Activity.done_at.is_not(None))
    return paginate(db, stmt.order_by(Activity.created_at.desc(), Activity.id.desc()), params)


def create_activity(db: Session, principal: Principal, data: ActivityCreate) -> Activity:
    values = data.model_dump()
    _validate(data.type, values)
    _check_record(db, principal, data.type, data.record_type, data.record_id)
    if values["assignee_id"] is None and data.type in COMPLETABLE:
        values["assignee_id"] = principal.id
    _check_assignee(db, principal, values["assignee_id"])
    activity = Activity(**values, created_by_id=principal.id)
    db.add(activity)
    db.commit()
    bus.emit("activity.created", id=activity.id, type=activity.type.value, by=principal.id)
    return activity


def update_activity(
    db: Session, principal: Principal, activity_id: uuid.UUID, data: ActivityUpdate
) -> Activity:
    activity = get_activity(db, principal, activity_id)
    changes = data.model_dump(exclude_unset=True)
    for field in ("subject", "body"):
        if field in changes and changes[field] is None:
            changes[field] = ""
    if "assignee_id" in changes and changes["assignee_id"] != activity.assignee_id:
        _check_assignee(db, principal, changes["assignee_id"])
    merged = {field: getattr(activity, field) for field in EDITABLE_FIELDS} | changes
    _validate(activity.type, merged)
    for field, value in changes.items():
        setattr(activity, field, value)
    db.commit()
    bus.emit("activity.updated", id=activity.id, type=activity.type.value, by=principal.id)
    return activity


def delete_activity(db: Session, principal: Principal, activity_id: uuid.UUID) -> None:
    activity = get_activity(db, principal, activity_id)
    activity.soft_delete()
    db.commit()
    bus.emit("activity.deleted", id=activity.id, type=activity.type.value, by=principal.id)


def _set_done(
    db: Session, principal: Principal, activity_id: uuid.UUID, done: bool, now: datetime | None
) -> Activity:
    activity = get_activity(db, principal, activity_id)
    if activity.type not in COMPLETABLE:
        raise ActivityInvalid("type", "Only tasks and meetings can be completed or reopened")
    if (activity.done_at is not None) == done:
        return activity  # already in that state: nothing to record
    activity.done_at = (now or _now()) if done else None
    db.commit()
    event = "completed" if done else "reopened"
    bus.emit(f"{activity.type.value}.{event}", id=activity.id, by=principal.id)
    return activity


def complete_activity(
    db: Session, principal: Principal, activity_id: uuid.UUID, now: datetime | None = None
) -> Activity:
    return _set_done(db, principal, activity_id, True, now)


def reopen_activity(db: Session, principal: Principal, activity_id: uuid.UUID) -> Activity:
    return _set_done(db, principal, activity_id, False, None)


# --- my tasks and timeline ---------------------------------------------------------------


def _timezone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError) as exc:  # ZoneInfoNotFoundError is a KeyError
        raise ActivityInvalid("tz", f"Unknown timezone '{name}'", location="query") from exc


def my_tasks(
    db: Session, principal: Principal, timezone: str, now: datetime | None = None
) -> dict[str, list[Activity]]:
    """Open tasks assigned to the principal: overdue (due before now), today (due before
    the end of today in `timezone`), upcoming, and without a due date."""
    tz = _timezone(timezone)
    now = now or _now()
    tomorrow = datetime.combine(now.astimezone(tz).date() + timedelta(days=1), time(), tzinfo=tz)
    tasks = db.scalars(
        select(Activity)
        .where(
            Activity.deleted_at.is_(None),
            Activity.type == ActivityType.TASK,
            Activity.done_at.is_(None),
            Activity.assignee_id == principal.id,
        )
        .order_by(Activity.due_at.asc().nulls_last(), Activity.created_at, Activity.id)
    )
    groups: dict[str, list[Activity]] = {
        "overdue": [],
        "today": [],
        "upcoming": [],
        "no_due_date": [],
    }
    for task in tasks:
        if task.due_at is None:
            groups["no_due_date"].append(task)
        elif task.due_at < now:
            groups["overdue"].append(task)
        elif task.due_at < tomorrow:
            groups["today"].append(task)
        else:
            groups["upcoming"].append(task)
    return groups


def timeline(
    db: Session, principal: Principal, params: PageParams, record_type: str, record_id: uuid.UUID
) -> tuple[list[Activity], int]:
    """A record's activities, newest first (404 if the record isn't visible)."""
    ensure_visible(db, principal, record_type, record_id)
    stmt = (
        select(Activity)
        .where(
            Activity.deleted_at.is_(None),
            Activity.record_type == record_type,
            Activity.record_id == record_id,
        )
        .order_by(Activity.created_at.desc(), Activity.id.desc())
    )
    return paginate(db, stmt, params)
