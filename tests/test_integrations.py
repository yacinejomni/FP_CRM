import argparse
import logging
import uuid
from collections.abc import Callable
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Any

import pytest
from sqlalchemy import delete, inspect, select
from sqlalchemy.orm import Session

from crm_core import cli, modules
from crm_core.contacts.models import Contact
from crm_core.db import set_actor
from crm_core.events import bus
from crm_core.integrations import worker
from crm_core.integrations.adapters import PermanentSyncError, SyncContext, SyncError
from crm_core.integrations.models import ExternalRef, SyncJob
from crm_core.pipeline.models import Stage
from tests.conftest import auth


class FakeAdapter:
    """In-memory external system. Registered as its own factory: calling it returns itself."""

    def __init__(self, system: str = "fake", record_types=("contact", "deal")) -> None:
        self.system = system
        self.record_types = frozenset(record_types)
        self.records: dict[str, dict[str, Any]] = {}  # the "external system"
        self.pushes: list[dict[str, Any]] = []
        self.deletes: list[str] = []
        self.errors: list[Exception] = []  # raised by the next calls, in order
        self.during_push: Callable[[], None] | None = None  # runs once, mid-push

    def __call__(self, settings) -> "FakeAdapter":
        return self

    def push(self, ctx: SyncContext, record: Any) -> str:
        if self.errors:
            raise self.errors.pop(0)
        data = {a.key: getattr(record, a.key) for a in inspect(record).mapper.column_attrs}
        if ctx.record_type == "deal" and record.contact_id is not None:
            data["contact"] = ctx.require_external_id("contact", record.contact_id)
        if self.during_push:  # e.g. a user edits the record while we are sending it
            hook, self.during_push = self.during_push, None
            hook()
        external_id = ctx.external_id or f"{self.system}-{len(self.records) + 1}"
        self.records[external_id] = data
        self.pushes.append({"record_type": ctx.record_type, "given": ctx.external_id, **data})
        return external_id

    def delete(self, ctx: SyncContext) -> None:
        if self.errors:
            raise self.errors.pop(0)
        assert ctx.external_id is not None
        self.records.pop(ctx.external_id)
        self.deletes.append(ctx.external_id)


def register(monkeypatch, *adapters: FakeAdapter) -> None:
    """What load_modules() does for modules declaring `sync_adapters`."""
    registered = {a.system: a for a in adapters}
    monkeypatch.setattr(modules, "_active_sync_adapters", MappingProxyType(registered))
    monkeypatch.setattr(modules, "all_sync_adapters", lambda _modules: dict(registered))


@pytest.fixture
def fake(monkeypatch) -> FakeAdapter:
    adapter = FakeAdapter()
    register(monkeypatch, adapter)
    return adapter


@pytest.fixture
def manager(client, make_user) -> dict[str, str]:
    return auth(make_user("manager"))


def run(db, settings, *adapters: FakeAdapter, now=None) -> worker.SyncSummary:
    return worker.run_once(
        lambda: nullcontext(db), {a.system: a for a in adapters}, settings, now=now
    )


def jobs(db, record_id=None) -> list[SyncJob]:
    stmt = select(SyncJob).order_by(SyncJob.created_at, SyncJob.id)
    if record_id is not None:
        stmt = stmt.where(SyncJob.record_id == uuid.UUID(str(record_id)))
    return list(db.scalars(stmt.execution_options(populate_existing=True)))


def link(db, record_id, system="fake") -> ExternalRef | None:
    return db.scalar(
        select(ExternalRef)
        .where(ExternalRef.record_id == uuid.UUID(str(record_id)), ExternalRef.system == system)
        .execution_options(populate_existing=True)
    )


def new_contact(client, headers, name="Sami") -> str:
    res = client.post("/api/contacts", headers=headers, json={"name": name})
    assert res.status_code == 201, res.text
    return res.json()["id"]


def later(seconds: float) -> datetime:
    return datetime.now(UTC) + timedelta(seconds=seconds)


# --- queueing (same transaction) ---------------------------------------------------------------


