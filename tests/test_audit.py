import argparse
import json
import uuid
from contextlib import nullcontext
from datetime import UTC, date, datetime, time
from decimal import Decimal
from enum import IntEnum, StrEnum

import pytest
from sqlalchemy import JSON, delete, insert, select, update

from crm_core import cli
from crm_core.audit import listeners
from crm_core.audit.errors import AuditError, AuditSerializationError
from crm_core.audit.listeners import is_secret, to_json
from crm_core.audit.models import AuditLog
from crm_core.contacts.models import Contact
from crm_core.iam.models import User
from crm_core.mixins import Audited, audited_models, record_type_of
from tests.conftest import auth


def entries(db, record_id) -> list[AuditLog]:
    stmt = (
        select(AuditLog)
        .where(AuditLog.record_id == uuid.UUID(str(record_id)))
        .order_by(AuditLog.occurred_at, AuditLog.id)
    )
    return list(db.scalars(stmt))


# --- what is recorded ------------------------------------------------------------------------


def test_contact_create_update_delete(client, db, make_user):
    define = {"record_type": "contact", "key": "source", "label": "Source", "field_type": "text"}
    client.post("/api/custom-fields", headers=auth(make_user("admin")), json=define)
    manager = make_user("manager")
    h = auth(manager)
    contact = client.post(
        "/api/contacts",
        headers=h,
        json={"first_name": "Sami", "last_name": "Ben Ali", "email": "sami@example.com"},
    ).json()
    url = f"/api/contacts/{contact['id']}"

    [created] = entries(db, contact["id"])
    assert (created.record_type, created.action, created.source) == ("contact", "create", "api")
    assert created.actor_id == manager.id
    assert created.changes["name"] == {"old": None, "new": "Sami Ben Ali"}
    assert created.changes["kind"] == {"old": None, "new": "person"}
    assert created.changes["owner_id"] == {"old": None, "new": str(manager.id)}
    assert not {"id", "created_at", "updated_at"} & set(created.changes)

    # Only fields that really changed; the same email again is not a change.
    client.patch(url, headers=h, json={"city": "Tunis", "email": "sami@example.com"})
    update_entry = entries(db, contact["id"])[-1]
    assert update_entry.action == "update"
    assert update_entry.changes == {"city": {"old": None, "new": "Tunis"}}

    client.patch(url, headers=h, json={"city": "Tunis"})  # nothing changed: no entry
    assert len(entries(db, contact["id"])) == 2

    client.patch(url, headers=h, json={"custom_data": {"source": "web"}})
    assert entries(db, contact["id"])[-1].changes == {
        "custom_data.source": {"old": None, "new": "web"}
    }

    client.delete(url, headers=h)
    deleted = entries(db, contact["id"])[-1]
    assert deleted.action == "delete"
    assert set(deleted.changes) == {"deleted_at"}
    assert deleted.changes["deleted_at"]["old"] is None
    assert datetime.fromisoformat(deleted.changes["deleted_at"]["new"]).tzinfo is not None


