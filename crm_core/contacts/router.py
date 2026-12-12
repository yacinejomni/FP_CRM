import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from crm_core.common.pagination import Page, PageParams
from crm_core.contacts import service
from crm_core.contacts.models import ContactKind
from crm_core.contacts.schemas import ContactCreate, ContactRead, ContactUpdate
from crm_core.custom_fields.service import CustomDataInvalid
from crm_core.db import DbSession
from crm_core.iam.deps import Principal, require

router = APIRouter(prefix="/contacts", tags=["contacts"])


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, CustomDataInvalid):
        return HTTPException(status_code=422, detail=exc.errors)
    if isinstance(exc, service.ContactNotFound):
        return HTTPException(status_code=404, detail="Contact not found")
    if isinstance(exc, service.ContactForbidden):
        return HTTPException(status_code=403, detail=str(exc))
    return HTTPException(status_code=400, detail=str(exc))


ERRORS = (
    service.ContactNotFound,
    service.ContactForbidden,
    service.ContactError,
    CustomDataInvalid,
)


@router.get("", response_model=Page[ContactRead])
def list_contacts(
    db: DbSession,
    principal: Annotated[Principal, Depends(require("contacts.read"))],
    params: Annotated[PageParams, Depends()],
    q: str | None = None,
    kind: ContactKind | None = None,
    company_id: uuid.UUID | None = None,
    tag: Annotated[
        list[uuid.UUID] | None, Query(description="Tag ids; contacts having all")
    ] = None,
) -> Page[ContactRead]:
    items, total = service.list_contacts(
        db, principal, params, q=q, kind=kind, company_id=company_id, tag_ids=tag or []
    )
    return Page[ContactRead](
        items=[ContactRead.model_validate(c) for c in items],
        total=total,
        page=params.page,
        size=params.size,
    )


@router.post("", response_model=ContactRead, status_code=status.HTTP_201_CREATED)
def create_contact(
    db: DbSession,
    body: ContactCreate,
    principal: Annotated[Principal, Depends(require("contacts.create"))],
):
    try:
        return service.create_contact(db, principal, body)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@router.get("/{contact_id}", response_model=ContactRead)
def get_contact(
    db: DbSession,
    contact_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require("contacts.read"))],
):
    try:
        return service.get_contact(db, principal, contact_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@router.patch("/{contact_id}", response_model=ContactRead)
def update_contact(
    db: DbSession,
    contact_id: uuid.UUID,
    body: ContactUpdate,
    principal: Annotated[Principal, Depends(require("contacts.update"))],
):
    try:
        return service.update_contact(db, principal, contact_id, body)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@router.delete("/{contact_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_contact(
    db: DbSession,
    contact_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require("contacts.delete"))],
) -> Response:
    try:
        service.delete_contact(db, principal, contact_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
