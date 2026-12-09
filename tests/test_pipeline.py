from crm_core.config import get_settings
from crm_core.events import bus
from crm_core.iam import service as iam_service
from tests.conftest import auth


def default_pipeline(client, h) -> dict:
    return next(p for p in client.get("/api/pipelines", headers=h).json() if p["is_default"])


def stage_id(pipeline: dict, name: str) -> str:
    return next(s["id"] for s in pipeline["stages"] if s["name"] == name)


def new_deal(client, h, **body) -> dict:
    res = client.post("/api/deals", headers=h, json={"title": "Deal", **body})
    assert res.status_code == 201, res.text
    return res.json()


def move(client, h, deal_id: str, stage: str, **body):
    return client.post(f"/api/deals/{deal_id}/move", headers=h, json={"stage_id": stage, **body})


# --- pipelines & stages --------------------------------------------------------------------


def test_default_pipeline_is_seeded_once(client, db, app, make_user):
    h = auth(make_user("agent"))  # agents can read pipelines
    iam_service.seed(db, app.state.modules)  # second seed must not duplicate anything

    pipelines = client.get("/api/pipelines", headers=h).json()
    assert len(pipelines) == 1
    sales = pipelines[0]
    assert sales["name"] == "Sales" and sales["is_default"]
    assert [s["name"] for s in sales["stages"]] == [
        "New",
        "Qualified",
        "Proposal",
        "Negotiation",
        "Won",
        "Lost",
    ]
    assert [s["position"] for s in sales["stages"]] == list(range(6))
    won, lost = sales["stages"][4], sales["stages"][5]
    assert won["is_won"] and not won["is_lost"] and won["probability"] == 100
    assert lost["is_lost"] and not lost["is_won"]


def test_pipeline_crud_and_default_switch(client, make_user):
    h = auth(make_user("manager"))
    sales = default_pipeline(client, h)

    res = client.post(
        "/api/pipelines",
        headers=h,
        json={
            "name": "Rentals",
            "stages": [{"name": "Lead"}, {"name": "Signed", "probability": 100, "is_won": True}],
        },
    )
    assert res.status_code == 201, res.text
    rentals = res.json()
    assert not rentals["is_default"]
    assert [(s["name"], s["position"]) for s in rentals["stages"]] == [("Lead", 0), ("Signed", 1)]

    res = client.patch(
        f"/api/pipelines/{rentals['id']}", headers=h, json={"name": "Lettings", "is_default": True}
    )
    assert res.status_code == 200, res.text
    assert res.json()["name"] == "Lettings" and res.json()["is_default"]
    assert not client.get(f"/api/pipelines/{sales['id']}", headers=h).json()["is_default"]

    # There must always be a default: un-setting it is refused, and so is deleting it.
    res = client.patch(f"/api/pipelines/{rentals['id']}", headers=h, json={"is_default": False})
    assert res.status_code == 400
    assert client.delete(f"/api/pipelines/{rentals['id']}", headers=h).status_code == 400

    # A new default pipeline takes the flag from the current one.
    third = client.post(
        "/api/pipelines",
        headers=h,
        json={"name": "Third", "is_default": True, "stages": [{"name": "Only"}]},
    ).json()
    assert default_pipeline(client, h)["id"] == third["id"]

    assert client.delete(f"/api/pipelines/{sales['id']}", headers=h).status_code == 204
    assert client.get(f"/api/pipelines/{sales['id']}", headers=h).status_code == 404
    assert len(client.get("/api/pipelines", headers=h).json()) == 2


def test_pipeline_needs_a_stage(client, make_user):
    h = auth(make_user("manager"))
    res = client.post("/api/pipelines", headers=h, json={"name": "Empty", "stages": []})
    assert res.status_code == 422


