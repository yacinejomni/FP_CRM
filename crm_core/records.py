"""Record access shared by features that attach things to any record (tags, activities,
attachments) without importing the features that own the records.

The module owning a record type declares who can see its records, as a SELECT of the ids
the principal may see (live records only, owner scoping applied, read permission checked):

    def visible_ids(principal: Principal) -> Select:
        if not principal.has("contacts.read"):
            return select(Contact.id).where(false())
        return _visible(principal).with_only_columns(Contact.id)

    module = CRMModule(..., record_access={"contact": visible_ids})

One function answers both "can I see this record?" (ensure_visible) and "only rows linked
to records I can see" (visible_clause, for lists filtered in SQL).
"""

import uuid
from collections.abc import Callable, Iterable

from sqlalchemy import ColumnElement, Select, and_, false, or_
from sqlalchemy.orm import Session

from crm_core.iam.deps import Principal
from crm_core.modules import active_record_access

VisibleIds = Callable[[Principal], Select]


class UnknownRecordType(LookupError):
    def __init__(self, record_type: str) -> None:
        super().__init__(f"Unknown record type '{record_type}'")
        self.record_type = record_type


class RecordNotFound(LookupError):
    """Missing, soft-deleted, someone else's or not readable: always the same answer."""

    def __init__(self, record_type: str, record_id: uuid.UUID) -> None:
        super().__init__(f"{record_type} {record_id} not found")
        self.record_type = record_type
        self.record_id = record_id


def record_types() -> list[str]:
    """Record types other features can attach things to."""
    return sorted(active_record_access())


def check_record_type(record_type: str) -> None:
    if record_type not in active_record_access():
        raise UnknownRecordType(record_type)


def visible_ids(principal: Principal, record_type: str) -> Select:
    access = active_record_access().get(record_type)
    if access is None:
        raise UnknownRecordType(record_type)
    return access(principal)


def ensure_visible(
    db: Session, principal: Principal, record_type: str, record_id: uuid.UUID
) -> None:
    """Raise RecordNotFound (-> 404) unless the principal can see this record."""
    stmt = visible_ids(principal, record_type)
    id_column = stmt.selected_columns[0]
    if db.scalar(stmt.where(id_column == record_id).limit(1)) is None:
        raise RecordNotFound(record_type, record_id)


def visible_clause(
    principal: Principal,
    type_column: ColumnElement,
    id_column: ColumnElement,
    *,
    exclude: Iterable[str] = (),
) -> ColumnElement[bool]:
    """SQL condition: (type_column, id_column) points to a record the principal can see."""
    skipped = set(exclude)
    return or_(
        false(),
        *(
            and_(type_column == record_type, id_column.in_(access(principal)))
            for record_type, access in active_record_access().items()
            if record_type not in skipped
        ),
    )
