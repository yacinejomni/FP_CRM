"""Module system: the heart of reusability.

Every feature (core or business) is a package exposing a ``module = CRMModule(...)``
object in its ``__init__.py``. The app loads the core modules plus whatever is listed in
the ENABLED_MODULES setting, so a new CRM project = same core + a different module list.
"""

import importlib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING

from fastapi import APIRouter
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from crm_core.integrations.adapters import SyncAdapterFactory
    from crm_core.records import VisibleIds

# Always loaded, in this order. Add new core features here (pipeline, activities, ...).
CORE_MODULE_PATHS: tuple[str, ...] = (
    "crm_core.iam",
    "crm_core.audit",
    "crm_core.custom_fields",
    "crm_core.tags",
    "crm_core.contacts",
    "crm_core.pipeline",
    "crm_core.activities",
    "crm_core.attachments",
    "crm_core.integrations",
)

# Business modules live in this top-level package: modules/<name>/__init__.py
BUSINESS_MODULES_PACKAGE = "modules"


@dataclass
class CRMModule:
    name: str
    label: str
    version: str = "0.1.0"
    is_core: bool = False
    depends: list[str] = field(default_factory=list)
    routers: list[APIRouter] = field(default_factory=list)
    # Permission code -> human description, e.g. {"contacts.read": "View contacts"}
    permissions: dict[str, str] = field(default_factory=dict)
    # Default grants per role name; wildcards allowed: {"manager": ["contacts.*"]}
    default_roles: dict[str, list[str]] = field(default_factory=dict)
    # Record types this module owns that accept custom fields: {"contact": "Contact"}.
    # Its service must validate `custom_data` with custom_fields.service.clean_custom_data().
    record_types: dict[str, str] = field(default_factory=dict)
    # Called once at app startup, e.g. to subscribe to events.
    on_load: Callable[[], None] | None = None
    # Called by `seed` (after permissions and roles), in dependency order, to create default
    # data such as the default pipeline. Must be idempotent: seed can run many times.
    on_seed: Callable[[Session], None] | None = None
    # External systems this module syncs with: adapter classes implementing
    # crm_core.integrations.adapters.SyncAdapter (e.g. a future modules/odoo).
    sync_adapters: list["SyncAdapterFactory"] = field(default_factory=list)
    # Who can see the records of each type this module owns, so tags, activities and
    # attachments can point to them: {"contact": visible_ids}, where visible_ids(principal)
    # returns a SELECT of the visible ids (see crm_core/records.py).
    record_access: dict[str, "VisibleIds"] = field(default_factory=dict)


class ModuleLoadError(RuntimeError):
    pass


# Sync adapters of the modules loaded by the last load_modules() call (API, CLI, Alembic and
# tests all call it), read by the integrations flush hook and the sync worker.
_active_sync_adapters: Mapping[str, "SyncAdapterFactory"] = MappingProxyType({})


def active_sync_adapters() -> Mapping[str, "SyncAdapterFactory"]:
    """system name -> adapter class, for the loaded modules."""
    return _active_sync_adapters


# Same idea for record access (crm_core/records.py).
_active_record_access: Mapping[str, "VisibleIds"] = MappingProxyType({})


def active_record_access() -> Mapping[str, "VisibleIds"]:
    """record type -> visible ids function, for the loaded modules."""
    return _active_record_access


def _import_module_object(path: str) -> CRMModule:
    try:
        package = importlib.import_module(path)
    except ModuleNotFoundError as exc:
        # Only translate "this module does not exist", not errors raised inside it.
        if exc.name and path.startswith(exc.name):
            raise ModuleLoadError(f"Module package '{path}' not found") from exc
        raise
    module = getattr(package, "module", None)
    if not isinstance(module, CRMModule):
        raise ModuleLoadError(f"'{path}' must define `module = CRMModule(...)` in __init__.py")
    return module


