import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status

from crm_core.db import DbSession
from crm_core.iam.deps import Principal, require
from crm_core.records import RecordNotFound, UnknownRecordType
from crm_core.tags import service
from crm_core.tags.schemas import RecordTagsSet, TagCreate, TagRead, TagUpdate

router = APIRouter(prefix="/tags", tags=["tags"])

CanRead = Annotated[Principal, Depends(require("tags.read"))]
CanApply = Annotated[Principal, Depends(require("tags.apply"))]
CanManage = Annotated[Principal, Depends(require("tags.manage"))]

ERRORS = (service.TagNotFound, service.TagNameTaken, RecordNotFound, UnknownRecordType)


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, service.TagNotFound):
        return HTTPException(status_code=404, detail="Tag not found")
    if isinstance(exc, service.TagNameTaken):
        return HTTPException(status_code=409, detail=str(exc))
    # Unknown record type in the URL, or a record you cannot see: not found either way.
    return HTTPException(status_code=404, detail="Record not found")


@router.get("", response_model=list[TagRead])
def list_tags(db: DbSession, principal: CanRead, q: str | None = None):
    return service.list_tags(db, q)


@router.post("", response_model=TagRead, status_code=status.HTTP_201_CREATED)
def create_tag(db: DbSession, body: TagCreate, principal: CanManage):
    try:
        return service.create_tag(db, principal, body)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@router.patch("/{tag_id}", response_model=TagRead)
def update_tag(db: DbSession, tag_id: uuid.UUID, body: TagUpdate, principal: CanManage):
    try:
        return service.update_tag(db, principal, tag_id, body)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@router.delete("/{tag_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_tag(db: DbSession, tag_id: uuid.UUID, principal: CanManage) -> Response:
    """Also removes the tag from every record."""
    try:
        service.delete_tag(db, principal, tag_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- tags of one record ------------------------------------------------------------------


@router.get("/records/{record_type}/{record_id}", response_model=list[TagRead])
def record_tags(record_type: str, record_id: uuid.UUID, db: DbSession, principal: CanRead):
    try:
        return service.record_tags(db, principal, record_type, record_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@router.put("/records/{record_type}/{record_id}", response_model=list[TagRead])
def set_record_tags(
    record_type: str,
    record_id: uuid.UUID,
    body: RecordTagsSet,
    db: DbSession,
    principal: CanApply,
):
    """Replace the record's tags with exactly `tag_ids`."""
    try:
        return service.set_tags(db, principal, record_type, record_id, body.tag_ids)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@router.post("/records/{record_type}/{record_id}/{tag_id}", response_model=list[TagRead])
def add_record_tag(
    record_type: str, record_id: uuid.UUID, tag_id: uuid.UUID, db: DbSession, principal: CanApply
):
    """Adding a tag the record already has changes nothing."""
    try:
        return service.add_tag(db, principal, record_type, record_id, tag_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@router.delete(
    "/records/{record_type}/{record_id}/{tag_id}", status_code=status.HTTP_204_NO_CONTENT
)
def remove_record_tag(
    record_type: str, record_id: uuid.UUID, tag_id: uuid.UUID, db: DbSession, principal: CanApply
) -> Response:
    try:
        service.remove_tag(db, principal, record_type, record_id, tag_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
