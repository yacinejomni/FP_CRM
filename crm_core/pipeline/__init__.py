"""Pipeline: pipelines, stages, deals and their stage history (sales funnel / kanban).
Follows the contacts pattern: models.py -> schemas.py -> service.py -> router.py."""

from crm_core.modules import CRMModule
from crm_core.pipeline import service
from crm_core.pipeline.models import DEAL_RECORD_TYPE
from crm_core.pipeline.router import deals_router, pipelines_router

module = CRMModule(
    name="pipeline",
    label="Pipeline",
    is_core=True,
    depends=["iam", "custom_fields", "contacts", "tags"],
    routers=[pipelines_router, deals_router],
    permissions={
        "pipelines.read": "View pipelines and their stages",
        "pipelines.manage": "Create and edit pipelines and stages",
        "deals.read": "View deals",
        "deals.create": "Create deals",
        "deals.update": "Edit deals and move them between stages",
        "deals.delete": "Delete deals",
        "deals.view_all": "See every deal, not only your own",
        "deals.assign": "Assign deals to other users",
    },
    default_roles={
        "manager": ["pipelines.*", "deals.*"],
        "agent": ["pipelines.read", "deals.read", "deals.create", "deals.update"],
    },
    record_types={DEAL_RECORD_TYPE: "Deal"},
    record_access={DEAL_RECORD_TYPE: service.visible_ids},
    on_seed=service.ensure_default_pipeline,
)