def test_a_change_queues_a_job_and_a_pending_link(client, db, fake, manager):
    contact_id = new_contact(client, manager)
    [job] = jobs(db)
    assert (job.system, job.record_type, str(job.record_id)) == ("fake", "contact", contact_id)
    assert (job.action, job.status, job.attempts) == ("create", "pending", 0)
    ref = link(db, contact_id)
    assert (ref.sync_status, ref.external_id) == ("pending", None)

    # Record types the adapter does not handle are not queued.
    stage = db.scalars(select(Stage)).first()
    stage.name = "Renamed"
    db.commit()
    assert len(jobs(db)) == 1


def test_no_adapter_no_queue(client, db, manager):
    new_contact(client, manager)
    assert jobs(db) == []


def test_rolled_back_change_leaves_no_job(db, fake, make_user):
    owner = make_user()
    savepoint = db.begin_nested()
    contact = Contact(name="Ghost", owner_id=owner.id)
    db.add(contact)
    db.flush()
    assert len(jobs(db, contact.id)) == 1  # written in the same flush
    savepoint.rollback()
    assert jobs(db, contact.id) == []
    assert link(db, contact.id) is None


def test_changes_before_a_sync_are_merged(client, db, fake, manager):
    contact_id = new_contact(client, manager)
    url = f"/api/contacts/{contact_id}"
    client.patch(url, headers=manager, json={"city": "Tunis"})
    client.patch(url, headers=manager, json={"city": "Sfax"})
    client.patch(url, headers=manager, json={"city": "Sfax"})  # no change: nothing to merge
    assert [(j.action, j.status) for j in jobs(db)] == [("create", "pending")]

    client.delete(url, headers=manager)
    assert [(j.action, j.status) for j in jobs(db)] == [("delete", "pending")]


def test_changes_made_by_the_sync_itself_are_not_sent_back(client, db, monkeypatch, manager):
    fake, other = FakeAdapter("fake"), FakeAdapter("other")
    register(monkeypatch, fake, other)
    contact = db.get(Contact, uuid.UUID(new_contact(client, manager)))
    run(db, settings_for(), fake, other)

    set_actor(db, None, "sync:fake")  # e.g. the fake adapter brought a field back
    contact.city = "Bizerte"
    db.commit()
    pending = [j.system for j in jobs(db) if j.status == "pending"]
    assert pending == ["other"]


# --- worker ------------------------------------------------------------------------------------


def settings_for(**changes):
    from crm_core.config import Settings

    return Settings(environment="test", **changes)


def test_worker_sends_the_record_and_stores_its_external_id(client, db, fake, manager, settings):
    contact_id = new_contact(client, manager, name="Leila")
    summary = run(db, settings, fake)
    assert (summary.done, summary.retried, summary.failed) == (1, 0, 0)

    assert fake.pushes[0]["given"] is None and fake.pushes[0]["name"] == "Leila"
    ref = link(db, contact_id)
    assert (ref.sync_status, ref.external_id, ref.last_error) == ("synced", "fake-1", None)
    assert ref.last_synced_at is not None
    [job] = jobs(db)
    assert (job.status, job.attempts) == ("done", 1) and job.processed_at is not None

    # A later change: a new job, sent with the stored external id, same link.
    client.patch(f"/api/contacts/{contact_id}", headers=manager, json={"city": "Nabeul"})
    assert run(db, settings, fake).done == 1
    assert fake.pushes[-1]["given"] == "fake-1" and fake.pushes[-1]["city"] == "Nabeul"
    assert fake.records["fake-1"]["city"] == "Nabeul"
    assert db.scalar(select(ExternalRef.id).where(ExternalRef.record_id == ref.record_id))
    assert [j.action for j in jobs(db)] == ["create", "update"]


def test_jobs_are_processed_oldest_first(client, db, fake, manager, settings):
    names = ["First", "Second", "Third"]
    for name in names:
        new_contact(client, manager, name=name)
    run(db, settings, fake)
    assert [p["name"] for p in fake.pushes] == names


