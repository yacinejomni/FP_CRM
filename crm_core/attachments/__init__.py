"""Attachments: files on any record type with declared access (crm_core/records.py),
activities included. Stored through a FileStorage (local folder for now); never imports
the features owning the records, nor activities (lint-imports contract)."""

from crm_core.attachments.router import router
from crm_core.modules import CRMModule

module = CRMModule(
    name="attachments",
    label="Attachments",
    is_core=True,
    depends=["iam"],
    routers=[router],
    permissions={
        "attachments.read": "View and download files on records you can see",
        "attachments.create": "Upload files to records you can see",
        "attachments.delete": "Delete files",
    },
    default_roles={
        "manager": ["attachments.*"],
        "agent": ["attachments.read", "attachments.create"],
    },
)
