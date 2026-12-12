"""Attachments: files on any record type with declared access (crm_core/records.py),
activities included. Bytes go to a FileStorage; downloads only go through the API, with the
same visibility check as the record."""

import hashlib
import logging
import unicodedata
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import BinaryIO

from sqlalchemy import select
from sqlalchemy.orm import Session

from crm_core.attachments.models import Attachment
from crm_core.attachments.storage import CHUNK_SIZE, FileStorage, StoredFileMissing
from crm_core.config import Settings
from crm_core.events import bus
from crm_core.iam.deps import Principal
from crm_core.records import RecordNotFound, ensure_visible

logger = logging.getLogger(__name__)

# The content type we store and serve is decided here, from the extension: never trusted
# from the browser. Extensions missing here are served as application/octet-stream.
CONTENT_TYPES = {
    "pdf": "application/pdf",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "heic": "image/heic",  # iPhone photos
    "heif": "image/heif",
    "txt": "text/plain",
    "csv": "text/csv",
    "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xls": "application/vnd.ms-excel",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "odt": "application/vnd.oasis.opendocument.text",
    "ods": "application/vnd.oasis.opendocument.spreadsheet",
}
# Refused even if listed in ATTACHMENT_ALLOWED_TYPES: a browser could run them.
NEVER_ALLOWED = frozenset(
    {
        "html",
        "htm",
        "xhtml",
        "shtml",
        "svg",
        "svgz",
        "xml",
        "js",
        "mjs",
        "php",
        "exe",
        "bat",
        "cmd",
        "sh",
        "ps1",
    }
)


class AttachmentNotFound(LookupError):
    pass


class FileTooLarge(ValueError):
    def __init__(self, max_bytes: int) -> None:
        super().__init__(f"The file is larger than the {max_bytes} bytes allowed")


class FileTypeNotAllowed(ValueError):
    def __init__(self, extension: str, allowed: list[str]) -> None:
        shown = f"'.{extension}' files" if extension else "Files without an extension"
        super().__init__(f"{shown} are not allowed. Allowed: {', '.join(allowed)}")


class EmptyFile(ValueError):
    pass


def allowed_types(settings: Settings) -> list[str]:
    return [t for t in settings.attachment_allowed_types_list if t not in NEVER_ALLOWED]


def clean_filename(name: str | None) -> str:
    """Keep only the last path segment, without control or reserved characters."""
    name = unicodedata.normalize("NFC", (name or "").replace("\\", "/")).rsplit("/", 1)[-1]
    name = "".join(c for c in name if c.isprintable() and c not in '"<>:|?*').strip()
    path = PurePosixPath(name)
    if len(name) > 255:
        name = path.stem[: 255 - len(path.suffix)] + path.suffix
    return name


def _extension(filename: str) -> str:
    return PurePosixPath(filename).suffix.lower().lstrip(".")


def add_attachment(
    db: Session,
    principal: Principal,
    storage: FileStorage,
    settings: Settings,
    record_type: str,
    record_id: uuid.UUID,
    filename: str | None,
    stream: BinaryIO,
) -> Attachment:
    ensure_visible(db, principal, record_type, record_id)
    name = clean_filename(filename)
    extension = _extension(name)
    allowed = allowed_types(settings)
    if extension not in allowed:
        raise FileTypeNotAllowed(extension, allowed)

    digest = hashlib.sha256()
    size = 0

    def chunks() -> Iterator[bytes]:
        nonlocal size
        while chunk := stream.read(CHUNK_SIZE):
            size += len(chunk)
            if size > settings.attachment_max_bytes:
                raise FileTooLarge(settings.attachment_max_bytes)  # storage drops the file
            digest.update(chunk)
            yield chunk

    key = f"{datetime.now(UTC):%Y/%m}/{uuid.uuid4().hex}"
    storage.save(key, chunks())
    if size == 0:
        storage.delete(key)
        raise EmptyFile("The file is empty")

    attachment = Attachment(
        record_type=record_type,
        record_id=record_id,
        filename=name,
        content_type=CONTENT_TYPES.get(extension, "application/octet-stream"),
        size_bytes=size,
        sha256=digest.hexdigest(),
        storage_key=key,
        created_by_id=principal.id,
    )
    db.add(attachment)
    try:
        db.commit()
    except Exception:
        db.rollback()
        storage.delete(key)  # no row, no file
        raise
    bus.emit(
        "attachment.created",
        id=attachment.id,
        record_type=record_type,
        record_id=record_id,
        by=principal.id,
    )
    return attachment


def list_attachments(
    db: Session, principal: Principal, record_type: str, record_id: uuid.UUID
) -> list[Attachment]:
    ensure_visible(db, principal, record_type, record_id)
    stmt = (
        select(Attachment)
        .where(
            Attachment.record_type == record_type,
            Attachment.record_id == record_id,
            Attachment.deleted_at.is_(None),
        )
        .order_by(Attachment.created_at.desc(), Attachment.id.desc())
    )
    return list(db.scalars(stmt))


def get_attachment(db: Session, principal: Principal, attachment_id: uuid.UUID) -> Attachment:
    """404 unless the attachment exists and its record is visible to the principal."""
    attachment = db.get(Attachment, attachment_id)
    if attachment is None or attachment.deleted_at is not None:
        raise AttachmentNotFound(attachment_id)
    try:
        ensure_visible(db, principal, attachment.record_type, attachment.record_id)
    except RecordNotFound as exc:
        raise AttachmentNotFound(attachment_id) from exc
    return attachment


def open_attachment(
    db: Session, principal: Principal, storage: FileStorage, attachment_id: uuid.UUID
) -> tuple[Attachment, Iterator[bytes]]:
    attachment = get_attachment(db, principal, attachment_id)
    try:
        return attachment, storage.open(attachment.storage_key)
    except StoredFileMissing:
        # The row exists but the file doesn't: storage and database restored apart?
        logger.error("Attachment %s: file %s missing", attachment.id, attachment.storage_key)
        raise


def delete_attachment(db: Session, principal: Principal, attachment_id: uuid.UUID) -> None:
    """Soft delete: the file stays in storage."""
    attachment = get_attachment(db, principal, attachment_id)
    attachment.soft_delete()
    db.commit()
    bus.emit(
        "attachment.deleted",
        id=attachment.id,
        record_type=attachment.record_type,
        record_id=attachment.record_id,
        by=principal.id,
    )
