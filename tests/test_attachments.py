import hashlib
import logging
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from crm_core.attachments.storage import LocalFileStorage, get_storage
from crm_core.audit.models import AuditLog
from crm_core.config import app_settings
from crm_core.events import bus
from tests.conftest import auth

PDF = b"%PDF-1.7 fake offer"


@pytest.fixture
def storage(app, client, tmp_path) -> LocalFileStorage:
    """Files go to a temporary folder (client clears the overrides afterwards)."""
    store = LocalFileStorage(tmp_path / "attachments")
    app.dependency_overrides[get_storage] = lambda: store
    return store


@pytest.fixture
def limits(app, settings):
    def _set(**changes) -> None:
        changed = settings.model_copy(update=changes)
        app.dependency_overrides[app_settings] = lambda: changed

    return _set


@pytest.fixture
def agent(make_user) -> dict[str, str]:
    return auth(make_user("agent"))


@pytest.fixture
def manager(make_user) -> dict[str, str]:
    return auth(make_user("manager"))


def stored_files(store: LocalFileStorage) -> list[Path]:
    return [p for p in store.root.rglob("*") if p.is_file()] if store.root.exists() else []


def new_contact(client, headers, name="Sami") -> str:
    res = client.post("/api/contacts", headers=headers, json={"name": name})
    assert res.status_code == 201, res.text
    return res.json()["id"]


def upload(
    client,
    headers,
    record_id,
    filename="offer.pdf",
    data=PDF,
    record_type="contact",
    content_type="application/octet-stream",
):
    return client.post(
        f"/api/attachments/records/{record_type}/{record_id}",
        headers=headers,
        files={"file": (filename, data, content_type)},
    )


def test_upload_and_download(client, db, storage, agent, monkeypatch):
    events: list = []
    monkeypatch.setattr(bus, "_subscriptions", list(bus._subscriptions))
    bus.subscribe("attachment.*", events.append)
    contact = new_contact(client, agent)

    # The browser's content type is ignored: the extension decides.
    res = upload(client, agent, contact, filename="Offre été.pdf", content_type="text/html")
    assert res.status_code == 201, res.text
    file = res.json()
    assert (file["filename"], file["content_type"], file["size_bytes"]) == (
        "Offre été.pdf",
        "application/pdf",
        len(PDF),
    )
    assert file["sha256"] == hashlib.sha256(PDF).hexdigest()
    assert len(stored_files(storage)) == 1

    listed = client.get(f"/api/attachments/records/contact/{contact}", headers=agent).json()
    assert [f["id"] for f in listed] == [file["id"]]

    res = client.get(f"/api/attachments/{file['id']}/download", headers=agent)
    assert res.status_code == 200 and res.content == PDF
    assert res.headers["content-type"] == "application/pdf"
    assert res.headers["content-disposition"] == (
        "attachment; filename=\"Offre t.pdf\"; filename*=UTF-8''Offre%20%C3%A9t%C3%A9.pdf"
    )
    assert res.headers["x-content-type-options"] == "nosniff"
    assert res.headers["content-length"] == str(len(PDF))

    assert [e.name for e in events] == ["attachment.created"]
    entry = db.scalar(select(AuditLog).where(AuditLog.record_id == uuid.UUID(file["id"])))
    assert (entry.record_type, entry.action) == ("attachment", "create")


def test_iphone_photos_are_accepted(client, storage, agent, settings):
    assert {"heic", "heif"} <= set(settings.attachment_allowed_types_list)  # by default
    contact = new_contact(client, agent)
    heic = upload(
        client, agent, contact, filename="IMG_0001.HEIC", data=b"\x00\x00\x00\x18ftypheic"
    )
    heif = upload(
        client, agent, contact, filename="IMG_0002.heif", data=b"\x00\x00\x00\x18ftypmif1"
    )
    assert (heic.status_code, heic.json()["content_type"]) == (201, "image/heic")
    assert (heif.status_code, heif.json()["content_type"]) == (201, "image/heif")


def test_type_limits(client, storage, agent, limits):
    contact = new_contact(client, agent)
    for filename in ("page.html", "logo.svg", "setup.exe", "README", "archive.zip"):
        res = upload(client, agent, contact, filename=filename)
        assert res.status_code == 415, filename
        assert "not allowed" in res.json()["detail"]
    limits(attachment_allowed_types="pdf,html,svg")  # even if someone configures them
    assert upload(client, agent, contact, filename="page.html").status_code == 415
    assert upload(client, agent, contact, filename="logo.svg").status_code == 415
    assert upload(client, agent, contact, filename="ok.pdf").status_code == 201
    limits(attachment_allowed_types="png")
    assert upload(client, agent, contact, filename="offer.pdf").status_code == 415
    assert len(stored_files(storage)) == 1


def test_size_limit(client, storage, agent, limits):
    limits(attachment_max_bytes=10)
    contact = new_contact(client, agent)
    res = upload(client, agent, contact, data=b"x" * 11)
    assert res.status_code == 413 and "10 bytes" in res.json()["detail"]
    assert stored_files(storage) == []  # nothing half-written left behind
    assert upload(client, agent, contact, data=b"x" * 10).status_code == 201
    res = upload(client, agent, contact, data=b"")
    assert res.status_code == 422 and res.json()["detail"] == "The file is empty"
    assert len(stored_files(storage)) == 1


