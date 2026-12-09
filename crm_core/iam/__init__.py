"""IAM: users, authentication (JWT), roles and permissions."""

from crm_core.iam.router import auth_router, roles_router, users_router
from crm_core.modules import CRMModule

module = CRMModule(
    name="iam",
    label="Users & permissions",
    is_core=True,
    routers=[auth_router, users_router, roles_router],
    permissions={
        "users.read": "View users",
        "users.manage": "Create and edit users",
        "roles.read": "View roles and permissions",
        "roles.manage": "Create roles and change their permissions",
    },
    default_roles={
        "manager": ["users.read", "roles.read"],
    },
)
