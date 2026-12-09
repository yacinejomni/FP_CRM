import pytest

from crm_core.iam import service as iam_service
from crm_core.modules import (
    CRMModule,
    ModuleLoadError,
    _sort_by_dependencies,
    all_record_types,
    load_modules,
)


def test_core_and_enabled_modules_load_in_dependency_order():
    names = [m.name for m in load_modules(["real_estate"])]
    assert names == ["iam", "custom_fields", "contacts", "pipeline", "real_estate"]


def test_unknown_module_fails_clearly():
    with pytest.raises(ModuleLoadError, match="not found"):
        load_modules(["does_not_exist"])


def test_circular_dependency_is_detected():
    a = CRMModule(name="a", label="A", depends=["b"])
    b = CRMModule(name="b", label="B", depends=["a"])
    with pytest.raises(ModuleLoadError, match="Circular"):
        _sort_by_dependencies({"a": a, "b": b})


def test_modules_endpoint(client):
    names = [m["name"] for m in client.get("/api/modules").json()]
    assert names == ["iam", "custom_fields", "contacts", "pipeline", "real_estate"]


def test_seed_hooks_run_in_dependency_order(db):
    calls = []
    a = CRMModule(name="a", label="A", depends=["b"], on_seed=lambda _db: calls.append("a"))
    b = CRMModule(name="b", label="B", on_seed=lambda _db: calls.append("b"))
    iam_service.seed(db, [a, b])
    assert calls == ["b", "a"]


def test_record_types_are_unique_across_modules():
    a = CRMModule(name="a", label="A", record_types={"thing": "Thing"})
    b = CRMModule(name="b", label="B", record_types={"thing": "Other thing"})
    assert all_record_types([a]) == {"thing": "Thing"}
    with pytest.raises(ModuleLoadError, match="'thing' declared by both 'a' and 'b'"):
        all_record_types([a, b])