def test_every_value_type_is_serialised(client, db, make_user):
    admin = auth(make_user("admin"))
    for key, field_type in (("deposit", "number"), ("financed", "boolean"), ("signed_on", "date")):
        body = {"record_type": "deal", "key": key, "label": key, "field_type": field_type}
        assert client.post("/api/custom-fields", headers=admin, json=body).status_code == 201
    h = auth(make_user("manager"))
    contact = client.post("/api/contacts", headers=h, json={"name": "Leila"}).json()
    pipeline = client.get("/api/pipelines", headers=h).json()[0]
    won = next(s["id"] for s in pipeline["stages"] if s["is_won"])

    deal = client.post(
        "/api/deals",
        headers=h,
        json={
            "title": "Villa",
            "value": "1500.5",  # Decimal
            "currency": "eur",
            "contact_id": contact["id"],  # UUID
            "expected_close_date": "2027-01-15",  # date
            "custom_data": {"deposit": 1000.5, "financed": True, "signed_on": "2026-12-01"},
        },
    ).json()
    created = entries(db, deal["id"])[0].changes
    assert created["value"] == {"old": None, "new": "1500.50"}
    assert created["contact_id"] == {"old": None, "new": contact["id"]}
    assert created["expected_close_date"] == {"old": None, "new": "2027-01-15"}
    assert created["status"] == {"old": None, "new": "open"}  # enum -> its value
    assert created["currency"] == {"old": None, "new": "EUR"}
    assert created["custom_data.deposit"] == {"old": None, "new": 1000.5}
    assert created["custom_data.financed"] == {"old": None, "new": True}
    assert created["custom_data.signed_on"] == {"old": None, "new": "2026-12-01"}
    assert "lost_reason" not in created and "closed_at" not in created  # None on create

    client.post(f"/api/deals/{deal['id']}/move", headers=h, json={"stage_id": won})
    moved = entries(db, deal["id"])[-1].changes
    assert moved["status"] == {"old": "open", "new": "won"}
    assert moved["stage_id"] == {"old": deal["stage_id"], "new": won}
    closed_at = datetime.fromisoformat(moved["closed_at"]["new"])  # datetime, timezone-aware
    assert moved["closed_at"]["old"] is None and closed_at.tzinfo is not None

    client.patch(
        f"/api/deals/{deal['id']}", headers=h, json={"expected_close_date": None, "value": None}
    )
    assert entries(db, deal["id"])[-1].changes == {  # back to None
        "expected_close_date": {"old": "2027-01-15", "new": None},
        "value": {"old": "1500.50", "new": None},
    }
    # Stored as real JSON: the API returns exactly what was recorded.
    history = client.get(f"/api/audit/deal/{deal['id']}", headers=admin).json()["items"]
    assert history[-1]["changes"] == created


class Color(StrEnum):
    RED = "red"


class Level(IntEnum):
    HIGH = 3


def test_to_json_handles_every_supported_type():
    some_id = uuid.uuid4()
    assert to_json(None, "x") is None
    assert to_json("a", "x") == "a"
    assert to_json(True, "x") is True
    assert to_json(7, "x") == 7
    assert to_json(1.5, "x") == 1.5
    assert to_json(Decimal("1500.50"), "x") == "1500.50"
    assert to_json(date(2026, 12, 9), "x") == "2026-12-09"
    assert to_json(datetime(2026, 12, 9, 10, 30, tzinfo=UTC), "x") == "2026-12-09T10:30:00+00:00"
    assert to_json(time(9, 15), "x") == "09:15:00"
    assert to_json(some_id, "x") == str(some_id)
    assert to_json(Color.RED, "x") == "red"
    assert to_json(Level.HIGH, "x") == 3
    assert to_json({"a": [Decimal("1"), (some_id,)]}, "x") == {"a": ["1", [str(some_id)]]}
    json.dumps(to_json({"d": date.today(), "n": None}, "x"))  # always JSON-safe


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (object(), r"deal\.custom_data\.x: unsupported value type object"),
        (float("nan"), r"deal\.custom_data\.x: non-finite number"),
        (Decimal("Infinity"), r"deal\.custom_data\.x: non-finite decimal"),
        ({1: "a"}, r"deal\.custom_data\.x: non-string key 1"),
        (b"raw", r"deal\.custom_data\.x: unsupported value type bytes"),
    ],
)
def test_to_json_rejects_unknown_values_clearly(value, message):
    with pytest.raises(AuditSerializationError, match=message):
        to_json(value, "deal.custom_data.x")


def test_every_audited_column_type_is_supported():
    """A new column type nobody taught to_json() fails here, not in production."""
    supported = (str, int, float, bool, Decimal, date, datetime, time, uuid.UUID, dict, list)
    for model in audited_models():
        for column in model.__table__.columns:
            if isinstance(column.type, JSON):
                continue  # JSON values (dict/list/str/number/bool/null): walked by to_json()
            python_type = column.type.python_type
            assert issubclass(python_type, supported) or issubclass(python_type, StrEnum), (
                f"{model.__name__}.{column.name}: {python_type} is not handled by to_json()"
            )


def test_unserialisable_value_refuses_the_change(db, make_user):
    owner = make_user()
    contact = Contact(name="Typed", owner_id=owner.id)
    db.add(contact)
    db.commit()

    contact.custom_data = {"bad": object()}
    with pytest.raises(AuditSerializationError, match=r"contact\.custom_data\.bad"):
        db.commit()
    db.rollback()
    assert db.get(Contact, contact.id).custom_data == {}  # nothing saved
    assert [e.action for e in entries(db, contact.id)] == ["create"]


