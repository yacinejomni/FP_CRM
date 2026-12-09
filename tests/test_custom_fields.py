import pytest

from crm_core.contacts.models import Contact
from crm_core.events import bus
from tests.conftest import auth


def define(client, h, key: str, field_type: str = "text", record_type: str = "contact", **extra):
    body = {"record_type": record_type, "key": key, "label": key.title(), "field_type": field_type}
    res = client.post("/api/custom-fields", headers=h, json={**body, **extra})
    assert res.status_code == 201, res.text
    return res.json()


def errors(res) -> list[tuple[str, str]]:
    assert res.status_code == 422, res.text
    return [(e["loc"][-1], e["type"]) for e in res.json()["detail"]]


def new_contact(client, h, custom_data=None, **body):
    return client.post(
        "/api/contacts", headers=h, json={"name": "C", "custom_data": custom_data or {}, **body}
    )


def patch_custom(client, h, contact_id: str, custom_data):
    return client.patch(f"/api/contacts/{contact_id}", headers=h, json={"custom_data": custom_data})


def form_keys(client, h, record_type: str = "contact") -> list[str]:
    return [
        f["key"] for f in client.get(f"/api/custom-fields/forms/{record_type}", headers=h).json()
    ]


# --- definitions -----------------------------------------------------------------------------


def test_record_types_are_registered_by_their_modules(client, make_user):
    res = client.get("/api/custom-fields/record-types", headers=auth(make_user("agent")))
    assert res.status_code == 200
    assert res.json() == [
        {"record_type": "contact", "label": "Contact"},
        {"record_type": "deal", "label": "Deal"},
    ]


def test_definition_crud(client, make_user):
    h = auth(make_user("admin"))
    received = []
    bus.subscribe("custom_field*", lambda event: received.append(event.name))
    try:
        budget = define(client, h, "budget", "number")
        kind = define(
            client,
            h,
            "property_type",
            "choice",
            options=[{"value": "villa", "label": "Villa"}, {"value": "flat", "label": "Flat"}],
        )
        define(client, h, "financing", "boolean", record_type="deal")
        assert (budget["position"], kind["position"]) == (0, 1)
        assert budget["is_active"] and not budget["required"] and budget["options"] == []

        res = client.get(f"/api/custom-fields/{kind['id']}", headers=h)
        assert res.json()["options"][0] == {"value": "villa", "label": "Villa"}
        listing = client.get("/api/custom-fields", headers=h, params={"record_type": "contact"})
        assert [d["key"] for d in listing.json()] == ["budget", "property_type"]
        assert len(client.get("/api/custom-fields", headers=h).json()) == 3

        res = client.patch(
            f"/api/custom-fields/{kind['id']}",
            headers=h,
            json={
                "label": "Property type",
                "required": True,
                "options": [{"value": "villa", "label": "Villa (house)"}],
            },
        )
        assert res.status_code == 200, res.text
        assert res.json()["label"] == "Property type" and res.json()["required"]
        assert res.json()["options"] == [{"value": "villa", "label": "Villa (house)"}]

        assert client.delete(f"/api/custom-fields/{budget['id']}", headers=h).status_code == 204
        assert client.get(f"/api/custom-fields/{budget['id']}", headers=h).status_code == 404
        form = client.get("/api/custom-fields/forms/contact", headers=h).json()
        assert [(f["key"], f["position"]) for f in form] == [("property_type", 0)]
    finally:
        bus.clear()
    assert received == [
        "custom_field.created",
        "custom_field.created",
        "custom_field.created",
        "custom_field.updated",
        "custom_field.deleted",
    ]


@pytest.mark.parametrize("role", ["agent", "manager"])
def test_only_admin_manages_definitions(client, make_user, role):
    field = define(client, auth(make_user("admin")), "source")
    h = auth(make_user(role))
    url = f"/api/custom-fields/{field['id']}"

    assert client.get("/api/custom-fields", headers=h).status_code == 200
    assert client.get(url, headers=h).status_code == 200
    assert form_keys(client, h) == ["source"]

    body = {"record_type": "contact", "key": "x", "label": "X", "field_type": "text"}
    assert client.post("/api/custom-fields", headers=h, json=body).status_code == 403
    assert client.patch(url, headers=h, json={"label": "Y"}).status_code == 403
    assert client.delete(url, headers=h).status_code == 403
    order = {"field_ids": [field["id"]]}
    res = client.put("/api/custom-fields/forms/contact/order", headers=h, json=order)
    assert res.status_code == 403