def _sort_by_dependencies(modules: dict[str, CRMModule]) -> list[CRMModule]:
    ordered: list[CRMModule] = []
    visiting: set[str] = set()
    done: set[str] = set()

    def visit(name: str) -> None:
        if name in done:
            return
        if name in visiting:
            raise ModuleLoadError(f"Circular module dependency involving '{name}'")
        visiting.add(name)
        for dep in modules[name].depends:
            if dep in modules:  # missing dependencies are reported by load_modules()
                visit(dep)
        visiting.discard(name)
        done.add(name)
        ordered.append(modules[name])

    for name in modules:
        visit(name)
    return ordered


def sort_by_dependencies(modules: Iterable[CRMModule]) -> list[CRMModule]:
    """Return the modules so that each comes after the modules it depends on."""
    return _sort_by_dependencies({m.name: m for m in modules})


def load_modules(enabled: Iterable[str]) -> list[CRMModule]:
    """Import core + enabled business modules (which also registers their SQLAlchemy
    models) and return them sorted so dependencies come first."""
    paths = [*CORE_MODULE_PATHS, *(f"{BUSINESS_MODULES_PACKAGE}.{n}" for n in enabled)]
    loaded: dict[str, CRMModule] = {}
    for path in paths:
        module = _import_module_object(path)
        if module.name in loaded:
            raise ModuleLoadError(f"Duplicate module name '{module.name}' ({path})")
        loaded[module.name] = module

    for module in loaded.values():
        missing = [dep for dep in module.depends if dep not in loaded]
        if missing:
            raise ModuleLoadError(
                f"Module '{module.name}' depends on {missing}, which are not enabled"
            )
    all_record_types(loaded.values())  # fail at startup on a duplicate record type
    global _active_sync_adapters, _active_record_access
    _active_sync_adapters = MappingProxyType(all_sync_adapters(loaded.values()))
    _active_record_access = MappingProxyType(all_record_access(loaded.values()))
    return _sort_by_dependencies(loaded)


def all_permissions(modules: Iterable[CRMModule]) -> dict[str, tuple[str, str]]:
    """code -> (description, module name)"""
    result: dict[str, tuple[str, str]] = {}
    for module in modules:
        for code, description in module.permissions.items():
            if code in result:
                raise ModuleLoadError(f"Permission '{code}' declared twice")
            result[code] = (description, module.name)
    return result


def all_record_types(modules: Iterable[CRMModule]) -> dict[str, str]:
    """record type -> label, for every record type declared by the given modules."""
    result: dict[str, str] = {}
    owners: dict[str, str] = {}
    for module in modules:
        for record_type, label in module.record_types.items():
            if record_type in result:
                raise ModuleLoadError(
                    f"Record type '{record_type}' declared by both "
                    f"'{owners[record_type]}' and '{module.name}'"
                )
            result[record_type] = label
            owners[record_type] = module.name
    return result


def all_sync_adapters(modules: Iterable[CRMModule]) -> dict[str, "SyncAdapterFactory"]:
    """system name -> adapter class; one adapter per external system."""
    result: dict[str, SyncAdapterFactory] = {}
    owners: dict[str, str] = {}
    for module in modules:
        for adapter in module.sync_adapters:
            if adapter.system in result:
                raise ModuleLoadError(
                    f"Sync adapter for '{adapter.system}' registered by both "
                    f"'{owners[adapter.system]}' and '{module.name}'"
                )
            result[adapter.system] = adapter
            owners[adapter.system] = module.name
    return result


def all_record_access(modules: Iterable[CRMModule]) -> dict[str, "VisibleIds"]:
    """record type -> visible ids function; one owner per record type."""
    result: dict[str, VisibleIds] = {}
    owners: dict[str, str] = {}
    for module in modules:
        for record_type, access in module.record_access.items():
            if record_type in result:
                raise ModuleLoadError(
                    f"Access to record type '{record_type}' declared by both "
                    f"'{owners[record_type]}' and '{module.name}'"
                )
            result[record_type] = access
            owners[record_type] = module.name
    return result