def test_audit_failure_is_a_clear_500_and_saves_nothing(client, db, make_user, monkeypatch):
    h = auth(make_user("manager"))
    contact = client.post("/api/contacts", headers=h, json={"name": "Kept"}).json()

    def broken(value, where):
        raise AuditSerializationError(f"Cannot audit {where}: simulated")

    monkeypatch.setattr(listeners, "to_json", broken)
    res = client.patch(f"/api/contacts/{contact['id']}", headers=h, json={"city": "Sfax"})
    assert res.status_code == 500
    assert res.json() == {
        "detail": "The change was not saved: it could not be recorded in the audit log."
    }
    monkeypatch.undo()
    db.rollback()  # the real get_db closes the session; the shared test session must reset

    assert client.get(f"/api/contacts/{contact['id']}", headers=h).json()["city"] is None
    assert len(entries(db, contact["id"])) == 1


# --- secrets ---------------------------------------------------------------------------------


def test_passwords_are_never_stored(client, db, make_user):
    admin = auth(make_user("admin"))
    agent_role = next(
        r for r in client.get("/api/roles", headers=admin).json() if r["name"] == "agent"
    )
    user = client.post(
        "/api/users",
        headers=admin,
        json={
            "email": "new@example.com",
            "full_name": "New Agent",
            "password": "first-pass-123",
            "role_ids": [agent_role["id"]],
        },
    ).json()
    created = entries(db, user["id"])[0]
    assert created.record_type == "user"
    assert created.changes["hashed_password"] == {"redacted": True}
    assert created.changes["email"] == {"old": None, "new": "new@example.com"}
    assert created.changes["roles"] == {"added": [agent_role["id"]], "removed": []}

    client.patch(f"/api/users/{user['id']}", headers=admin, json={"password": "second-pass-456"})
    assert entries(db, user["id"])[-1].changes == {"hashed_password": {"redacted": True}}

    stored = json.dumps([e.changes for e in db.scalars(select(AuditLog))])
    hashed = db.get(User, uuid.UUID(user["id"])).hashed_password
    for secret in ("first-pass-123", "second-pass-456", hashed, "$argon2"):
        assert secret not in stored


def test_secret_like_names_are_always_redacted():
    class Thing(Audited):
        __audit_exclude__ = frozenset({"pin_code"})

    for name in ("pin_code", "api_key", "reset_token", "client_secret", "password_hint"):
        assert is_secret(Thing, name), name
    assert not is_secret(Thing, "name")


def test_role_permission_changes_are_recorded(client, db, make_user):
    admin = auth(make_user("admin"))
    role = client.post(
        "/api/roles", headers=admin, json={"name": "auditor", "permissions": ["contacts.read"]}
    ).json()
    assert entries(db, role["id"])[0].changes["permissions"] == {
        "added": ["contacts.read"],
        "removed": [],
    }
    client.put(
        f"/api/roles/{role['id']}/permissions", headers=admin, json={"permissions": ["deals.read"]}
    )
    assert entries(db, role["id"])[-1].changes == {
        "permissions": {"added": ["deals.read"], "removed": ["contacts.read"]}
    }


# --- who --------------------------------------------------------------------------------------


def test_direct_session_writes_are_recorded_as_system(db, make_user):
    owner = make_user()
    contact = Contact(name="Imported", owner_id=owner.id)
    db.add(contact)
    db.commit()
    [entry] = entries(db, contact.id)
    assert (entry.actor_id, entry.source) == (None, "system")


def test_cli_changes_are_recorded_without_a_user(db, monkeypatch):
    # Run the real `demo` command on the test session.
    monkeypatch.setattr(cli, "get_session_factory", lambda: lambda: nullcontext(db))
    cli.cmd_demo(argparse.Namespace(contacts=2, deals=2))

    demo = list(db.scalars(select(AuditLog).where(AuditLog.source == "cli:demo")))
    assert {e.record_type for e in demo} >= {"user", "contact", "deal"}
    assert all(e.actor_id is None for e in demo)


# --- transaction ------------------------------------------------------------------------------


def test_entry_is_written_in_the_same_transaction(db, make_user):
    owner = make_user()
    savepoint = db.begin_nested()
    contact = Contact(name="Ghost", owner_id=owner.id)
    db.add(contact)
    db.flush()
    assert [e.action for e in entries(db, contact.id)] == ["create"]  # same flush, no commit

    savepoint.rollback()
    assert entries(db, contact.id) == []  # rolled back together with the change
    assert db.get(Contact, contact.id) is None


