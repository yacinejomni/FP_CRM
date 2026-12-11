"""Session hooks that write `audit_log` rows in the same flush as the audited changes.

Registered on the Session class when this module is imported (crm_core.audit imports it,
and load_modules() always loads crm_core.audit), so the API, the CLI and tests are covered.
Models opt in with the `Audited` mixin (crm_core/mixins.py); nothing here imports them.
"""

import math
import re
import uuid
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum
from typing import Any

from sqlalchemy import event, inspect
from sqlalchemy.orm import Mapper, ORMExecuteState, Session

from crm_core.audit.errors import AuditError, AuditSerializationError
from crm_core.audit.models import AuditAction, AuditLog
from crm_core.db import get_actor
from crm_core.mixins import Audited, record_type_of

# Bookkeeping columns: never worth an audit line.
IGNORED_FIELDS = frozenset({"created_at", "updated_at"})
# Safety net on top of __audit_exclude__: these names are always redacted.
SECRET_NAME = re.compile(r"password|secret|token|api_key", re.IGNORECASE)
REDACTED = {"redacted": True}


def is_secret(cls: type, field: str) -> bool:
    return field in cls.__audit_exclude__ or bool(SECRET_NAME.search(field))


# --- values -> JSON ----------------------------------------------------------------------


def to_json(value: Any, where: str) -> Any:
    """Convert a column value to a JSON-safe value. Unknown types raise a clear error
    (naming the field) instead of being guessed: the change is then refused, never saved
    without its audit entry."""
    if isinstance(value, Enum):  # before str/int: StrEnum and IntEnum are subclasses
        return to_json(value.value, where)
    if value is None or isinstance(value, str | int):  # int covers bool
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise AuditSerializationError(f"Cannot audit {where}: non-finite number {value}")
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise AuditSerializationError(f"Cannot audit {where}: non-finite decimal {value}")
        return str(value)  # exact, same representation as the API ("1500.00")
    if isinstance(value, datetime | date | time):  # datetime first: it is a date subclass
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, dict):
        for key in value:
            if not isinstance(key, str):
                raise AuditSerializationError(f"Cannot audit {where}: non-string key {key!r}")
        return {key: to_json(item, f"{where}.{key}") for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [to_json(item, f"{where}[{i}]") for i, item in enumerate(value)]
    raise AuditSerializationError(
        f"Cannot audit {where}: unsupported value type {type(value).__name__}"
    )


# --- diff of one object ------------------------------------------------------------------


def _pk_key(mapper: Mapper) -> str:
    if len(mapper.primary_key) != 1:
        raise AuditError(f"{mapper.class_.__name__}: audited models need a single-column key")
    return mapper.get_property_by_column(mapper.primary_key[0]).key


def _add_change(
    changes: dict[str, Any], cls: type, rtype: str, field: str, old: Any, new: Any
) -> None:
    """Add field's change to `changes` (dict columns are compared key by key)."""
    if is_secret(cls, field):
        if old != new:
            changes[field] = dict(REDACTED)
        return
    is_dict_column = isinstance(old, dict | None) and isinstance(new, dict | None)
    if is_dict_column and (old is not None or new is not None):
        old, new = old or {}, new or {}
        for key in sorted(set(old) | set(new)):
            where = f"{rtype}.{field}.{key}"
            old_value, new_value = to_json(old.get(key), where), to_json(new.get(key), where)
            if old_value != new_value:
                changes[f"{field}.{key}"] = {"old": old_value, "new": new_value}
        return
    where = f"{rtype}.{field}"
    old_value, new_value = to_json(old, where), to_json(new, where)
    if old_value != new_value:
        changes[field] = {"old": old_value, "new": new_value}


def _collection_ids(objects, where: str) -> list[Any]:
    ids = []
    for obj in objects:
        key = inspect(obj).mapper.primary_key_from_instance(obj)
        ids.append(to_json(key[0] if len(key) == 1 else list(key), where))
    return sorted(ids, key=str)


def _diff(obj: Audited, action: AuditAction) -> dict[str, Any]:
    """CREATE: values set on the new object. UPDATE: changed fields only (a soft delete is
    an update of deleted_at). DELETE: hard delete, the last known values."""
    state = inspect(obj)
    mapper = state.mapper
    cls = type(obj)
    rtype = record_type_of(cls)
    pk = _pk_key(mapper)
    changes: dict[str, Any] = {}

    for attr in mapper.column_attrs:
        field = attr.key
        if field == pk or field in IGNORED_FIELDS:
            continue
        if action == AuditAction.CREATE:
            old, new = None, state.dict.get(field)
        elif action == AuditAction.DELETE:  # hard delete: the last known values
            old, new = state.dict.get(field), None
        else:
            history = state.attrs[field].load_history()
            if not history.has_changes():
                continue
            old = history.deleted[0] if history.deleted else None
            new = history.added[0] if history.added else None
        _add_change(changes, cls, rtype, field, old, new)

    if action != AuditAction.DELETE:
        for name in cls.__audit_relationships__:
            history = state.attrs[name].load_history()
            added = _collection_ids(history.added, f"{rtype}.{name}")
            removed = _collection_ids(history.deleted, f"{rtype}.{name}")
            if added or removed:
                changes[name] = {"added": added, "removed": removed}
    return changes


# --- hooks -------------------------------------------------------------------------------


@event.listens_for(Session, "before_flush")
def _write_audit_entries(session: Session, flush_context, instances) -> None:
    for obj in session.deleted:
        if isinstance(obj, AuditLog):
            raise AuditError("Audit log entries cannot be deleted")
    for obj in session.dirty:
        if isinstance(obj, AuditLog) and session.is_modified(obj):
            raise AuditError("Audit log entries cannot be modified")

    pending: list[tuple[Audited, AuditAction, dict[str, Any]]] = []
    for obj in list(session.new):
        if isinstance(obj, Audited):
            pk = _pk_key(inspect(obj).mapper)
            if getattr(obj, pk) is None:  # assigned at INSERT otherwise: needed now
                setattr(obj, pk, uuid.uuid4())
            pending.append((obj, AuditAction.CREATE, _diff(obj, AuditAction.CREATE)))
    for obj in list(session.dirty):
        if isinstance(obj, Audited) and session.is_modified(obj):
            changes = _diff(obj, AuditAction.UPDATE)
            if not changes:
                continue  # assignments that changed nothing
            deleted_at = changes.get("deleted_at")
            soft_deleted = deleted_at is not None and deleted_at["old"] is None
            action = AuditAction.DELETE if soft_deleted else AuditAction.UPDATE
            pending.append((obj, action, changes))
    for obj in list(session.deleted):
        if isinstance(obj, Audited):
            pending.append((obj, AuditAction.DELETE, _diff(obj, AuditAction.DELETE)))

    actor = get_actor(session)
    for obj, action, changes in pending:
        session.add(
            AuditLog(
                record_type=record_type_of(type(obj)),
                record_id=getattr(obj, _pk_key(inspect(obj).mapper)),
                action=action,
                actor_id=actor.user_id,
                source=actor.source,
                changes=changes,
            )
        )


@event.listens_for(Session, "do_orm_execute")
def _refuse_bulk_writes(state: ORMExecuteState) -> None:
    """Bulk INSERT/UPDATE/DELETE statements skip the flush, hence the audit: refuse them
    on audited models (and on the audit log itself)."""
    if not (state.is_insert or state.is_update or state.is_delete):
        return
    for mapper in state.all_mappers:
        cls = mapper.class_
        if cls is AuditLog or issubclass(cls, Audited):
            raise AuditError(
                f"Bulk statements on {cls.__name__} would bypass the audit log: "
                "load the objects and change their attributes instead"
            )
