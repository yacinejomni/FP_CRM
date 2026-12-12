"""Tags: labels on any record type whose owner declared `record_access` (crm_core/records.py).

Features owning taggable records depend on this package (`tagged_relationship`,
`filter_by_tags`), never the reverse (lint-imports contract)."""

from crm_core.modules import CRMModule
from crm_core.tags.router import router

module = CRMModule(
    name="tags",
    label="Tags",
    is_core=True,
    depends=["iam"],
    routers=[router],
    permissions={
        "tags.read": "View tags and the tags of records you can see",
        "tags.apply": "Add and remove tags on records you can see",
        "tags.manage": "Create, rename, recolour and delete tags",
    },
    default_roles={
        "manager": ["tags.*"],
        "agent": ["tags.read", "tags.apply"],
    },
)
