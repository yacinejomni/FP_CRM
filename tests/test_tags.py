import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from sqlalchemy import event, func, select

from crm_core.audit.models import AuditLog
from crm_core.events import bus
from crm_core.modules import CRMModule, ModuleLoadError, all_record_access
from crm_core.records import record_types
from crm_core.tags.models import Tagging
from tests.conftest import auth


@pytest.fixture
def manager(make_user) -> dict[str, str]:
    return auth(make_user("manager"))


@pytest.fixture
def agent(make_user) -> dict[str, str]:
    return auth(make_user("agent"))


@pytest.fixture
def events(monkeypatch) -> list:
    received: list = []
    monkeypatch.setattr(bus, "_subscriptions", list(bus._subscriptions))
    bus.subscribe("*", received.append)
    return received


def new_tag(client, headers, name: str, color: str | None = None) -> dict:
    body = {"name": name} if color is None else {"name": name, "color": color}
    res = client.post("/api/tags", headers=headers, json=body)
    assert res.status_code == 201, res.text
    return res.json()


def new_contact(client, headers, name="Sami") -> str:
    res = client.post("/api/contacts", headers=headers, json={"name": name})
    assert res.status_code == 201, res.text
    return res.json()["id"]


def new_deal(client, headers, contact_id: str, title="Villa") -> str:
    res = client.post(
        "/api/deals", headers=headers, json={"title": title, "contact_id": contact_id}
    )
    assert res.status_code == 201, res.text
    return res.json()["id"]


def tag_url(record_type: str, record_id, tag_id=None) -> str:
    url = f"/api/tags/records/{record_type}/{record_id}"
    return f"{url}/{tag_id}" if tag_id else url


def names(tags: list[dict]) -> list[str]:
    return [t["name"] for t in tags]


@contextmanager
def count_queries(engine) -> Iterator[list[str]]:
    statements: list[str] = []

    def before_execute(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", before_execute)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", before_execute)


# --- record access registry --------------------------------------------------------------------


def test_record_access_is_declared_once_per_record_type():
    def nobody(principal):
        raise AssertionError

    a = CRMModule(name="a", label="A", record_access={"thing": nobody})
    b = CRMModule(name="b", label="B", record_access={"thing": nobody})
    assert all_record_access([a]) == {"thing": nobody}
    with pytest.raises(ModuleLoadError, match="'thing' declared by both 'a' and 'b'"):
        all_record_access([a, b])
    assert {"contact", "deal"} <= set(record_types())


# --- managing tags -----------------------------------------------------------------------------


def test_managers_manage_tags(client, manager, events):
    vip = new_tag(client, manager, "VIP")
    assert vip["color"] == "#64748b"  # default
    new_tag(client, manager, "  hot lead ", "#FF0000")

    tags = client.get("/api/tags", headers=manager).json()
    assert [(t["name"], t["color"]) for t in tags] == [("hot lead", "#ff0000"), ("VIP", "#64748b")]
    assert names(client.get("/api/tags", headers=manager, params={"q": "vi"}).json()) == ["VIP"]

    res = client.patch(f"/api/tags/{vip['id']}", headers=manager, json={"name": "Gold"})
    assert res.status_code == 200 and res.json()["name"] == "Gold"
    res = client.patch(f"/api/tags/{vip['id']}", headers=manager, json={"name": "gold"})
    assert res.status_code == 200  # same tag, other case: allowed
    assert [e.name for e in events if e.name.startswith("tag.")] == [
        "tag.created",
        "tag.created",
        "tag.updated",
        "tag.updated",
    ]


def test_tag_names_are_unique_ignoring_case(client, manager):
    new_tag(client, manager, "VIP")
    hot = new_tag(client, manager, "Hot")
    res = client.post("/api/tags", headers=manager, json={"name": "vip"})
    assert res.status_code == 409 and "already exists" in res.json()["detail"]
    assert (
        client.patch(f"/api/tags/{hot['id']}", headers=manager, json={"name": "Vip"}).status_code
        == 409
    )


@pytest.mark.parametrize(
    "body",
    [
        {"name": ""},
        {"name": "   "},
        {"name": "x" * 51},
        {"name": "A", "color": "red"},
        {"name": "A", "color": "#12345"},
    ],
)
def test_invalid_tags_are_rejected(client, manager, body):
    assert client.post("/api/tags", headers=manager, json=body).status_code == 422