def test_filenames_never_carry_a_path(client, storage, agent):
    contact = new_contact(client, agent)
    for given, kept in (
        ("../../etc/passwd.txt", "passwd.txt"),
        ("C:\\Users\\me\\report.pdf", "report.pdf"),
        ("a|b<c>?*:.pdf", "abc.pdf"),  # reserved characters dropped
    ):
        assert upload(client, agent, contact, filename=given).json()["filename"] == kept
    assert all(storage.root in p.parents for p in stored_files(storage))


def test_files_follow_the_visibility_of_their_record(client, storage, make_user, manager):
    alice_user = make_user("agent")
    alice, bob = auth(alice_user), auth(make_user("agent"))
    alices_contact = new_contact(client, alice)
    file = upload(client, alice, alices_contact).json()

    assert upload(client, bob, alices_contact).status_code == 404
    assert (
        client.get(f"/api/attachments/records/contact/{alices_contact}", headers=bob).status_code
        == 404
    )
    res = client.get(f"/api/attachments/{file['id']}/download", headers=bob)
    assert res.status_code == 404 and res.json() == {"detail": "Attachment not found"}
    assert upload(client, alice, uuid.uuid4(), record_type="property").status_code == 404
    assert client.get(f"/api/attachments/{file['id']}/download", headers=manager).status_code == 200

    # On an activity: visible to whoever sees the activity (here, Bob is its assignee).
    task = client.post(
        "/api/activities",
        headers=manager,
        json={
            "type": "task",
            "subject": "Sign",
            "record_type": "contact",
            "record_id": alices_contact,
            "assignee_id": str(alice_user.id),
        },
    ).json()
    on_task = upload(client, alice, task["id"], record_type="activity", filename="signed.pdf")
    assert on_task.status_code == 201
    assert (
        client.get(f"/api/attachments/{on_task.json()['id']}/download", headers=alice).status_code
        == 200
    )
    assert (
        client.get(f"/api/attachments/{on_task.json()['id']}/download", headers=bob).status_code
        == 404
    )
    assert upload(client, bob, task["id"], record_type="activity").status_code == 404


def test_delete_keeps_the_file(client, storage, agent, manager):
    contact = new_contact(client, agent)
    file = upload(client, agent, contact).json()
    assert client.delete(f"/api/attachments/{file['id']}", headers=agent).status_code == 403
    assert client.delete(f"/api/attachments/{file['id']}", headers=manager).status_code == 204
    assert client.get(f"/api/attachments/{file['id']}/download", headers=manager).status_code == 404
    assert client.get(f"/api/attachments/records/contact/{contact}", headers=agent).json() == []
    assert len(stored_files(storage)) == 1  # soft delete


def test_missing_file_is_reported(client, storage, agent, caplog):
    contact = new_contact(client, agent)
    file = upload(client, agent, contact).json()
    for path in stored_files(storage):
        path.unlink()  # e.g. the database restored without its attachments volume
    with caplog.at_level(logging.ERROR, logger="crm_core.attachments.service"):
        res = client.get(f"/api/attachments/{file['id']}/download", headers=agent)
    assert res.status_code == 404 and res.json() == {"detail": "The file is missing from storage"}
    assert "missing" in caplog.text


def test_failed_save_leaves_no_file(client, db, storage, agent, monkeypatch):
    contact = new_contact(client, agent)

    def broken_commit():
        raise RuntimeError("database down")

    monkeypatch.setattr(db, "commit", broken_commit)
    with pytest.raises(RuntimeError, match="database down"):
        upload(client, agent, contact)
    monkeypatch.undo()
    assert stored_files(storage) == []


def test_local_storage_stays_in_its_folder(tmp_path):
    store = LocalFileStorage(tmp_path / "root")
    for key in ("../outside", "2026/12/../../../etc", "/etc/passwd", "2026/12/NOTHEX"):
        with pytest.raises(ValueError):
            store.save(key, [b"x"])

    def failing():
        yield b"part"
        raise OSError("disk full")

    key = f"2026/12/{uuid.uuid4().hex}"
    with pytest.raises(OSError):
        store.save(key, failing())
    assert [p for p in store.root.rglob("*") if p.is_file()] == []
    store.save(key, [b"ab", b"cd"])
    assert b"".join(store.open(key)) == b"abcd"
    store.delete(key)
    store.delete(key)  # already gone: fine


def test_permissions(client, storage, make_user):
    nobody = auth(make_user())
    contact_id = uuid.uuid4()
    assert upload(client, nobody, contact_id).status_code == 403
    assert (
        client.get(f"/api/attachments/records/contact/{contact_id}", headers=nobody).status_code
        == 403
    )
    assert (
        client.get(f"/api/attachments/{uuid.uuid4()}/download", headers=nobody).status_code == 403
    )
