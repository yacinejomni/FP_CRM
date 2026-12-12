import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from crm_core.activities import service
from crm_core.activities.models import Activity
from crm_core.activities.schemas import ActivityCreate
from crm_core.audit.models import AuditLog
from crm_core.events import bus
from crm_core.iam.deps import get_principal
from tests.conftest import auth


@pytest.fixture
def manager(make_user) -> dict[str, str]:
    return auth(make_user("manager"))


@pytest.fixture
def events(monkeypatch) -> list:
    received: list = []
    monkeypatch.setattr(bus, "_subscriptions", list(bus._subscriptions))
    bus.subscribe("*", received.append)
    return received


def new_contact(client, headers, name="Sami") -> str:
    res = client.post("/api/contacts", headers=headers, json={"name": name})
    assert res.status_code == 201, res.text
    return res.json()["id"]


def new_activity(client, headers, expected=201, **body) -> dict:
    res = client.post("/api/activities", headers=headers, json=body)
    assert res.status_code == expected, res.text
    return res.json()


def on(record_id: str, record_type="contact") -> dict:
    return {"record_type": record_type, "record_id": record_id}


def iso(dt: datetime) -> str:
    return dt.isoformat()


def ids(items: list[dict]) -> list[str]:
    return [i["id"] for i in items]


# --- creating ----------------------------------------------------------------------------------


def test_create_each_type(client, db, make_user, events):
    me = make_user("agent")
    h = auth(me)
    contact = new_contact(client, h)
    due = datetime.now(UTC) + timedelta(days=2)

    note = new_activity(client, h, type="note", body="Wants a sea view", **on(contact))
    call = new_activity(
        client,
        h,
        type="call",
        subject="First call",
        call_direction="outbound",
        call_outcome="voicemail",
        call_duration_seconds=95,
        **on(contact),
    )
    meeting = new_activity(
        client, h, type="meeting", subject="Visit", due_at=iso(due), **on(contact)
    )
    task = new_activity(client, h, type="task", subject="Send brochure")  # no record

    assert (note["subject"], note["assignee_id"], note["due_at"]) == ("", None, None)
    assert (call["call_direction"], call["call_outcome"], call["call_duration_seconds"]) == (
        "outbound",
        "voicemail",
        95,
    )
    assert meeting["assignee_id"] == task["assignee_id"] == str(me.id)  # default: you
    assert datetime.fromisoformat(meeting["due_at"]) == due
    assert (task["record_type"], task["record_id"], task["done_at"]) == (None, None, None)
    assert all(a["created_by_id"] == str(me.id) for a in (note, call, meeting, task))

    created = [(e.payload["type"]) for e in events if e.name == "activity.created"]
    assert created == ["note", "call", "meeting", "task"]
    entry = db.scalar(select(AuditLog).where(AuditLog.record_id == uuid.UUID(call["id"])))
    assert (entry.record_type, entry.action) == ("activity", "create")
    assert entry.changes["call_outcome"] == {"old": None, "new": "voicemail"}


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"type": "note", "body": "x", "due_at": "2027-01-01T10:00:00Z"}, "due_at"),
        ({"type": "task", "subject": "x", "call_outcome": "busy"}, "call_outcome"),
        ({"type": "meeting", "subject": "x", "call_duration_seconds": 5}, "call_duration_seconds"),
        ({"type": "note", "body": "   "}, "body"),
        ({"type": "call", "subject": ""}, "subject"),
        ({"type": "note", "body": "x"}, "record_type"),  # notes need a record
        ({"type": "task", "subject": "x", "record_type": "contact"}, "record_id"),
        ({"type": "task", "subject": "x", "record_id": str(uuid.uuid4())}, "record_id"),
    ],
)
def test_invalid_activities_are_rejected(client, manager, body, field):
    res = client.post("/api/activities", headers=manager, json=body)
    assert res.status_code == 422, res.text
    assert res.json()["detail"][0]["loc"] == ["body", field]


def test_link_target_must_be_a_known_record_type(client, db, manager):
    contact = new_contact(client, manager)
    task = new_activity(client, manager, type="task", subject="T", **on(contact))
    for record_type in ("activity", "property", "pipeline"):
        res = client.post(
            "/api/activities",
            headers=manager,
            json={"type": "note", "body": "x", **on(task["id"], record_type)},
        )
        assert res.status_code == 422 and res.json()["detail"][0]["loc"] == ["body", "record_type"]
    naive = {"type": "task", "subject": "x", "due_at": "2027-01-01T10:00:00"}
    assert client.post("/api/activities", headers=manager, json=naive).status_code == 422