def test_agents_cannot_manage_tags(client, manager, agent):
    vip = new_tag(client, manager, "VIP")
    assert client.get("/api/tags", headers=agent).status_code == 200
    assert client.post("/api/tags", headers=agent, json={"name": "Mine"}).status_code == 403
    assert (
        client.patch(f"/api/tags/{vip['id']}", headers=agent, json={"name": "X"}).status_code == 403
    )
    assert client.delete(f"/api/tags/{vip['id']}", headers=agent).status_code == 403
    assert (
        client.patch(f"/api/tags/{uuid.uuid4()}", headers=manager, json={"name": "X"}).status_code
        == 404
    )


# --- tagging -----------------------------------------------------------------------------------


def test_agent_tags_records_they_can_see(client, manager, agent, events):
    vip, hot, cold = (new_tag(client, manager, n) for n in ("VIP", "Hot", "Cold"))
    contact = new_contact(client, agent)
    deal = new_deal(client, agent, contact)

    res = client.post(tag_url("contact", contact, vip["id"]), headers=agent)
    assert res.status_code == 200 and names(res.json()) == ["VIP"]
    res = client.post(tag_url("contact", contact, vip["id"]), headers=agent)  # again: no change
    assert res.status_code == 200 and names(res.json()) == ["VIP"]
    client.post(tag_url("contact", contact, hot["id"]), headers=agent)
    assert names(client.get(tag_url("contact", contact), headers=agent).json()) == ["Hot", "VIP"]

    assert client.delete(tag_url("contact", contact, vip["id"]), headers=agent).status_code == 204
    assert client.delete(tag_url("contact", contact, vip["id"]), headers=agent).status_code == 204
    assert names(client.get(tag_url("contact", contact), headers=agent).json()) == ["Hot"]

    res = client.put(
        tag_url("deal", deal), headers=agent, json={"tag_ids": [cold["id"], vip["id"]]}
    )
    assert names(res.json()) == ["Cold", "VIP"]
    res = client.put(tag_url("deal", deal), headers=agent, json={"tag_ids": [hot["id"]]})
    assert names(res.json()) == ["Hot"]

    tagged = [(e.name, e.payload["record_type"]) for e in events if e.name.startswith("record.")]
    assert tagged == [
        ("record.tagged", "contact"),  # adding VIP twice: one event
        ("record.tagged", "contact"),
        ("record.untagged", "contact"),  # removing it twice: one event
        ("record.tagged", "deal"),
        ("record.tagged", "deal"),
        ("record.tagged", "deal"),
        ("record.untagged", "deal"),
        ("record.untagged", "deal"),
    ]
    assert all(e.payload["by"] is not None for e in events if e.name.startswith("record."))


def test_unknown_tags_are_not_found(client, agent):
    contact = new_contact(client, agent)
    missing = str(uuid.uuid4())
    assert client.post(tag_url("contact", contact, missing), headers=agent).status_code == 404
    res = client.put(tag_url("contact", contact), headers=agent, json={"tag_ids": [missing]})
    assert res.status_code == 404 and res.json()["detail"] == "Tag not found"


def test_records_you_cannot_see_are_not_found(client, db, make_user, manager, agent):
    vip = new_tag(client, manager, "VIP")
    other_agent = auth(make_user("agent"))
    theirs = new_contact(client, other_agent)
    their_deal = new_deal(client, other_agent, theirs)
    mine = new_contact(client, agent)
    client.delete(f"/api/contacts/{mine}", headers=manager)  # soft-deleted

    targets = [
        ("contact", theirs),
        ("deal", their_deal),
        ("contact", mine),
        ("contact", str(uuid.uuid4())),
        ("property", str(uuid.uuid4())),  # no module declares access to this record type
        ("pipeline", str(uuid.uuid4())),  # a table, but not a taggable record type
    ]
    for record_type, record_id in targets:
        calls = [
            client.get(tag_url(record_type, record_id), headers=agent),
            client.post(tag_url(record_type, record_id, vip["id"]), headers=agent),
            client.delete(tag_url(record_type, record_id, vip["id"]), headers=agent),
            client.put(
                tag_url(record_type, record_id), headers=agent, json={"tag_ids": [vip["id"]]}
            ),
        ]
        for res in calls:
            assert res.status_code == 404, (record_type, res.request.method)
            assert res.json() == {"detail": "Record not found"}
    assert db.scalar(select(func.count()).select_from(Tagging)) == 0

    # The record's owner (and managers) can.
    assert (
        client.post(tag_url("contact", theirs, vip["id"]), headers=other_agent).status_code == 200
    )
    assert client.get(tag_url("deal", their_deal), headers=manager).status_code == 200