def test_definition_validation(client, make_user):
    h = auth(make_user("admin"))
    base = {"record_type": "contact", "label": "X", "field_type": "text"}

    def post(**body):
        return client.post("/api/custom-fields", headers=h, json={**base, **body})

    assert post(key="Budget").status_code == 422  # keys are lower_snake_case
    assert post(key="1st").status_code == 422
    assert post(key="x", record_type="property").status_code == 400  # not registered
    assert post(key="x", field_type="choice").status_code == 422  # choice needs options
    one = [{"value": "a", "label": "A"}]
    assert post(key="x", options=one).status_code == 422  # only choice fields have options
    dup = [{"value": "a", "label": "A"}, {"value": "a", "label": "B"}]
    assert post(key="x", field_type="choice", options=dup).status_code == 422

    field = define(client, h, "source")
    assert post(key="source").status_code == 400  # unique per record type...
    define(client, h, "source", record_type="deal")  # ...not globally

    url = f"/api/custom-fields/{field['id']}"
    assert client.patch(url, headers=h, json={"field_type": "number"}).status_code == 422
    assert client.patch(url, headers=h, json={"key": "origin"}).status_code == 422
    assert client.patch(url, headers=h, json={"options": one}).status_code == 400
    assert client.patch(url, headers=h, json={"label": None}).status_code == 400

    choice = define(client, h, "kind", "choice", options=one)
    res = client.patch(f"/api/custom-fields/{choice['id']}", headers=h, json={"options": []})
    assert res.status_code == 400

    # A deleted field's key stays reserved.
    client.delete(url, headers=h)
    res = post(key="source")
    assert res.status_code == 400 and "reserved" in res.json()["detail"]


def test_form_order_and_reorder(client, make_user):
    h = auth(make_user("admin"))
    a, b, c = (define(client, h, key) for key in ("a", "b", "c"))
    client.patch(f"/api/custom-fields/{b['id']}", headers=h, json={"is_active": False})
    assert form_keys(client, h) == ["a", "c"]  # inactive fields are not in forms

    url = "/api/custom-fields/forms/contact/order"
    res = client.put(url, headers=h, json={"field_ids": [c["id"], b["id"], a["id"]]})
    assert res.status_code == 200, res.text
    assert [(f["key"], f["position"]) for f in res.json()] == [("c", 0), ("b", 1), ("a", 2)]
    assert form_keys(client, h) == ["c", "a"]

    # Every field (inactive included) exactly once.
    assert client.put(url, headers=h, json={"field_ids": [c["id"], a["id"]]}).status_code == 400
    res = client.put(url, headers=h, json={"field_ids": [c["id"], b["id"], a["id"], a["id"]]})
    assert res.status_code == 400

    assert client.get("/api/custom-fields/forms/property", headers=h).status_code == 404
    res = client.put(
        "/api/custom-fields/forms/property/order", headers=h, json={"field_ids": [a["id"]]}
    )
    assert res.status_code == 404


# --- validation of custom_data ---------------------------------------------------------------

CHOICES = [{"value": "villa", "label": "Villa"}, {"value": "flat", "label": "Flat"}]


@pytest.mark.parametrize(
    ("field_type", "options", "valid", "invalid"),
    [
        ("text", [], ["hello", "é" * 1000], [123, True, "x" * 1001]),
        ("number", [], [12, 3.5, -1, 0], ["12", True]),
        ("boolean", [], [True, False], ["yes", 1, "true"]),
        ("date", [], ["2026-12-09"], ["09/12/2026", "2026-02-30", "2026-12-09T10:00", 20261209]),
        ("choice", CHOICES, ["villa", "flat"], ["castle", "Villa", 1]),
    ],
)
def test_each_type_is_validated(client, make_user, field_type, options, valid, invalid):
    define(client, auth(make_user("admin")), "f", field_type, options=options)
    h = auth(make_user("manager"))
    for value in valid:
        res = new_contact(client, h, {"f": value})
        assert res.status_code == 201, (value, res.text)
        assert res.json()["custom_data"] == {"f": value}
    for value in invalid:
        res = new_contact(client, h, {"f": value})
        assert errors(res) == [("f", f"custom_field.{field_type}")], value
        assert res.json()["detail"][0]["loc"] == ["body", "custom_data", "f"]