# --- access ------------------------------------------------------------------------------------


def test_records_you_cannot_see_are_not_found(client, make_user, manager):
    agent = auth(make_user("agent"))
    other_agent = auth(make_user("agent"))
    theirs = new_contact(client, other_agent)
    their_deal = client.post(
        "/api/deals", headers=other_agent, json={"title": "D", "contact_id": theirs}
    ).json()["id"]
    mine = new_contact(client, agent)
    client.delete(f"/api/contacts/{mine}", headers=manager)

    for target in (on(theirs), on(their_deal, "deal"), on(mine), on(str(uuid.uuid4()))):
        res = client.post(
            "/api/activities", headers=agent, json={"type": "note", "body": "x", **target}
        )
        assert res.status_code == 404 and res.json() == {"detail": "Record not found"}
        url = f"/api/activities/timeline/{target['record_type']}/{target['record_id']}"
        assert client.get(url, headers=agent).status_code == 404
    assert (
        client.get(f"/api/activities/timeline/property/{uuid.uuid4()}", headers=agent).status_code
        == 404
    )
    assert (
        client.get(f"/api/activities/timeline/contact/{theirs}", headers=other_agent).status_code
        == 200
    )


def test_who_sees_an_activity(client, make_user):
    alice_user, bob_user = make_user("agent"), make_user("agent")
    alice, bob = auth(alice_user), auth(bob_user)
    boss = auth(make_user("manager"))
    alices_contact = new_contact(client, alice)

    note = new_activity(client, alice, type="note", body="Private", **on(alices_contact))
    for_bob = new_activity(
        client,
        boss,
        type="task",
        subject="Call Alice's client",
        assignee_id=str(bob_user.id),
        **on(alices_contact),
    )
    bobs_own = new_activity(client, bob, type="task", subject="Admin")
    for_alice = new_activity(client, bob, type="task", subject="Created by Bob", assignee_id=None)
    # (agents can only assign to themselves: Bob's task is his)

    def visible(headers) -> set[str]:
        return set(
            ids(
                client.get("/api/activities", headers=headers, params={"size": 100}).json()["items"]
            )
        )

    assert visible(alice) == {note["id"], for_bob["id"]}  # her record's activities
    assert visible(bob) == {for_bob["id"], bobs_own["id"], for_alice["id"]}  # assigned / created
    assert visible(boss) >= {note["id"], for_bob["id"], bobs_own["id"], for_alice["id"]}

    assert client.get(f"/api/activities/{note['id']}", headers=bob).status_code == 404
    assert (
        client.patch(f"/api/activities/{note['id']}", headers=bob, json={"body": "x"}).status_code
        == 404
    )
    assert client.get(f"/api/activities/{for_bob['id']}", headers=bob).status_code == 200
    assert client.get(f"/api/activities/{bobs_own['id']}", headers=alice).status_code == 404


def test_assigning_someone_else_needs_permission(client, make_user, manager):
    agent = auth(make_user("agent"))
    colleague = make_user("agent")
    body = {"type": "task", "subject": "T", "assignee_id": str(colleague.id)}
    res = client.post("/api/activities", headers=agent, json=body)
    assert res.status_code == 403
    task = new_activity(client, agent, type="task", subject="Mine")
    res = client.patch(
        f"/api/activities/{task['id']}", headers=agent, json={"assignee_id": str(colleague.id)}
    )
    assert res.status_code == 403

    assert new_activity(client, manager, **body)["assignee_id"] == str(colleague.id)
    res = client.post(
        "/api/activities", headers=manager, json={**body, "assignee_id": str(uuid.uuid4())}
    )
    assert res.status_code == 422 and res.json()["detail"][0]["loc"] == ["body", "assignee_id"]


# --- update, complete, delete ------------------------------------------------------------------