def test_tagging_needs_read_permission_on_the_record_type(client, make_user, manager):
    admin = auth(make_user("admin"))
    role = {"name": "tagger", "permissions": ["tags.read", "tags.apply", "deals.read"]}
    assert client.post("/api/roles", headers=admin, json=role).status_code == 201
    tagger = auth(make_user("tagger", "agent"))  # agent role: contacts.read too
    only_tags = auth(make_user("tagger"))
    vip = new_tag(client, manager, "VIP")
    contact = new_contact(client, manager)

    assert client.post(tag_url("contact", contact, vip["id"]), headers=only_tags).status_code == 404
    # manager-owned contact: agents only see their own
    assert client.post(tag_url("contact", contact, vip["id"]), headers=tagger).status_code == 404


# --- in contact and deal responses -------------------------------------------------------------


def test_contact_and_deal_responses_include_their_tags(client, manager, agent):
    vip, hot = new_tag(client, manager, "VIP", "#123abc"), new_tag(client, manager, "hot")
    contact = new_contact(client, agent)
    deal = new_deal(client, agent, contact)
    untagged = new_contact(client, agent, name="Zed")
    client.put(tag_url("contact", contact), headers=agent, json={"tag_ids": [vip["id"], hot["id"]]})
    client.post(tag_url("deal", deal, vip["id"]), headers=agent)

    expected = [
        {"id": hot["id"], "name": "hot", "color": "#64748b"},
        {"id": vip["id"], "name": "VIP", "color": "#123abc"},
    ]
    listed = {
        c["id"]: c["tags"] for c in client.get("/api/contacts", headers=agent).json()["items"]
    }
    assert listed == {contact: expected, untagged: []}
    assert client.get(f"/api/contacts/{contact}", headers=agent).json()["tags"] == expected
    updated = client.patch(f"/api/contacts/{contact}", headers=agent, json={"city": "Sfax"})
    assert updated.json()["tags"] == expected

    assert names(client.get(f"/api/deals/{deal}", headers=agent).json()["tags"]) == ["VIP"]
    [listed_deal] = client.get("/api/deals", headers=agent).json()["items"]
    assert names(listed_deal["tags"]) == ["VIP"]
    pipeline = client.get("/api/pipelines", headers=agent).json()[0]["id"]
    board = client.get(f"/api/pipelines/{pipeline}/kanban", headers=agent).json()
    on_board = [d for column in board["columns"] for d in column["deals"]]
    assert [names(d["tags"]) for d in on_board] == [["VIP"]]


def test_tags_are_loaded_without_n_plus_1_queries(client, db, engine, manager):
    tags = [new_tag(client, manager, n)["id"] for n in ("A", "B")]

    def add_tagged(count: int) -> None:
        for i in range(count):
            contact = new_contact(client, manager, name=f"C{i}")
            deal = new_deal(client, manager, contact, title=f"D{i}")
            client.put(tag_url("contact", contact), headers=manager, json={"tag_ids": tags})
            client.put(tag_url("deal", deal), headers=manager, json={"tag_ids": tags})

    def queries(url: str) -> int:
        db.expire_all()  # nothing cached: every page loads its tags again
        with count_queries(engine) as statements:
            res = client.get(url, headers=manager, params={"size": 50})
        items = res.json()["items"]
        assert items and all(len(item["tags"]) == 2 for item in items)
        return len(statements)

    add_tagged(2)
    few = {url: queries(url) for url in ("/api/contacts", "/api/deals")}
    add_tagged(10)
    many = {url: queries(url) for url in ("/api/contacts", "/api/deals")}
    assert many == few


# --- filters -----------------------------------------------------------------------------------


