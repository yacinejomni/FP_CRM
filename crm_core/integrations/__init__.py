"""Integrations: links between core records and external systems, and a reliable sync.

- `ExternalRef`: a record's id in an external system (one per system).
- Outbox: a flush hook (listeners.py) queues a `SyncJob` in the same transaction as every
  change to an Audited record that a loaded adapter handles; `python -m crm_core.cli sync`
  (worker.py) sends them, with retries.
- Adapters (adapters.py) are provided by business modules (`CRMModule.sync_adapters`);
  this package never imports them, nor the features it syncs (lint-imports contract).
"""

from crm_core.integrations import listeners  # noqa: F401  (registers the flush hook)
from crm_core.integrations.router import router
from crm_core.modules import CRMModule

module = CRMModule(
    name="integrations",
    label="Integrations",
    is_core=True,
    depends=["iam"],
    routers=[router],
    permissions={
        "integrations.read": "View links to external systems and the sync queue",
    },
    # No default grants: admins only (the admin role has every permission).
)