def test_failures_are_retried_with_growing_delays(client, db, fake, manager, settings):
    contact_id = new_contact(client, manager)
    fake.errors = [SyncError("Odoo is down"), SyncError("Odoo is down")]

    assert run(db, settings, fake).retried == 1
    [job] = jobs(db)
    assert (job.status, job.attempts, job.last_error) == (
        "pending",
        1,
        "SyncError: Odoo is down",
    )
    first_retry = job.next_attempt_at
    assert timedelta(seconds=29) < first_retry - datetime.now(UTC) <= timedelta(seconds=30)

    assert run(db, settings, fake).total == 0  # not due yet
    assert run(db, settings, fake, now=later(31)).retried == 1
    [job] = jobs(db)
    assert job.attempts == 2
    assert timedelta(seconds=59) < job.next_attempt_at - later(31) <= timedelta(seconds=60)

    assert run(db, settings, fake, now=later(100)).done == 1
    [job] = jobs(db)
    assert (job.status, job.attempts, job.last_error) == ("done", 3, None)
    assert link(db, contact_id).sync_status == "synced"


def test_gives_up_after_max_attempts_and_reports_it(client, db, fake, manager, monkeypatch):
    settings = settings_for(sync_max_attempts=2)
    failures = []
    monkeypatch.setattr(bus, "_subscriptions", list(bus._subscriptions))
    bus.subscribe("integration.sync_failed", failures.append)
    contact_id = new_contact(client, manager)
    fake.errors = [SyncError("timeout"), SyncError("still down")]

    assert run(db, settings, fake).retried == 1
    assert run(db, settings, fake, now=later(60)).failed == 1
    [job] = jobs(db)
    assert (job.status, job.attempts, job.last_error) == ("failed", 2, "SyncError: still down")
    ref = link(db, contact_id)
    assert (ref.sync_status, ref.last_error) == ("error", "SyncError: still down")
    assert run(db, settings, fake, now=later(10_000)).total == 0  # never retried again

    [event] = failures
    assert event.payload["record_id"] == uuid.UUID(contact_id)
    assert (event.payload["system"], event.payload["error"]) == ("fake", "SyncError: still down")


def test_permanent_error_fails_at_once(client, db, fake, manager, settings):
    contact_id = new_contact(client, manager)
    fake.errors = [PermanentSyncError("Invalid VAT number")]
    assert run(db, settings, fake).failed == 1
    [job] = jobs(db)
    assert (job.status, job.attempts) == ("failed", 1)
    assert link(db, contact_id).sync_status == "error"


def test_unexpected_errors_are_retried_and_logged(client, db, fake, manager, settings, caplog):
    new_contact(client, manager)
    fake.errors = [KeyError("bug in the adapter")]
    with caplog.at_level(logging.ERROR, logger="crm_core.integrations.worker"):
        assert run(db, settings, fake).retried == 1
    assert "Traceback" in caplog.text and "bug in the adapter" in caplog.text
    assert jobs(db)[0].last_error == "KeyError: 'bug in the adapter'"


def test_deleted_records_are_deleted_there_too(client, db, fake, manager, settings):
    synced = new_contact(client, manager, name="Synced")
    run(db, settings, fake)
    client.delete(f"/api/contacts/{synced}", headers=manager)
    assert run(db, settings, fake).done == 1
    assert fake.deletes == ["fake-1"] and fake.records == {}
    assert link(db, synced).sync_status == "deleted"

    never_sent = new_contact(client, manager, name="Gone")
    client.delete(f"/api/contacts/{never_sent}", headers=manager)  # before any sync
    assert run(db, settings, fake).done == 1
    assert fake.deletes == ["fake-1"] and len(fake.pushes) == 1  # nothing sent
    assert link(db, never_sent).sync_status == "deleted"


