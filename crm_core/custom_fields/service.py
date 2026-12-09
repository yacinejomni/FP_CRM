"""Custom field definitions + validation of `custom_data`.

Features that own a record type (contacts, deals, ...) declare it in
`CRMModule.record_types` and call `clean_custom_data()` from their own service on create and
update. This package never imports them (enforced by lint-imports).

Existing values are never erased or rewritten by a definition change:
- a deactivated or deleted field keeps its stored values; they can be kept or removed
  (`null`) but not changed;
- a field that becomes required is only enforced when a write touches `custom_data`;
- a choice value whose option was removed is accepted as long as it does not change;
- `field_type` is immutable and keys are never reused.
"""

import datetime as dt
import math
import uuid
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from crm_core.custom_fields.models import CustomFieldDefinition, CustomFieldType
from crm_core.custom_fields.schemas import DefinitionCreate, DefinitionUpdate
from crm_core.events import bus
from crm_core.iam.deps import Principal

TEXT_MAX_LENGTH = 1000


class CustomFieldError(ValueError):
    pass


class CustomFieldNotFound(LookupError):
    pass


class UnknownRecordType(LookupError):
    pass


class CustomDataInvalid(Exception):
    """Raised by clean_custom_data(). `errors` uses FastAPI's validation error format, so
    routers can answer 422 with the same shape as any other invalid field."""

    def __init__(self, errors: list[dict[str, Any]]):
        super().__init__(errors)
        self.errors = errors


# --- definitions -------------------------------------------------------------------------


def _live() -> Select:
    return select(CustomFieldDefinition).where(CustomFieldDefinition.deleted_at.is_(None))


def _ordered(stmt: Select) -> Select:
    return stmt.order_by(
        CustomFieldDefinition.record_type,
        CustomFieldDefinition.position,
        CustomFieldDefinition.key,
    )


def list_definitions(
    db: Session, *, record_type: str | None = None, include_inactive: bool = True
) -> list[CustomFieldDefinition]:
    stmt = _live()
    if record_type:
        stmt = stmt.where(CustomFieldDefinition.record_type == record_type)
    if not include_inactive:
        stmt = stmt.where(CustomFieldDefinition.is_active.is_(True))
    return list(db.scalars(_ordered(stmt)))


def form_fields(
    db: Session, record_type: str, record_types: dict[str, str]
) -> list[CustomFieldDefinition]:
    """Active fields of a record type, in form order: what the frontend renders."""
    if record_type not in record_types:
        raise UnknownRecordType(record_type)
    return list_definitions(db, record_type=record_type, include_inactive=False)


def get_definition(db: Session, definition_id: uuid.UUID) -> CustomFieldDefinition:
    definition = db.scalar(_live().where(CustomFieldDefinition.id == definition_id))
    if definition is None:
        raise CustomFieldNotFound(definition_id)
    return definition


def create_definition(
    db: Session, principal: Principal, data: DefinitionCreate, record_types: dict[str, str]
) -> CustomFieldDefinition:
    if data.record_type not in record_types:
        known = ", ".join(sorted(record_types)) or "none"
        raise CustomFieldError(f"Unknown record type '{data.record_type}' (known: {known})")
    existing = db.scalar(
        select(CustomFieldDefinition).where(
            CustomFieldDefinition.record_type == data.record_type,
            CustomFieldDefinition.key == data.key,
        )
    )
    if existing is not None:
        if existing.deleted_at is not None:
            raise CustomFieldError(
                f"Key '{data.key}' belonged to a deleted field and stays reserved: "
                "records may still hold values under it"
            )
        raise CustomFieldError(f"Key '{data.key}' already exists for '{data.record_type}'")
    count = select(func.count()).select_from(
        _live().where(CustomFieldDefinition.record_type == data.record_type).subquery()
    )
    definition = CustomFieldDefinition(**data.model_dump(), position=db.scalar(count) or 0)
    db.add(definition)
    db.commit()
    bus.emit("custom_field.created", id=definition.id, by=principal.id)
    return definition


def update_definition(
    db: Session, principal: Principal, definition_id: uuid.UUID, data: DefinitionUpdate
) -> CustomFieldDefinition:
    definition = get_definition(db, definition_id)
    changes = data.model_dump(exclude_unset=True)
    for required in ("label", "required", "options", "is_active"):
        if required in changes and changes[required] is None:
            raise CustomFieldError(f"{required} cannot be empty")
    if "options" in changes:
        if definition.field_type != CustomFieldType.CHOICE:
            raise CustomFieldError("Only choice fields have options")
        if not changes["options"]:
            raise CustomFieldError("A choice field needs at least one option")
    for field, value in changes.items():
        setattr(definition, field, value)
    db.commit()
    bus.emit("custom_field.updated", id=definition.id, by=principal.id, fields=sorted(changes))
    return definition