def test_lists_filter_by_tags(client, make_user, manager, agent):
    vip, hot = new_tag(client, manager, "VIP"), new_tag(client, manager, "Hot")
    both, vip_only, none = (new_contact(client, agent, name=n) for n in ("Both", "Vip", "None"))
    client.put(tag_url("contact", both), headers=agent, json={"tag_ids": [vip["id"], hot["id"]]})
    client.post(tag_url("contact", vip_only, vip["id"]), headers=agent)
    other_agent = auth(make_user("agent"))
    theirs = new_contact(client, other_agent, name="Theirs")
    client.post(tag_url("contact", theirs, vip["id"]), headers=other_agent)

    def contacts(headers, *tag_ids) -> set[str]:
        res = client.get("/api/contacts", headers=headers, params={"tag": list(tag_ids)})
        assert res.status_code == 200, res.text
        return {c["name"] for c in res.json()["items"]}

    assert contacts(agent, vip["id"]) == {"Both", "Vip"}  # never someone else's
    assert contacts(agent, vip["id"], hot["id"]) == {"Both"}  # all the given tags
    assert contacts(agent, hot["id"], hot["id"]) == {"Both"}
    assert contacts(agent, str(uuid.uuid4())) == set()
    assert contacts(agent) == {"Both", "Vip", "None"}
    assert contacts(manager, vip["id"]) == {"Both", "Vip", "Theirs"}
    assert client.get("/api/contacts", headers=agent, params={"tag": "vip"}).status_code == 422

    tagged_deal = new_deal(client, agent, both, title="Tagged")
    new_deal(client, agent, both, title="Plain")
    client.post(tag_url("deal", tagged_deal, hot["id"]), headers=agent)
    deals = client.get("/api/deals", headers=agent, params={"tag": hot["id"]}).json()["items"]
    assert [d["title"] for d in deals] == ["Tagged"]
    pipeline = client.get("/api/pipelines", headers=agent).json()[0]["id"]
    board = client.get(
        f"/api/pipelines/{pipeline}/kanban", headers=agent, params={"tag": hot["id"]}
    ).json()
    assert sum(c["count"] for c in board["columns"]) == 1
    assert [d["title"] for c in board["columns"] for d in c["deals"]] == ["Tagged"]


# --- deletion and audit ------------------------------------------------------------------------


def test_deleting_a_tag_removes_it_from_every_record(client, db, manager, agent, events):
    vip, hot = new_tag(client, manager, "VIP"), new_tag(client, manager, "Hot")
    contact = new_contact(client, agent)
    deal = new_deal(client, agent, contact)
    client.put(tag_url("contact", contact), headers=agent, json={"tag_ids": [vip["id"], hot["id"]]})
    client.post(tag_url("deal", deal, vip["id"]), headers=agent)
    assert names(client.get(f"/api/contacts/{contact}", headers=agent).json()["tags"]) == [
        "Hot",
        "VIP",
    ]

    assert client.delete(f"/api/tags/{vip['id']}", headers=manager).status_code == 204
    assert names(client.get(f"/api/contacts/{contact}", headers=agent).json()["tags"]) == ["Hot"]
    assert client.get(f"/api/deals/{deal}", headers=agent).json()["tags"] == []
    assert db.scalar(select(func.count()).select_from(Tagging)) == 1
    assert client.delete(f"/api/tags/{vip['id']}", headers=manager).status_code == 404

    [deleted] = [e for e in events if e.name == "tag.deleted"]
    assert deleted.payload["untagged"] == 2
    entry = db.scalar(
        select(AuditLog).where(AuditLog.record_type == "tag", AuditLog.action == "delete")
    )
    assert entry.changes["name"] == {"old": "VIP", "new": None}


def test_tags_are_audited_taggings_are_not(client, db, manager, agent):
    vip = new_tag(client, manager, "VIP", "#00ff00")
    contact = new_contact(client, agent)
    client.post(tag_url("contact", contact, vip["id"]), headers=agent)
    client.delete(tag_url("contact", contact, vip["id"]), headers=agent)

    [created] = db.scalars(select(AuditLog).where(AuditLog.record_id == uuid.UUID(vip["id"])))
    assert created.changes["name"] == {"old": None, "new": "VIP"}
    assert created.changes["color"] == {"old": None, "new": "#00ff00"}
    audited_types = set(db.scalars(select(AuditLog.record_type)))
    assert "tagging" not in audited_types and "taggings" not in audited_types
    # Tagging a contact is not a change to the contact.
    contact_entries = db.scalars(select(AuditLog).where(AuditLog.record_id == uuid.UUID(contact)))
    assert [e.action for e in contact_entries] == ["create"]