def test_each_system_is_synced_and_retried_on_its_own(client, db, monkeypatch, manager, settings):
    fake, other = FakeAdapter("fake"), FakeAdapter("other")
    register(monkeypatch, fake, other)
    contact_id = new_contact(client, manager)
    other.errors = [SyncError("other is down")]

    summary = run(db, settings, fake, other)
    assert (summary.done, summary.retried) == (1, 1)
    refs = {r.system: r for r in db.scalars(select(ExternalRef))}
    assert (refs["fake"].sync_status, refs["other"].sync_status) == ("synced", "pending")
    assert (refs["fake"].external_id, refs["other"].external_id) == ("fake-1", None)

    assert run(db, settings, fake, other, now=later(60)).done == 1
    assert link(db, contact_id, "other").external_id == "other-1"
    assert len(fake.pushes) == 1  # fake was not sent twice


def test_jobs_of_a_disabled_system_wait(client, db, fake, manager, settings):
    new_contact(client, manager)
    assert run(db, settings).total == 0  # worker without the "fake" adapter
    [job] = jobs(db)
    assert (job.status, job.attempts) == ("pending", 0)


# --- concurrency -------------------------------------------------------------------------------


def test_change_during_processing_is_synced_afterwards(client, db, fake, manager, settings):
    """The worker commits `processing` before calling the adapter: a change committed while
    the job is being sent gets its own pending job instead of being merged and lost."""
    contact_id = new_contact(client, manager)

    def user_edits_the_contact():
        res = client.patch(f"/api/contacts/{contact_id}", headers=manager, json={"city": "Sousse"})
        assert res.status_code == 200
        assert [(j.action, j.status) for j in jobs(db)] == [
            ("create", "processing"),
            ("update", "pending"),
        ]

    fake.during_push = user_edits_the_contact
    assert run(db, settings, fake).done == 2
    assert [p["city"] for p in fake.pushes] == [None, "Sousse"]  # old state, then the change
    assert fake.records["fake-1"]["city"] == "Sousse"
    assert [j.status for j in jobs(db)] == ["done", "done"]


def test_a_job_stuck_in_processing_is_claimed_again(client, db, fake, manager):
    settings = settings_for(sync_claim_timeout_seconds=600, sync_max_attempts=2)
    new_contact(client, manager)
    worker.claim_next(db, datetime.now(UTC), settings, ["fake"])  # worker dies here

    assert run(db, settings, fake, now=later(300)).total == 0  # maybe still running
    assert run(db, settings, fake, now=later(601)).done == 1
    [job] = jobs(db)
    assert (job.status, job.attempts) == ("done", 2)

    # A job that keeps killing the worker is not claimed forever.
    client.patch(f"/api/contacts/{job.record_id}", headers=manager, json={"city": "Kef"})
    for minutes in (0, 11):
        worker.claim_next(db, later(minutes * 60), settings, ["fake"])
    assert run(db, settings, fake, now=later(30 * 60)).failed == 1
    assert jobs(db)[-1].last_error == "Gave up: the worker stopped while processing it"


def test_two_workers_never_take_the_same_job(engine, settings):
    """Real commits on two connections: the test transaction would hide the rows."""
    system = f"lock-{uuid.uuid4().hex[:8]}"
    with Session(engine) as setup:
        rows = [
            SyncJob(system=system, record_type="contact", record_id=uuid.uuid4(), action="create")
            for _ in range(2)
        ]
        setup.add_all(rows)
        setup.commit()
        first_id, second_id = (j.id for j in sorted(rows, key=lambda j: (j.created_at, j.id)))
    try:
        now = later(1)
        with Session(engine) as a, Session(engine) as b:
            locked = a.scalars(worker.due_jobs(now, settings, [system])).first()  # not committed
            assert locked.id == first_id
            claimed = worker.claim_next(b, now, settings, [system])
            assert claimed.id == second_id  # skipped the locked one instead of waiting
            assert worker.claim_next(b, now, settings, [system]) is None
            a.rollback()
    finally:
        with Session(engine) as cleanup:
            cleanup.execute(delete(SyncJob).where(SyncJob.system == system))
            cleanup.commit()


# --- dependencies ------------------------------------------------------------------------------


