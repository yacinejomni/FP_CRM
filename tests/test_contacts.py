from crm_core.events import bus
from tests.conftest import auth


def test_crud(client, make_user):
    admin = auth(make_user("admin"))
    field = {"record_type": "contact", "key": "source", "label": "Source", "field_type": "text"}
    assert client.post("/api/custom-fields", headers=admin, json=field).status_code == 201
    manager = make_user("manager")
    h = auth(manager)

    res = client.post(
        "/api/contacts",
        headers=h,
        json={"first_name": "Sami", "last_name": "Ben Ali", "email": "sami@example.com"},
    )
    assert res.status_code == 201, res.text
    contact = res.json()
    assert contact["name"] == "Sami Ben Ali"
    assert contact["owner_id"] == str(manager.id)

    res = client.patch(
        f"/api/contacts/{contact['id']}",
        headers=h,
        json={"city": "Tunis", "custom_data": {"source": "facebook"}},
    )
    assert res.status_code == 200
    assert res.json()["city"] == "Tunis"
    assert res.json()["custom_data"] == {"source": "facebook"}

    res = client.get("/api/contacts", headers=h, params={"q": "ben ali"})
    assert res.json()["total"] == 1

    assert client.delete(f"/api/contacts/{contact['id']}", headers=h).status_code == 204
    assert client.get(f"/api/contacts/{contact['id']}", headers=h).status_code == 404
    assert client.get("/api/contacts", headers=h).json()["total"] == 0


def test_name_required(client, make_user):
    res = client.post("/api/contacts", headers=auth(make_user("manager")), json={"kind": "company"})
    assert res.status_code == 422


def test_cannot_null_required_fields(client, make_user):
    h = auth(make_user("manager"))
    cid = client.post("/api/contacts", headers=h, json={"name": "A"}).json()["id"]
    assert client.patch(f"/api/contacts/{cid}", headers=h, json={"name": None}).status_code == 400
    assert (
        client.patch(f"/api/contacts/{cid}", headers=h, json={"custom_data": None}).status_code
        == 400
    )


def test_agent_only_sees_own_contacts(client, make_user):
    agent_a, agent_b = make_user("agent"), make_user("agent")
    mine = client.post("/api/contacts", headers=auth(agent_a), json={"name": "Mine"}).json()
    client.post("/api/contacts", headers=auth(agent_b), json={"name": "Theirs"})

    listing = client.get("/api/contacts", headers=auth(agent_a)).json()
    assert [c["name"] for c in listing["items"]] == ["Mine"]
    # Someone else's contact looks like it doesn't exist
    assert client.get(f"/api/contacts/{mine['id']}", headers=auth(agent_b)).status_code == 404

    manager = make_user("manager")
    assert client.get("/api/contacts", headers=auth(manager)).json()["total"] == 2


def test_agent_cannot_delete_or_assign(client, make_user):
    agent, other = make_user("agent"), make_user("agent")
    h = auth(agent)
    contact = client.post("/api/contacts", headers=h, json={"name": "X"}).json()
    assert client.delete(f"/api/contacts/{contact['id']}", headers=h).status_code == 403
    res = client.patch(
        f"/api/contacts/{contact['id']}", headers=h, json={"owner_id": str(other.id)}
    )
    assert res.status_code == 403


def test_person_linked_to_company(client, make_user):
    h = auth(make_user("manager"))
    company = client.post(
        "/api/contacts", headers=h, json={"kind": "company", "name": "Immo Plus"}
    ).json()
    person = client.post(
        "/api/contacts", headers=h, json={"name": "Leila", "company_id": company["id"]}
    )
    assert person.status_code == 201
    res = client.get("/api/contacts", headers=h, params={"company_id": company["id"]})
    assert [c["name"] for c in res.json()["items"]] == ["Leila"]

    # company_id must point to a company, not a person
    bad = client.post(
        "/api/contacts", headers=h, json={"name": "Bad", "company_id": person.json()["id"]}
    )
    assert bad.status_code == 400


def test_pagination(client, make_user):
    h = auth(make_user("manager"))
    for i in range(25):
        client.post("/api/contacts", headers=h, json={"name": f"C{i:02d}"})
    page2 = client.get("/api/contacts", headers=h, params={"page": 2, "size": 10}).json()
    assert page2["total"] == 25
    assert [c["name"] for c in page2["items"]][0] == "C10"


def test_events_are_emitted(client, make_user):
    received = []
    bus.subscribe("contact.*", lambda event: received.append(event.name))
    try:
        h = auth(make_user("manager"))
        cid = client.post("/api/contacts", headers=h, json={"name": "Evt"}).json()["id"]
        client.patch(f"/api/contacts/{cid}", headers=h, json={"city": "Sousse"})
        client.delete(f"/api/contacts/{cid}", headers=h)
    finally:
        bus.clear()
    assert received == ["contact.created", "contact.updated", "contact.deleted"]