def test_required_fields(client, make_user):
    define(client, auth(make_user("admin")), "source", required=True)
    h = auth(make_user("manager"))
    for custom_data in ({}, {"source": None}, {"source": ""}):
        res = new_contact(client, h, custom_data)
        assert errors(res) == [("source", "custom_field.required")], custom_data
    assert new_contact(client, h, {"source": "web"}).status_code == 201


def test_unknown_keys_and_all_errors_reported(client, make_user):
    define(client, auth(make_user("admin")), "budget", "number", required=True)
    h = auth(make_user("manager"))
    res = new_contact(client, h, {"nope": 1, "budget": "a lot"})
    assert errors(res) == [("nope", "custom_field.unknown"), ("budget", "custom_field.number")]
    res = new_contact(client, h, {"nope": 1})
    assert errors(res) == [("nope", "custom_field.unknown"), ("budget", "custom_field.required")]
    assert res.json()["detail"][0]["msg"] == "Unknown custom field"


def test_patch_merges_custom_data(client, make_user):
    admin = auth(make_user("admin"))
    define(client, admin, "note")
    define(client, admin, "budget", "number", required=True)
    h = auth(make_user("manager"))
    contact = new_contact(client, h, {"note": "x", "budget": 1}).json()

    # Sending one field keeps the others, including a required one that is not sent.
    res = patch_custom(client, h, contact["id"], {"note": "y"})
    assert res.status_code == 200, res.text
    assert res.json()["custom_data"] == {"note": "y", "budget": 1}

    res = patch_custom(client, h, contact["id"], {})
    assert res.json()["custom_data"] == {"note": "y", "budget": 1}

    # null removes a value; required is checked on the merged result.
    res = patch_custom(client, h, contact["id"], {"note": None})
    assert res.json()["custom_data"] == {"budget": 1}
    assert errors(patch_custom(client, h, contact["id"], {"budget": None})) == [
        ("budget", "custom_field.required")
    ]
    res = client.get(f"/api/contacts/{contact['id']}", headers=h)
    assert res.json()["custom_data"] == {"budget": 1}  # the rejected PATCH changed nothing


def test_field_made_required_later(client, make_user):
    admin = auth(make_user("admin"))
    define(client, admin, "note")
    h = auth(make_user("manager"))
    contact = new_contact(client, h, {"note": "x"}).json()
    define(client, admin, "source", required=True)
    url = f"/api/contacts/{contact['id']}"

    assert client.get(url, headers=h).status_code == 200
    assert client.patch(url, headers=h, json={"city": "Sfax"}).status_code == 200  # untouched
    assert errors(patch_custom(client, h, contact["id"], {"note": "y"})) == [
        ("source", "custom_field.required")
    ]
    res = patch_custom(client, h, contact["id"], {"source": "web"})
    assert res.json()["custom_data"] == {"note": "x", "source": "web"}


def test_deactivated_field_keeps_values(client, make_user):
    admin = auth(make_user("admin"))
    budget = define(client, admin, "budget", "number", required=True)
    define(client, admin, "note")
    h = auth(make_user("manager"))
    contact = new_contact(client, h, {"budget": 10}).json()
    cid = contact["id"]
    field_url = f"/api/custom-fields/{budget['id']}"

    client.patch(field_url, headers=admin, json={"is_active": False})
    assert form_keys(client, h) == ["note"]
    assert client.get(f"/api/contacts/{cid}", headers=h).json()["custom_data"] == {"budget": 10}
    # Kept when left out or sent unchanged; cannot be changed.
    assert patch_custom(client, h, cid, {"note": "x"}).json()["custom_data"] == {
        "budget": 10,
        "note": "x",
    }
    assert patch_custom(client, h, cid, {"budget": 10}).status_code == 200
    assert errors(patch_custom(client, h, cid, {"budget": 20})) == [
        ("budget", "custom_field.inactive")
    ]
    # New records cannot use it, and its "required" flag is not enforced.
    assert errors(new_contact(client, h, {"budget": 5})) == [("budget", "custom_field.inactive")]
    assert new_contact(client, h, {}).status_code == 201
    # null removes the value.
    assert patch_custom(client, h, cid, {"budget": None}).json()["custom_data"] == {"note": "x"}

    # Reactivated: validated and required again.
    client.patch(field_url, headers=admin, json={"is_active": True})
    assert patch_custom(client, h, cid, {"budget": 30}).json()["custom_data"]["budget"] == 30
    assert errors(new_contact(client, h, {})) == [("budget", "custom_field.required")]