def test_agent_cannot_manage_pipelines(client, make_user):
    h = auth(make_user("agent"))
    sales = default_pipeline(client, h)
    pid, sid = sales["id"], sales["stages"][0]["id"]
    assert client.get(f"/api/pipelines/{pid}", headers=h).status_code == 200

    body = {"name": "X", "stages": [{"name": "A"}]}
    assert client.post("/api/pipelines", headers=h, json=body).status_code == 403
    assert client.patch(f"/api/pipelines/{pid}", headers=h, json={"name": "X"}).status_code == 403
    assert client.delete(f"/api/pipelines/{pid}", headers=h).status_code == 403
    stages = f"/api/pipelines/{pid}/stages"
    assert client.post(stages, headers=h, json={"name": "X"}).status_code == 403
    assert client.patch(f"{stages}/{sid}", headers=h, json={"name": "X"}).status_code == 403
    assert client.delete(f"{stages}/{sid}", headers=h).status_code == 403
    order = [s["id"] for s in sales["stages"]]
    assert client.put(f"{stages}/order", headers=h, json={"stage_ids": order}).status_code == 403


def test_stage_add_update_delete(client, make_user):
    h = auth(make_user("manager"))
    sales = default_pipeline(client, h)
    stages = f"/api/pipelines/{sales['id']}/stages"

    res = client.post(stages, headers=h, json={"name": "Visit", "probability": 40})
    assert res.status_code == 201, res.text
    visit = res.json()
    assert visit["position"] == 6

    res = client.patch(f"{stages}/{visit['id']}", headers=h, json={"name": "Site visit"})
    assert res.json()["name"] == "Site visit"

    # A stage that still has deals cannot be deleted.
    new_deal(client, h, stage_id=visit["id"])
    assert client.delete(f"{stages}/{visit['id']}", headers=h).status_code == 400

    # Deleting an empty stage closes the gap in positions.
    qualified = stage_id(sales, "Qualified")
    assert client.delete(f"{stages}/{qualified}", headers=h).status_code == 204
    after = client.get(f"/api/pipelines/{sales['id']}", headers=h).json()["stages"]
    assert "Qualified" not in [s["name"] for s in after]
    assert [s["position"] for s in after] == list(range(len(after)))

    # Unknown stage -> 404.
    assert client.patch(f"{stages}/{sales['id']}", headers=h, json={}).status_code == 404


def test_cannot_delete_last_stage(client, make_user):
    h = auth(make_user("manager"))
    pipeline = client.post(
        "/api/pipelines", headers=h, json={"name": "One", "stages": [{"name": "Only"}]}
    ).json()
    only = pipeline["stages"][0]["id"]
    res = client.delete(f"/api/pipelines/{pipeline['id']}/stages/{only}", headers=h)
    assert res.status_code == 400


def test_cannot_delete_pipeline_with_deals(client, make_user):
    h = auth(make_user("manager"))
    pipeline = client.post(
        "/api/pipelines", headers=h, json={"name": "Busy", "stages": [{"name": "A"}]}
    ).json()
    new_deal(client, h, pipeline_id=pipeline["id"])
    assert client.delete(f"/api/pipelines/{pipeline['id']}", headers=h).status_code == 400


def test_reorder_stages(client, make_user):
    h = auth(make_user("manager"))
    sales = default_pipeline(client, h)
    url = f"/api/pipelines/{sales['id']}/stages/order"
    ids = [s["id"] for s in sales["stages"]]

    res = client.put(url, headers=h, json={"stage_ids": list(reversed(ids))})
    assert res.status_code == 200, res.text
    assert [s["id"] for s in res.json()["stages"]] == list(reversed(ids))
    assert [s["position"] for s in res.json()["stages"]] == list(range(6))

    # Missing, duplicated or foreign stage ids are refused.
    assert client.put(url, headers=h, json={"stage_ids": ids[:-1]}).status_code == 400
    assert client.put(url, headers=h, json={"stage_ids": [*ids[:-1], ids[0]]}).status_code == 400
    other = client.post(
        "/api/pipelines", headers=h, json={"name": "Other", "stages": [{"name": "A"}]}
    ).json()
    foreign = [*ids[:-1], other["stages"][0]["id"]]
    assert client.put(url, headers=h, json={"stage_ids": foreign}).status_code == 400


