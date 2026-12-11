"""The contract an external system implements, e.g. a future `modules/odoo`:

    class OdooAdapter:
        system = "odoo"
        record_types = frozenset({"contact", "deal"})

        def __init__(self, settings: Settings) -> None: ...
        def push(self, ctx: SyncContext, record: Any) -> str: ...
        def delete(self, ctx: SyncContext) -> None: ...

    module = CRMModule(name="odoo", ..., sync_adapters=[OdooAdapter])

The worker calls the adapter outside any request, with the record's state at that time.
Delivery is at least once, so `push` must be idempotent:

- `ctx.external_id` is None the first time: create the external record and return its id.
  Store `ctx.link_id` on it (it never changes) and look it up before creating, so a crash
  between "created" and "id saved" cannot create a duplicate.
- Otherwise update the external record with the current state and return its id.

Errors: raise `SyncError` for anything worth retrying (system down, timeout, a record this
one depends on not synced yet); `PermanentSyncError` to give up now (invalid data). Any
other exception is retried too, and logged with its traceback.

Dependencies: jobs are processed oldest first, but a dependency can still be missing (its
own job failed and waits for a retry). Use `ctx.require_external_id("contact", deal.contact_id)`:
it raises `SyncError`, so the deal's job is retried until the contact is synced.
"""

import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from crm_core.config import Settings
from crm_core.integrations.models import ExternalRef, LinkStatus


class SyncError(Exception):
    """Temporary failure: the job is retried later."""


class PermanentSyncError(SyncError):
    """Retrying cannot help: the job fails now."""


@dataclass
class SyncContext:
    db: Session
    system: str
    record_type: str
    record_id: uuid.UUID
    link_id: uuid.UUID  # our ExternalRef id: stable, safe to store in the external system
    external_id: str | None  # None until the first successful push

    def external_id_of(self, record_type: str, record_id: uuid.UUID | None) -> str | None:
        """The id of another record in this system, or None if it is not synced (yet)."""
        if record_id is None:
            return None
        return self.db.scalar(
            select(ExternalRef.external_id).where(
                ExternalRef.system == self.system,
                ExternalRef.record_type == record_type,
                ExternalRef.record_id == record_id,
                ExternalRef.sync_status != LinkStatus.DELETED,
            )
        )

    def require_external_id(self, record_type: str, record_id: uuid.UUID) -> str:
        """Like external_id_of(), but raises SyncError (retry later) when not synced yet."""
        external_id = self.external_id_of(record_type, record_id)
        if external_id is None:
            raise SyncError(f"{record_type} {record_id} is not synced to {self.system} yet")
        return external_id


class SyncAdapter(Protocol):
    def push(self, ctx: SyncContext, record: Any) -> str: ...

    def delete(self, ctx: SyncContext) -> None: ...


class SyncAdapterFactory(Protocol):
    """What modules register: an adapter class (system and record types readable without
    creating it, so loading the app never connects anywhere)."""

    system: str
    record_types: frozenset[str]

    def __call__(self, settings: Settings) -> SyncAdapter: ...
