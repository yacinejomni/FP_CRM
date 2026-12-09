"""Custom fields: admin-defined fields per record type, stored in `custom_data` and
validated by `service.clean_custom_data()`. Record types are declared by the modules that
own them (`CRMModule.record_types`); this package never imports those modules."""

from crm_core.custom_fields.router import router
from crm_core.modules import CRMModule

module = CRMModule(
    name="custom_fields",
    label="Custom fields",
    is_core=True,
    depends=["iam"],
    routers=[router],
    permissions={
        "custom_fields.read": "View custom field definitions (to build forms)",
        "custom_fields.manage": "Create, edit and delete custom fields",
    },
    # custom_fields.manage is not granted by default: only the admin role has it.
    default_roles={
        "manager": ["custom_fields.read"],
        "agent": ["custom_fields.read"],
    },
)