def test_update_keeps_type_and_record(client, db, manager, events):
    contact = new_contact(client, manager)
    call = new_activity(client, manager, type="call", subject="Call", **on(contact))
    url = f"/api/activities/{call['id']}"

    res = client.patch(
        url, headers=manager, json={"call_outcome": "connected", "body": "Interested"}
    )
    assert res.status_code == 200
    assert (res.json()["call_outcome"], res.json()["body"]) == ("connected", "Interested")
    assert [e.name for e in events if e.name == "activity.updated"] == ["activity.updated"]
    update = db.scalars(select(AuditLog).where(AuditLog.record_id == uuid.UUID(call["id"]))).all()[
        -1
    ]
    assert update.changes["call_outcome"] == {"old": None, "new": "connected"}

    for body in ({"type": "note"}, {"record_id": str(uuid.uuid4())}, {"done_at": None}):
        assert client.patch(url, headers=manager, json=body).status_code == 422  # never changes
    res = client.patch(url, headers=manager, json={"due_at": "2027-01-01T10:00:00Z"})
    assert res.status_code == 422 and res.json()["detail"][0]["loc"] == ["body", "due_at"]
    res = client.patch(url, headers=manager, json={"subject": None})
    assert res.status_code == 422 and res.json()["detail"][0]["loc"] == ["body", "subject"]


def test_complete_and_reopen(client, db, manager, events):
    task = new_activity(client, manager, type="task", subject="Send offer")
    url = f"/api/activities/{task['id']}"

    done = client.post(f"{url}/complete", headers=manager).json()
    assert done["done_at"] is not None
    again = client.post(f"{url}/complete", headers=manager).json()
    assert again["done_at"] == done["done_at"]  # already done: unchanged
    assert client.post(f"{url}/reopen", headers=manager).json()["done_at"] is None
    assert [e.name for e in events if e.name.startswith("task.")] == [
        "task.completed",
        "task.reopened",
    ]

    contact = new_contact(client, manager)
    meeting = new_activity(client, manager, type="meeting", subject="Visit", **on(contact))
    client.post(f"/api/activities/{meeting['id']}/complete", headers=manager)
    assert "meeting.completed" in [e.name for e in events]

    note = new_activity(client, manager, type="note", body="x", **on(contact))
    res = client.post(f"/api/activities/{note['id']}/complete", headers=manager)
    assert res.status_code == 422 and res.json()["detail"][0]["loc"] == ["body", "type"]

    changes = [
        e.changes
        for e in db.scalars(select(AuditLog).where(AuditLog.record_id == uuid.UUID(task["id"])))
    ]
    assert [set(c) for c in changes[1:]] == [{"done_at"}, {"done_at"}]  # audited


def test_delete(client, make_user, manager, events):
    agent = auth(make_user("agent"))
    contact = new_contact(client, agent)
    note = new_activity(client, agent, type="note", body="x", **on(contact))
    url = f"/api/activities/{note['id']}"

    assert client.delete(url, headers=agent).status_code == 403  # agents don't delete
    assert client.delete(url, headers=manager).status_code == 204
    assert client.get(url, headers=agent).status_code == 404
    assert (
        client.get(f"/api/activities/timeline/contact/{contact}", headers=agent).json()["total"]
        == 0
    )
    assert "activity.deleted" in [e.name for e in events]


# --- lists, timeline, my tasks -----------------------------------------------------------------


def test_list_filters(client, make_user, manager):
    agent_user = make_user("agent")
    contact, other = new_contact(client, manager), new_contact(client, manager, name="Other")
    note = new_activity(client, manager, type="note", body="x", **on(contact))
    open_task = new_activity(client, manager, type="task", subject="Open", **on(contact))
    done_task = new_activity(client, manager, type="task", subject="Done", **on(other))
    client.post(f"/api/activities/{done_task['id']}/complete", headers=manager)
    theirs = new_activity(
        client, manager, type="task", subject="Theirs", assignee_id=str(agent_user.id)
    )

    def listed(**params) -> list[str]:
        res = client.get("/api/activities", headers=manager, params=params)
        assert res.status_code == 200, res.text
        return ids(res.json()["items"])

    assert listed() == [theirs["id"], done_task["id"], open_task["id"], note["id"]]  # newest first
    assert listed(type="note") == [note["id"]]
    assert listed(open=True) == [theirs["id"], open_task["id"]]
    assert listed(open=False) == [done_task["id"]]
    assert listed(record_type="contact", record_id=contact) == [open_task["id"], note["id"]]
    assert listed(assignee_id=str(agent_user.id)) == [theirs["id"]]


