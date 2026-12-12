"""Business logic lives in services, not routers: modules, the CLI, importers and tests
can all reuse it. Routers only translate HTTP <-> service calls."""

import uuid
from collections.abc import Sequence

from sqlalchemy import Select, false, or_, select
from sqlalchemy.orm import Session, selectinload

from crm_core.common.pagination import PageParams, paginate
from crm_core.contacts.models import CONTACT_RECORD_TYPE, Contact, ContactKind
from crm_core.contacts.schemas import ContactCreate, ContactUpdate
from crm_core.custom_fields.service import clean_custom_data
from crm_core.events import bus
from crm_core.iam.deps import Principal, scope_to_owner
from crm_core.iam.models import User
from crm_core.tags.service import filter_by_tags


class ContactError(ValueError):
    pass


class ContactNotFound(LookupError):
    pass


class ContactForbidden(PermissionError):
    pass


def _visible(principal: Principal) -> Select:
    stmt = select(Contact).where(Contact.deleted_at.is_(None))
    return scope_to_owner(stmt, Contact, principal, "contacts.view_all")


def visible_ids(principal: Principal) -> Select:
    """Contacts this principal can see (record access for tags, activities, files)."""
    if not principal.has("contacts.read"):
        return select(Contact.id).where(false())
    return _visible(principal).with_only_columns(Contact.id)


def list_contacts(
    db: Session,
    principal: Principal,
    params: PageParams,
    *,
    q: str | None = None,
    kind: ContactKind | None = None,
    company_id: uuid.UUID | None = None,
    tag_ids: Sequence[uuid.UUID] = (),
) -> tuple[list[Contact], int]:
    stmt = filter_by_tags(_visible(principal), CONTACT_RECORD_TYPE, Contact.id, tag_ids)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Contact.name.ilike(like),
                Contact.email.ilike(like),
                Contact.phone.ilike(like),
                Contact.mobile.ilike(like),
            )
        )
    if kind:
        stmt = stmt.where(Contact.kind == kind)
    if company_id:
        stmt = stmt.where(Contact.company_id == company_id)
    stmt = stmt.options(selectinload(Contact.tags)).order_by(Contact.name, Contact.id)
    return paginate(db, stmt, params)


def get_contact(db: Session, principal: Principal, contact_id: uuid.UUID) -> Contact:
    contact = db.scalar(_visible(principal).where(Contact.id == contact_id))
    if contact is None:  # same answer whether it doesn't exist or isn't yours
        raise ContactNotFound(contact_id)
    return contact


def _check_owner(db: Session, principal: Principal, owner_id: uuid.UUID) -> None:
    if owner_id != principal.id and not principal.has("contacts.assign"):
        raise ContactForbidden("Assigning a contact to another user requires contacts.assign")
    if db.get(User, owner_id) is None:
        raise ContactError("Owner user not found")


def _check_company(db: Session, principal: Principal, company_id: uuid.UUID | None) -> None:
    if company_id is None:
        return
    company = db.scalar(_visible(principal).where(Contact.id == company_id))
    if company is None or company.kind != ContactKind.COMPANY:
        raise ContactError("company_id must reference a company contact")


def create_contact(db: Session, principal: Principal, data: ContactCreate) -> Contact:
    owner_id = data.owner_id or principal.id
    _check_owner(db, principal, owner_id)
    _check_company(db, principal, data.company_id)
    custom_data = clean_custom_data(db, CONTACT_RECORD_TYPE, data.custom_data)
    contact = Contact(
        **data.model_dump(exclude={"owner_id", "custom_data"}),
        custom_data=custom_data,
        owner_id=owner_id,
        created_by_id=principal.id,
    )
    db.add(contact)
    db.commit()
    bus.emit("contact.created", id=contact.id, by=principal.id)
    return contact


def update_contact(
    db: Session, principal: Principal, contact_id: uuid.UUID, data: ContactUpdate
) -> Contact:
    contact = get_contact(db, principal, contact_id)
    changes = data.model_dump(exclude_unset=True)
    for required in ("kind", "name", "owner_id", "custom_data"):
        if required in changes and not changes[required] and changes[required] != {}:
            raise ContactError(f"{required} cannot be empty")
    if "owner_id" in changes:
        _check_owner(db, principal, changes["owner_id"])
    if "company_id" in changes:
        if changes["company_id"] == contact.id:
            raise ContactError("A contact cannot be its own company")
        _check_company(db, principal, changes["company_id"])
    if "custom_data" in changes:  # merged into the current values, then validated
        changes["custom_data"] = clean_custom_data(
            db, CONTACT_RECORD_TYPE, changes["custom_data"], current=contact.custom_data
        )
    for field, value in changes.items():
        setattr(contact, field, value)
    db.commit()
    bus.emit("contact.updated", id=contact.id, by=principal.id, fields=sorted(changes))
    return contact


def delete_contact(db: Session, principal: Principal, contact_id: uuid.UUID) -> None:
    contact = get_contact(db, principal, contact_id)
    contact.soft_delete()
    db.commit()
    bus.emit("contact.deleted", id=contact.id, by=principal.id)
