import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from crm_core.custom_fields import service
from crm_core.custom_fields.schemas import (
    DefinitionCreate,
    DefinitionRead,
    DefinitionUpdate,
    FieldOrder,
    RecordTypeRead,
)
from crm_core.db import DbSession
from crm_core.iam.deps import Principal, require
from crm_core.modules import all_record_types

router = APIRouter(prefix="/custom-fields", tags=["custom_fields"])


def get_record_types(request: Request) -> dict[str, str]:
    """Record types declared by the modules enabled in this deployment."""
    return all_record_types(request.app.state.modules)


RecordTypes = Annotated[dict[str, str], Depends(get_record_types)]


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, service.CustomFieldNotFound):
        return HTTPException(status_code=404, detail="Custom field not found")
    if isinstance(exc, service.UnknownRecordType):
        return HTTPException(status_code=404, detail="Unknown record type")
    return HTTPException(status_code=400, detail=str(exc))


ERRORS = (service.CustomFieldNotFound, service.UnknownRecordType, service.CustomFieldError)


# Static paths first: "/record-types" would otherwise be parsed as a definition id.


@router.get("/record-types", response_model=list[RecordTypeRead])
def list_record_types(
    record_types: RecordTypes,
    principal: Annotated[Principal, Depends(require("custom_fields.read"))],
):
    return [RecordTypeRead(record_type=k, label=v) for k, v in sorted(record_types.items())]


@router.get("/forms/{record_type}", response_model=list[DefinitionRead])
def form_fields(
    db: DbSession,
    record_type: str,
    record_types: RecordTypes,
    principal: Annotated[Principal, Depends(require("custom_fields.read"))],
):
    """Active fields of a record type, in order: everything needed to build its form."""
    try:
        return service.form_fields(db, record_type, record_types)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@router.put("/forms/{record_type}/order", response_model=list[DefinitionRead])
def reorder_fields(
    db: DbSession,
    record_type: str,
    body: FieldOrder,
    record_types: RecordTypes,
    principal: Annotated[Principal, Depends(require("custom_fields.manage"))],
):
    try:
        return service.reorder_fields(db, principal, record_type, body.field_ids, record_types)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@router.get("", response_model=list[DefinitionRead])
def list_definitions(
    db: DbSession,
    principal: Annotated[Principal, Depends(require("custom_fields.read"))],
    record_type: str | None = None,
    include_inactive: bool = True,
):
    return service.list_definitions(db, record_type=record_type, include_inactive=include_inactive)


@router.post("", response_model=DefinitionRead, status_code=status.HTTP_201_CREATED)
def create_definition(
    db: DbSession,
    body: DefinitionCreate,
    record_types: RecordTypes,
    principal: Annotated[Principal, Depends(require("custom_fields.manage"))],
):
    try:
        return service.create_definition(db, principal, body, record_types)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@router.get("/{definition_id}", response_model=DefinitionRead)
def get_definition(
    db: DbSession,
    definition_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require("custom_fields.read"))],
):
    try:
        return service.get_definition(db, definition_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@router.patch("/{definition_id}", response_model=DefinitionRead)
def update_definition(
    db: DbSession,
    definition_id: uuid.UUID,
    body: DefinitionUpdate,
    principal: Annotated[Principal, Depends(require("custom_fields.manage"))],
):
    try:
        return service.update_definition(db, principal, definition_id, body)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@router.delete("/{definition_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_definition(
    db: DbSession,
    definition_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require("custom_fields.manage"))],
) -> Response:
    try:
        service.delete_definition(db, principal, definition_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