def test_timeline_is_newest_first(client, manager):
    contact, other = new_contact(client, manager), new_contact(client, manager, name="Other")
    first = new_activity(client, manager, type="note", body="1", **on(contact))
    second = new_activity(client, manager, type="call", subject="2", **on(contact))
    new_activity(client, manager, type="note", body="elsewhere", **on(other))
    third = new_activity(client, manager, type="meeting", subject="3", **on(contact))
    deleted = new_activity(client, manager, type="note", body="gone", **on(contact))
    client.delete(f"/api/activities/{deleted['id']}", headers=manager)

    url = f"/api/activities/timeline/contact/{contact}"
    page = client.get(url, headers=manager).json()
    assert page["total"] == 3 and ids(page["items"]) == [third["id"], second["id"], first["id"]]
    second_page = client.get(url, headers=manager, params={"size": 2, "page": 2}).json()
    assert ids(second_page["items"]) == [first["id"]]


def test_my_tasks(client, make_user, manager):
    me = make_user("agent")
    h = auth(me)
    now = datetime.now(UTC)
    overdue = new_activity(
        client, h, type="task", subject="Late", due_at=iso(now - timedelta(hours=2))
    )
    later = new_activity(
        client, h, type="task", subject="Later", due_at=iso(now + timedelta(days=3))
    )
    soon = new_activity(client, h, type="task", subject="Soon", due_at=iso(now + timedelta(days=2)))
    someday = new_activity(client, h, type="task", subject="Someday")
    done = new_activity(client, h, type="task", subject="Done", due_at=iso(now - timedelta(days=1)))
    client.post(f"/api/activities/{done['id']}/complete", headers=h)
    gone = new_activity(client, h, type="task", subject="Gone")
    client.delete(f"/api/activities/{gone['id']}", headers=manager)
    contact = new_contact(client, h)
    new_activity(client, h, type="meeting", subject="Not a task", due_at=iso(now), **on(contact))
    new_activity(client, manager, type="task", subject="Not mine", due_at=iso(now))

    res = client.get("/api/activities/my-tasks", headers=h)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["timezone"] == "UTC"  # DEFAULT_TIMEZONE
    assert ids(body["overdue"]) == [overdue["id"]]
    assert ids(body["upcoming"]) == [soon["id"], later["id"]]  # earliest due first
    assert ids(body["no_due_date"]) == [someday["id"]]
    assert body["today"] == []

    assert (
        client.get("/api/activities/my-tasks", headers=h, params={"tz": "Africa/Tunis"}).json()[
            "timezone"
        ]
        == "Africa/Tunis"
    )
    res = client.get("/api/activities/my-tasks", headers=h, params={"tz": "Mars/Olympus"})
    assert res.status_code == 422 and res.json()["detail"][0]["loc"] == ["query", "tz"]


def test_today_depends_on_the_timezone(db, make_user):
    """20:00 UTC = 21:00 in Tunis (UTC+1). A task due at 23:30 UTC is still today in UTC,
    but already tomorrow (00:30) in Tunis."""
    principal = get_principal(make_user("agent"))
    now = datetime(2026, 12, 12, 20, 0, tzinfo=UTC)

    def task(subject: str, due: datetime) -> Activity:
        data = ActivityCreate(type="task", subject=subject, due_at=due)
        return service.create_activity(db, principal, data)

    late = task("late", datetime(2026, 12, 12, 19, 0, tzinfo=UTC))
    evening = task("evening", datetime(2026, 12, 12, 22, 30, tzinfo=UTC))  # 23:30 Tunis
    midnight = task("midnight", datetime(2026, 12, 12, 23, 30, tzinfo=UTC))  # 00:30 Tunis
    tomorrow = task("tomorrow", datetime(2026, 12, 13, 9, 0, tzinfo=UTC))

    def groups(timezone: str) -> dict[str, list[str]]:
        result = service.my_tasks(db, principal, timezone, now=now)
        return {name: [t.subject for t in tasks] for name, tasks in result.items()}

    assert groups("UTC") == {
        "overdue": [late.subject],
        "today": [evening.subject, midnight.subject],
        "upcoming": [tomorrow.subject],
        "no_due_date": [],
    }
    assert groups("Africa/Tunis") == {
        "overdue": [late.subject],
        "today": [evening.subject],
        "upcoming": [midnight.subject, tomorrow.subject],
        "no_due_date": [],
    }


def test_permissions(client, make_user):
    nobody = auth(make_user())  # no role
    for url in ("/api/activities", "/api/activities/my-tasks", f"/api/activities/{uuid.uuid4()}"):
        assert client.get(url, headers=nobody).status_code == 403
    assert (
        client.post(
            "/api/activities", headers=nobody, json={"type": "task", "subject": "x"}
        ).status_code
        == 403
    )