def test_bulk_statements_on_audited_models_are_refused(db):
    statements = [
        update(Contact).values(city="X"),
        delete(Contact),
        insert(Contact).values(name="Bulk"),
        delete(AuditLog),
    ]
    for statement in statements:
        with pytest.raises(AuditError, match="bypass the audit log"):
            db.execute(statement)
        db.rollback()


def test_audit_entries_cannot_be_changed(client, db, make_user):
    h = auth(make_user("manager"))
    contact = client.post("/api/contacts", headers=h, json={"name": "X"}).json()
    [entry] = entries(db, contact["id"])

    entry.source = "forged"
    with pytest.raises(AuditError, match="cannot be modified"):
        db.flush()
    db.rollback()
    db.delete(entries(db, contact["id"])[0])
    with pytest.raises(AuditError, match="cannot be deleted"):
        db.flush()
    db.rollback()

    admin = auth(make_user("admin"))
    url = f"/api/audit/contact/{contact['id']}"
    assert client.delete(url, headers=admin).status_code == 405
    assert client.patch(url, headers=admin, json={}).status_code == 405
    assert client.post("/api/audit", headers=admin, json={}).status_code == 405
    assert entries(db, contact["id"])[0].source == "api"


# --- API ---------------------------------------------------------------------------------------


def test_permissions(client, make_user):
    contact_id = uuid.uuid4()
    urls = ["/api/audit", "/api/audit/record-types", f"/api/audit/contact/{contact_id}"]
    for url in urls:
        assert client.get(url, headers=auth(make_user("agent"))).status_code == 403
        assert client.get(url, headers=auth(make_user("manager"))).status_code == 200
        assert client.get(url, headers=auth(make_user("admin"))).status_code == 200


def test_filters_and_record_history(client, make_user):
    first, second = make_user("manager"), make_user("manager")
    h1, h2 = auth(first), auth(second)
    mine = client.post("/api/contacts", headers=h1, json={"name": "First"}).json()
    client.patch(f"/api/contacts/{mine['id']}", headers=h1, json={"city": "Sousse"})
    theirs = client.post("/api/contacts", headers=h2, json={"name": "Second"}).json()
    client.delete(f"/api/contacts/{theirs['id']}", headers=h2)

    def search(**params):
        res = client.get("/api/audit", headers=h1, params=params)
        assert res.status_code == 200, res.text
        return res.json()

    by_first = search(record_type="contact", actor_id=str(first.id))
    assert [(e["action"], e["record_id"]) for e in by_first["items"]] == [
        ("update", mine["id"]),  # newest first
        ("create", mine["id"]),
    ]
    assert by_first["items"][0]["actor"] == {
        "id": str(first.id),
        "full_name": first.full_name,
        "email": first.email,
    }

    deletes = search(record_type="contact", action="delete")["items"]
    assert [e["record_id"] for e in deletes] == [theirs["id"]]
    assert search(source="cli:demo")["total"] == 0

    # Date range: `since` inclusive, `until` exclusive.
    second_created = next(
        e for e in search(record_id=theirs["id"])["items"] if e["action"] == "create"
    )
    since = search(record_type="contact", since=second_created["occurred_at"])
    assert {e["record_id"] for e in since["items"]} == {theirs["id"]}
    until = search(record_type="contact", until=second_created["occurred_at"])
    assert {e["record_id"] for e in until["items"]} == {mine["id"]}

    # One record's history, paginated.
    url = f"/api/audit/contact/{mine['id']}"
    history = client.get(url, headers=h1, params={"size": 1, "page": 2}).json()
    assert history["total"] == 2
    assert [e["action"] for e in history["items"]] == ["create"]
    assert client.get(f"/api/audit/deal/{mine['id']}", headers=h1).json()["total"] == 0

    # System changes (seed) have no actor.
    system = search(source="system", record_type="pipeline")["items"]
    assert system and all(e["actor"] is None and e["actor_id"] is None for e in system)


def test_record_types(client, make_user):
    res = client.get("/api/audit/record-types", headers=auth(make_user("manager")))
    assert set(res.json()) >= {
        "contact",
        "deal",
        "pipeline",
        "pipeline_stage",
        "custom_field",
        "user",
        "role",
    }
    assert "audit_log" not in res.json()


def test_audited_record_types_are_unique():
    types = [record_type_of(model) for model in audited_models()]
    assert len(types) == len(set(types)), types
