"""Activities: notes, tasks, calls and meetings, linked to any record type with declared
access (crm_core/records.py). Never imports the features owning those records."""

from crm_core.activities import service
from crm_core.activities.models import ACTIVITY_RECORD_TYPE
from crm_core.activities.router import router
from crm_core.modules import CRMModule

module = CRMModule(
    name="activities",
    label="Activities",
    is_core=True,
    depends=["iam"],
    routers=[router],
    permissions={
        "activities.read": "View activities on records you can see, or assigned to you",
        "activities.create": "Create notes, tasks, calls and meetings",
        "activities.update": "Edit, complete and reopen activities",
        "activities.delete": "Delete activities",
        "activities.view_all": "See every activity, whatever its record or assignee",
        "activities.assign": "Assign activities to other users",
    },
    default_roles={
        "manager": ["activities.*"],
        "agent": ["activities.read", "activities.create", "activities.update"],
    },
    # Attachments can be put on activities.
    record_access={ACTIVITY_RECORD_TYPE: service.visible_ids},
)