def test_stage_validation(client, make_user):
    h = auth(make_user("manager"))
    sales = default_pipeline(client, h)
    stages = f"/api/pipelines/{sales['id']}/stages"
    assert client.post(stages, headers=h, json={"name": "X", "probability": 101}).status_code == 422
    both = {"name": "X", "is_won": True, "is_lost": True}
    assert client.post(stages, headers=h, json=both).status_code == 422
    # On update the check uses the merged values: Won stage + is_lost=true is refused.
    won = stage_id(sales, "Won")
    assert client.patch(f"{stages}/{won}", headers=h, json={"is_lost": True}).status_code == 400


# --- deals -----------------------------------------------------------------------------------


def test_deal_crud(client, make_user):
    admin = auth(make_user("admin"))
    field = {"record_type": "deal", "key": "source", "label": "Source", "field_type": "text"}
    assert client.post("/api/custom-fields", headers=admin, json=field).status_code == 201
    manager = make_user("manager")
    h = auth(manager)
    sales = default_pipeline(client, h)
    contact = client.post("/api/contacts", headers=h, json={"name": "Leila"}).json()

    deal = new_deal(client, h, title="Villa sale", value=250000, contact_id=contact["id"])
    assert deal["pipeline_id"] == sales["id"]
    assert deal["stage_id"] == stage_id(sales, "New")  # first stage of the default pipeline
    assert deal["status"] == "open" and deal["closed_at"] is None
    assert deal["owner_id"] == str(manager.id)
    assert deal["currency"] == get_settings().default_currency.upper()
    assert deal["value"] == "250000.00"

    res = client.patch(
        f"/api/deals/{deal['id']}",
        headers=h,
        json={"value": "260000.5", "currency": "eur", "custom_data": {"source": "web"}},
    )
    assert res.status_code == 200, res.text
    assert res.json()["value"] == "260000.50"
    assert res.json()["currency"] == "EUR"
    assert res.json()["custom_data"] == {"source": "web"}
    assert client.get(f"/api/deals/{deal['id']}", headers=h).json()["value"] == "260000.50"

    new_deal(client, h, title="Flat rental", stage_id=stage_id(sales, "Won"))
    listing = client.get("/api/deals", headers=h, params={"q": "villa"}).json()
    assert [d["title"] for d in listing["items"]] == ["Villa sale"]
    won = client.get("/api/deals", headers=h, params={"status": "won"}).json()
    assert [d["title"] for d in won["items"]] == ["Flat rental"]
    by_contact = client.get("/api/deals", headers=h, params={"contact_id": contact["id"]}).json()
    assert by_contact["total"] == 1

    assert client.delete(f"/api/deals/{deal['id']}", headers=h).status_code == 204
    assert client.get(f"/api/deals/{deal['id']}", headers=h).status_code == 404
    assert client.get("/api/deals", headers=h).json()["total"] == 1


def test_deal_validation(client, make_user):
    h = auth(make_user("manager"))
    sales = default_pipeline(client, h)
    other = client.post(
        "/api/pipelines", headers=h, json={"name": "Other", "stages": [{"name": "A"}]}
    ).json()

    assert client.post("/api/deals", headers=h, json={}).status_code == 422  # title
    assert client.post("/api/deals", headers=h, json={"title": "X", "value": -1}).status_code == 422
    bad_currency = {"title": "X", "currency": "EURO"}
    assert client.post("/api/deals", headers=h, json=bad_currency).status_code == 422

    mismatch = {"title": "X", "pipeline_id": sales["id"], "stage_id": other["stages"][0]["id"]}
    assert client.post("/api/deals", headers=h, json=mismatch).status_code == 400
    unknown_contact = {"title": "X", "contact_id": sales["id"]}
    assert client.post("/api/deals", headers=h, json=unknown_contact).status_code == 400

    deal = new_deal(client, h)
    url = f"/api/deals/{deal['id']}"
    assert client.patch(url, headers=h, json={"title": None}).status_code == 400
    # The stage only changes through /move (history + events), never through PATCH.
    stage = stage_id(sales, "Won")
    assert client.patch(url, headers=h, json={"stage_id": stage}).status_code == 422