def test_deleted_field_keeps_values(client, make_user):
    admin = auth(make_user("admin"))
    note = define(client, admin, "note")
    h = auth(make_user("manager"))
    cid = new_contact(client, h, {"note": "keep me"}).json()["id"]

    assert client.delete(f"/api/custom-fields/{note['id']}", headers=admin).status_code == 204
    url = f"/api/contacts/{cid}"
    assert client.get(url, headers=h).json()["custom_data"] == {"note": "keep me"}
    res = client.patch(url, headers=h, json={"city": "Tunis", "custom_data": {}})
    assert res.json()["custom_data"] == {"note": "keep me"}
    assert errors(patch_custom(client, h, cid, {"note": "changed"})) == [
        ("note", "custom_field.unknown")
    ]
    assert errors(new_contact(client, h, {"note": "x"})) == [("note", "custom_field.unknown")]
    assert patch_custom(client, h, cid, {"note": None}).json()["custom_data"] == {}


def test_removed_choice_option_is_kept_while_unchanged(client, make_user):
    admin = auth(make_user("admin"))
    field = define(client, admin, "property_type", "choice", options=CHOICES)
    h = auth(make_user("manager"))
    cid = new_contact(client, h, {"property_type": "villa"}).json()["id"]
    other = new_contact(client, h).json()["id"]

    only_flat = [{"value": "flat", "label": "Flat"}]
    client.patch(f"/api/custom-fields/{field['id']}", headers=admin, json={"options": only_flat})
    assert patch_custom(client, h, cid, {"property_type": "villa"}).status_code == 200
    assert errors(patch_custom(client, h, other, {"property_type": "villa"})) == [
        ("property_type", "custom_field.choice")
    ]
    res = patch_custom(client, h, cid, {"property_type": "flat"})
    assert res.json()["custom_data"] == {"property_type": "flat"}


def test_values_stored_before_any_definition_are_kept(client, db, make_user):
    manager = make_user("manager")
    h = auth(manager)
    legacy = Contact(name="Legacy", owner_id=manager.id, custom_data={"old_ref": "A-12"})
    db.add(legacy)
    db.commit()

    res = client.patch(f"/api/contacts/{legacy.id}", headers=h, json={"custom_data": {}})
    assert res.json()["custom_data"] == {"old_ref": "A-12"}
    assert patch_custom(client, h, str(legacy.id), {"old_ref": "A-12"}).status_code == 200
    assert errors(patch_custom(client, h, str(legacy.id), {"old_ref": "B"})) == [
        ("old_ref", "custom_field.unknown")
    ]


def test_deals_enforce_custom_fields(client, make_user):
    admin = auth(make_user("admin"))
    define(client, admin, "source")  # a contact field: unknown on deals
    define(client, admin, "financing", "choice", record_type="deal", options=CHOICES)
    define(client, admin, "deposit", "number", record_type="deal", required=True)
    h = auth(make_user("manager"))

    def post(custom_data):
        return client.post("/api/deals", headers=h, json={"title": "D", "custom_data": custom_data})

    assert errors(post({"source": "web", "deposit": 1})) == [("source", "custom_field.unknown")]
    assert errors(post({"financing": "loan"})) == [
        ("financing", "custom_field.choice"),
        ("deposit", "custom_field.required"),
    ]
    res = post({"financing": "villa", "deposit": 1000})
    assert res.status_code == 201, res.text
    url = f"/api/deals/{res.json()['id']}"

    res = client.patch(url, headers=h, json={"custom_data": {"deposit": 2000}})
    assert res.json()["custom_data"] == {"financing": "villa", "deposit": 2000}
    res = client.patch(url, headers=h, json={"custom_data": {"deposit": "2000"}})
    assert errors(res) == [("deposit", "custom_field.number")]
    assert client.get(url, headers=h).json()["custom_data"]["deposit"] == 2000