def test_a_deal_waits_until_its_contact_is_synced(client, db, fake, manager, settings):
    contact_id = new_contact(client, manager)
    deal = client.post(
        "/api/deals", headers=manager, json={"title": "Villa", "contact_id": contact_id}
    ).json()
    fake.errors = [SyncError("Odoo is down")]  # the contact's push fails once

    summary = run(db, settings, fake)
    assert (summary.done, summary.retried) == (0, 2)
    deal_job = jobs(db, deal["id"])[0]
    assert deal_job.last_error == f"SyncError: contact {contact_id} is not synced to fake yet"
    assert fake.pushes == []

    assert run(db, settings, fake, now=later(60)).done == 2  # contact first (oldest)
    assert [p["record_type"] for p in fake.pushes] == ["contact", "deal"]
    assert fake.pushes[1]["contact"] == link(db, contact_id).external_id == "fake-1"
    assert link(db, deal["id"]).sync_status == "synced"


# --- CLI ---------------------------------------------------------------------------------------


def test_sync_command(client, db, fake, manager, monkeypatch, capsys):
    new_contact(client, manager)
    monkeypatch.setattr(cli, "get_session_factory", lambda: lambda: nullcontext(db))
    cli.cmd_sync(argparse.Namespace(once=True, system=None, limit=100))
    out = capsys.readouterr().out
    assert "Syncing with fake." in out and "Sync: 1 done, 0 to retry, 0 failed." in out
    assert jobs(db)[0].status == "done"

    cli.cmd_sync(argparse.Namespace(once=True, system="odoo", limit=100))
    assert "No sync adapter is enabled for 'odoo'." in capsys.readouterr().out


# --- API ---------------------------------------------------------------------------------------


def test_admin_sees_links_queue_and_status(client, db, fake, make_user, manager, settings):
    admin = auth(make_user("admin"))
    first = new_contact(client, manager, name="First")
    run(db, settings, fake)
    second = new_contact(client, manager, name="Second")
    db.add(SyncJob(system="old", record_type="contact", record_id=uuid.uuid4(), action="update"))
    db.commit()

    status = {s["system"]: s for s in client.get("/api/integrations/status", headers=admin).json()}
    assert status["fake"]["enabled"] is True
    assert status["fake"]["record_types"] == ["contact", "deal"]
    assert (status["fake"]["pending"], status["fake"]["done"], status["fake"]["failed"]) == (
        1,
        1,
        0,
    )
    assert status["fake"]["oldest_pending_at"] is not None
    assert (status["old"]["enabled"], status["old"]["pending"]) == (False, 1)

    [ref] = client.get(f"/api/integrations/refs/contact/{first}", headers=admin).json()
    assert (ref["system"], ref["external_id"], ref["sync_status"]) == ("fake", "fake-1", "synced")
    assert client.get(f"/api/integrations/refs/deal/{first}", headers=admin).json() == []

    queue = client.get("/api/integrations/outbox", headers=admin).json()
    assert queue["total"] == 3
    assert queue["items"][0]["system"] == "old"  # newest first
    pending = client.get(
        "/api/integrations/outbox", headers=admin, params={"status": "pending", "system": "fake"}
    ).json()
    assert [j["record_id"] for j in pending["items"]] == [second]
    by_record = client.get(
        "/api/integrations/outbox", headers=admin, params={"record_id": first}
    ).json()
    assert [(j["action"], j["status"], j["attempts"]) for j in by_record["items"]] == [
        ("create", "done", 1)
    ]


def test_integrations_api_is_admin_only(client, make_user):
    urls = [
        "/api/integrations/status",
        "/api/integrations/outbox",
        f"/api/integrations/refs/contact/{uuid.uuid4()}",
    ]
    for url in urls:
        assert client.get(url, headers=auth(make_user("agent"))).status_code == 403
        assert client.get(url, headers=auth(make_user("manager"))).status_code == 403
        assert client.get(url, headers=auth(make_user("admin"))).status_code == 200
    assert (
        client.post("/api/integrations/outbox", headers=auth(make_user("admin"))).status_code == 405
    )