def test_move_records_history_status_and_lost_reason(client, make_user):
    h = auth(make_user("manager"))
    sales = default_pipeline(client, h)
    deal = new_deal(client, h)
    url = f"/api/deals/{deal['id']}"

    res = move(client, h, deal["id"], stage_id(sales, "Won"))
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "won" and res.json()["closed_at"] is not None
    assert res.json()["lost_reason"] is None

    # lost_reason only makes sense when moving to a lost stage.
    res = move(client, h, deal["id"], stage_id(sales, "Proposal"), lost_reason="Too expensive")
    assert res.status_code == 400

    res = move(client, h, deal["id"], stage_id(sales, "Lost"), lost_reason="Too expensive")
    assert res.json()["status"] == "lost" and res.json()["lost_reason"] == "Too expensive"
    assert res.json()["closed_at"] is not None

    # Same stage: no new history row, but the reason can be corrected.
    res = move(client, h, deal["id"], stage_id(sales, "Lost"), lost_reason="Bought elsewhere")
    assert res.json()["lost_reason"] == "Bought elsewhere"

    # Reopening clears closed_at and lost_reason.
    res = move(client, h, deal["id"], stage_id(sales, "Negotiation"))
    assert res.json()["status"] == "open"
    assert res.json()["closed_at"] is None and res.json()["lost_reason"] is None
    assert client.get(url, headers=h).json()["lost_reason"] is None

    history = client.get(f"{url}/history", headers=h).json()
    names = {s["id"]: s["name"] for s in sales["stages"]}
    assert [(names.get(r["from_stage_id"]), names[r["to_stage_id"]]) for r in history] == [
        (None, "New"),
        ("New", "Won"),
        ("Won", "Lost"),
        ("Lost", "Negotiation"),
    ]

    # Unknown stage in the body -> 400.
    assert move(client, h, deal["id"], deal["id"]).status_code == 400


def test_move_to_another_pipeline(client, make_user):
    h = auth(make_user("manager"))
    other = client.post(
        "/api/pipelines", headers=h, json={"name": "Other", "stages": [{"name": "A"}]}
    ).json()
    deal = new_deal(client, h)
    res = move(client, h, deal["id"], other["stages"][0]["id"])
    assert res.json()["pipeline_id"] == other["id"]
    listing = client.get("/api/deals", headers=h, params={"pipeline_id": other["id"]}).json()
    assert listing["total"] == 1


def test_stage_flag_change_updates_deals(client, make_user):
    h = auth(make_user("manager"))
    sales = default_pipeline(client, h)
    stages = f"/api/pipelines/{sales['id']}/stages"
    negotiation = stage_id(sales, "Negotiation")
    deal = new_deal(client, h, stage_id=negotiation)
    url = f"/api/deals/{deal['id']}"

    client.patch(f"{stages}/{negotiation}", headers=h, json={"is_lost": True})
    lost = client.get(url, headers=h).json()
    assert lost["status"] == "lost" and lost["closed_at"] is not None

    client.patch(f"{stages}/{negotiation}", headers=h, json={"is_lost": False, "is_won": True})
    won = client.get(url, headers=h).json()
    assert won["status"] == "won" and won["closed_at"] is not None

    # Reopening through the stage also clears the lost reason.
    move(client, h, deal["id"], stage_id(sales, "Lost"), lost_reason="No budget")
    lost_stage = stage_id(sales, "Lost")
    client.patch(f"{stages}/{lost_stage}", headers=h, json={"is_lost": False})
    reopened = client.get(url, headers=h).json()
    assert reopened["status"] == "open"
    assert reopened["closed_at"] is None and reopened["lost_reason"] is None


def test_agent_only_sees_own_deals(client, make_user):
    agent_a, agent_b = make_user("agent"), make_user("agent")
    ha, hb = auth(agent_a), auth(agent_b)
    sales = default_pipeline(client, ha)
    mine = new_deal(client, ha, title="Mine")
    new_deal(client, hb, title="Theirs")

    assert [d["title"] for d in client.get("/api/deals", headers=ha).json()["items"]] == ["Mine"]
    # Someone else's deal looks like it doesn't exist.
    assert client.get(f"/api/deals/{mine['id']}", headers=hb).status_code == 404
    assert client.get(f"/api/deals/{mine['id']}/history", headers=hb).status_code == 404
    assert move(client, hb, mine["id"], stage_id(sales, "Won")).status_code == 404
    res = client.patch(f"/api/deals/{mine['id']}", headers=hb, json={"title": "Hacked"})
    assert res.status_code == 404

    board = client.get(f"/api/pipelines/{sales['id']}/kanban", headers=ha).json()
    assert sum(c["count"] for c in board["columns"]) == 1

    manager = make_user("manager")
    assert client.get("/api/deals", headers=auth(manager)).json()["total"] == 2


