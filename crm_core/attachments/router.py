import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Response, UploadFile, status
from fastapi.responses import StreamingResponse

from crm_core.attachments import service
from crm_core.attachments.schemas import AttachmentRead
from crm_core.attachments.storage import Storage, StoredFileMissing
from crm_core.config import AppSettings
from crm_core.db import DbSession
from crm_core.iam.deps import Principal, require
from crm_core.records import RecordNotFound, UnknownRecordType

router = APIRouter(prefix="/attachments", tags=["attachments"])

CanRead = Annotated[Principal, Depends(require("attachments.read"))]

ERRORS = (
    service.AttachmentNotFound,
    service.FileTooLarge,
    service.FileTypeNotAllowed,
    service.EmptyFile,
    StoredFileMissing,
    RecordNotFound,
    UnknownRecordType,
)


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, service.FileTooLarge):
        return HTTPException(status_code=413, detail=str(exc))
    if isinstance(exc, service.FileTypeNotAllowed):
        return HTTPException(status_code=415, detail=str(exc))
    if isinstance(exc, service.EmptyFile):
        return HTTPException(status_code=422, detail=str(exc))
    if isinstance(exc, service.AttachmentNotFound):
        return HTTPException(status_code=404, detail="Attachment not found")
    if isinstance(exc, StoredFileMissing):
        return HTTPException(status_code=404, detail="The file is missing from storage")
    return HTTPException(status_code=404, detail="Record not found")


def _content_disposition(filename: str) -> str:
    fallback = "".join(c for c in filename if c.isascii() and c not in '"\\') or "download"
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename)}"


@router.post(
    "/records/{record_type}/{record_id}",
    response_model=AttachmentRead,
    status_code=status.HTTP_201_CREATED,
)
def upload(
    record_type: str,
    record_id: uuid.UUID,
    file: UploadFile,
    db: DbSession,
    storage: Storage,
    settings: AppSettings,
    principal: Annotated[Principal, Depends(require("attachments.create"))],
):
    """Multipart upload (field `file`). Size and type limits: ATTACHMENT_MAX_BYTES,
    ATTACHMENT_ALLOWED_TYPES (413 / 415)."""
    try:
        return service.add_attachment(
            db, principal, storage, settings, record_type, record_id, file.filename, file.file
        )
    except ERRORS as exc:
        raise _http_error(exc) from exc


@router.get("/records/{record_type}/{record_id}", response_model=list[AttachmentRead])
def list_attachments(record_type: str, record_id: uuid.UUID, db: DbSession, principal: CanRead):
    """A record's files, newest first."""
    try:
        return service.list_attachments(db, principal, record_type, record_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc


@router.get("/{attachment_id}/download", response_class=StreamingResponse)
def download(attachment_id: uuid.UUID, db: DbSession, storage: Storage, principal: CanRead):
    """Always sent as a download (never displayed by the browser)."""
    try:
        attachment, chunks = service.open_attachment(db, principal, storage, attachment_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc
    return StreamingResponse(
        chunks,
        media_type=attachment.content_type,
        headers={
            "Content-Disposition": _content_disposition(attachment.filename),
            "Content-Length": str(attachment.size_bytes),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.delete("/{attachment_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete(
    attachment_id: uuid.UUID,
    db: DbSession,
    principal: Annotated[Principal, Depends(require("attachments.delete"))],
) -> Response:
    try:
        service.delete_attachment(db, principal, attachment_id)
    except ERRORS as exc:
        raise _http_error(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