def _renumber(definitions: list[CustomFieldDefinition]) -> None:
    for position, definition in enumerate(definitions):
        definition.position = position


def delete_definition(db: Session, principal: Principal, definition_id: uuid.UUID) -> None:
    """Soft delete. Values stored in records are kept (see module docstring)."""
    definition = get_definition(db, definition_id)
    definition.soft_delete()
    others = list_definitions(db, record_type=definition.record_type)
    _renumber([d for d in others if d.id != definition.id])
    db.commit()
    bus.emit("custom_field.deleted", id=definition.id, by=principal.id)


def reorder_fields(
    db: Session,
    principal: Principal,
    record_type: str,
    field_ids: list[uuid.UUID],
    record_types: dict[str, str],
) -> list[CustomFieldDefinition]:
    if record_type not in record_types:
        raise UnknownRecordType(record_type)
    by_id = {d.id: d for d in list_definitions(db, record_type=record_type)}
    if len(field_ids) != len(set(field_ids)) or set(field_ids) != set(by_id):
        raise CustomFieldError("field_ids must list every field of the record type exactly once")
    _renumber([by_id[field_id] for field_id in field_ids])
    db.commit()
    bus.emit("custom_fields.reordered", record_type=record_type, by=principal.id)
    return list_definitions(db, record_type=record_type)


# --- validation of custom_data -----------------------------------------------------------


def _type_error(definition: CustomFieldDefinition, value: Any) -> str | None:
    """None if `value` is valid for the field, else a message for the user."""
    match definition.field_type:
        case CustomFieldType.TEXT:
            if not isinstance(value, str):
                return "Must be a text"
            if len(value) > TEXT_MAX_LENGTH:
                return f"Must be at most {TEXT_MAX_LENGTH} characters"
        case CustomFieldType.NUMBER:
            # bool is an int subclass in Python: true/false are not numbers here.
            if isinstance(value, bool) or not isinstance(value, int | float):
                return "Must be a number"
            if not math.isfinite(value):
                return "Must be a finite number"
        case CustomFieldType.BOOLEAN:
            if not isinstance(value, bool):
                return "Must be true or false"
        case CustomFieldType.DATE:
            try:
                if not isinstance(value, str) or len(value) != 10:
                    raise ValueError
                dt.date.fromisoformat(value)
            except ValueError:
                return "Must be a date in YYYY-MM-DD format"
        case CustomFieldType.CHOICE:
            allowed = [o["value"] for o in definition.options]
            if value not in allowed:
                return f"Must be one of: {', '.join(allowed)}"
    return None


def _error(key: str, value: Any, msg: str, kind: str) -> dict[str, Any]:
    return {
        "type": f"custom_field.{kind}",
        "loc": ["body", "custom_data", key],
        "msg": msg,
        "input": value,
    }


def _is_empty(value: Any) -> bool:
    return value is None or value == ""


def clean_custom_data(
    db: Session,
    record_type: str,
    changes: dict[str, Any],
    current: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate `changes` for a record of `record_type` and return the `custom_data` to store.

    Create: `current` is None and `changes` is the whole custom_data.
    Update (merge semantics): keys sent are set, keys left out keep their current value,
    `null` removes a value. Required fields are checked on the merged result.

    Raises CustomDataInvalid with every problem found, not only the first one.
    """
    current = current or {}
    definitions = {
        d.key: d
        for d in db.scalars(
            select(CustomFieldDefinition).where(CustomFieldDefinition.record_type == record_type)
        )
    }
    result = dict(current)
    errors: list[dict[str, Any]] = []

    for key, value in changes.items():
        definition = definitions.get(key)
        active = definition is not None and definition.deleted_at is None and definition.is_active
        unchanged = key in current and value == current[key]

        if not active:
            # Inactive, deleted or never defined. A value the record already holds is
            # kept or removed, never changed: the field can no longer validate it.
            if key in current and (value is None or unchanged):
                if value is None:
                    result.pop(key)
                continue
            if definition is not None and definition.deleted_at is None:
                errors.append(_error(key, value, "This field is inactive", "inactive"))
            else:
                errors.append(_error(key, value, "Unknown custom field", "unknown"))
            continue

        if _is_empty(value):
            result.pop(key, None)  # no value; "required" is checked on the merged result
            continue
        if unchanged:
            continue  # e.g. a choice whose option was removed since: kept as is
        message = _type_error(definition, value)
        if message:
            errors.append(_error(key, value, message, definition.field_type.value))
        else:
            result[key] = value

    already_reported = {error["loc"][-1] for error in errors}
    for definition in sorted(definitions.values(), key=lambda d: d.position):
        if (
            definition.required
            and definition.is_active
            and definition.deleted_at is None
            and definition.key not in already_reported
            and _is_empty(result.get(definition.key))
        ):
            errors.append(_error(definition.key, None, "Field required", "required"))

    if errors:
        raise CustomDataInvalid(errors)
    return result