def test_agent_cannot_delete_or_assign_deals(client, make_user):
    agent, other = make_user("agent"), make_user("agent")
    h = auth(agent)
    deal = new_deal(client, h)
    assert client.delete(f"/api/deals/{deal['id']}", headers=h).status_code == 403
    res = client.patch(f"/api/deals/{deal['id']}", headers=h, json={"owner_id": str(other.id)})
    assert res.status_code == 403
    res = client.post("/api/deals", headers=h, json={"title": "X", "owner_id": str(other.id)})
    assert res.status_code == 403


def test_agent_cannot_link_invisible_contact(client, make_user):
    agent_a, agent_b = make_user("agent"), make_user("agent")
    theirs = client.post("/api/contacts", headers=auth(agent_b), json={"name": "B's"}).json()
    res = client.post(
        "/api/deals", headers=auth(agent_a), json={"title": "X", "contact_id": theirs["id"]}
    )
    assert res.status_code == 400


def test_kanban(client, make_user):
    h = auth(make_user("manager"))
    sales = default_pipeline(client, h)
    new_stage, proposal = stage_id(sales, "New"), stage_id(sales, "Proposal")
    for i in range(3):
        new_deal(client, h, title=f"N{i}", value=100, currency="TND", stage_id=new_stage)
    new_deal(client, h, title="E", value="50.25", currency="EUR", stage_id=new_stage)
    new_deal(client, h, title="No value", stage_id=new_stage)
    new_deal(client, h, title="P", value=1000, currency="TND", stage_id=proposal)

    res = client.get(
        f"/api/pipelines/{sales['id']}/kanban", headers=h, params={"deals_per_stage": 2}
    )
    assert res.status_code == 200, res.text
    board = res.json()
    assert board["pipeline_id"] == sales["id"]
    columns = {c["stage"]["name"]: c for c in board["columns"]}
    assert list(columns) == [s["name"] for s in sales["stages"]]  # empty stages included

    assert columns["New"]["count"] == 5
    assert columns["New"]["totals"] == {"TND": "300.00", "EUR": "50.25"}
    assert len(columns["New"]["deals"]) == 2  # capped, the count is not
    assert columns["Proposal"]["count"] == 1
    assert columns["Proposal"]["totals"] == {"TND": "1000.00"}
    assert (columns["Won"]["count"], columns["Won"]["totals"], columns["Won"]["deals"]) == (
        0,
        {},
        [],
    )

    url = f"/api/pipelines/{sales['id']}/kanban"
    assert client.get(url, headers=h, params={"deals_per_stage": 0}).status_code == 422
    assert client.get(f"/api/pipelines/{proposal}/kanban", headers=h).status_code == 404


def test_deal_events_are_emitted(client, make_user):
    received = []
    bus.subscribe("deal.*", lambda event: received.append((event.name, event.payload)))
    try:
        h = auth(make_user("manager"))
        sales = default_pipeline(client, h)
        deal = new_deal(client, h)
        client.patch(f"/api/deals/{deal['id']}", headers=h, json={"title": "Renamed"})
        move(client, h, deal["id"], stage_id(sales, "Won"))
        client.delete(f"/api/deals/{deal['id']}", headers=h)
    finally:
        bus.clear()
    assert [name for name, _ in received] == [
        "deal.created",
        "deal.updated",
        "deal.stage_changed",
        "deal.deleted",
    ]
    changed = received[2][1]
    assert str(changed["from_stage_id"]) == stage_id(sales, "New")
    assert str(changed["to_stage_id"]) == stage_id(sales, "Won")
    assert changed["status"] == "won"
