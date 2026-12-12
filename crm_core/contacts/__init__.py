"""Contacts: people and companies. This package is the reference pattern for every
feature: models.py -> schemas.py -> service.py -> router.py -> CRMModule here."""

from crm_core.contacts import service
from crm_core.contacts.models import CONTACT_RECORD_TYPE
from crm_core.contacts.router import router
from crm_core.modules import CRMModule

module = CRMModule(
    name="contacts",
    label="Contacts",
    is_core=True,
    depends=["iam", "custom_fields", "tags"],
    routers=[router],
    permissions={
        "contacts.read": "View contacts",
        "contacts.create": "Create contacts",
        "contacts.update": "Edit contacts",
        "contacts.delete": "Delete contacts",
        "contacts.view_all": "See every contact, not only your own",
        "contacts.assign": "Assign contacts to other users",
    },
    default_roles={
        "manager": ["contacts.*"],
        "agent": ["contacts.read", "contacts.create", "contacts.update"],
    },
    record_types={CONTACT_RECORD_TYPE: "Contact"},
    record_access={CONTACT_RECORD_TYPE: service.visible_ids},
)
