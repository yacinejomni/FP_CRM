"""Audit log: who changed what and when, for every model using the `Audited` mixin.

Entries are written by session hooks in the same transaction as the change (listeners.py),
never through the after-commit event bus, so a committed change always has its entry.
This package never imports the features it audits (lint-imports contract)."""

from crm_core.audit import listeners  # noqa: F401  (registers the session hooks)
from crm_core.audit.router import router
from crm_core.modules import CRMModule

module = CRMModule(
    name="audit",
    label="Audit log",
    is_core=True,
    depends=["iam"],
    routers=[router],
    permissions={
        "audit.read": "View the audit log (every change to audited records, with values)",
    },
    default_roles={
        "manager": ["audit.read"],
    },
)
