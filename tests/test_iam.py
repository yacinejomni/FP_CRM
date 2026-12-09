from crm_core.iam.deps import REQUIRED_PERMISSIONS
from crm_core.modules import all_permissions
from tests.conftest import auth


def test_health(client):
    assert client.get("/api/health").json() == {"status": "ok"}


def test_login_and_me(client, make_user):
    user = make_user("agent")
    res = client.post(
        "/api/auth/login", data={"username": user.email.upper(), "password": "password123"}
    )
    assert res.status_code == 200
    token = res.json()["access_token"]

    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me["email"] == user.email
    assert "contacts.read" in me["permissions"]
    assert "contacts.delete" not in me["permissions"]


def test_login_wrong_password(client, make_user):
    user = make_user("agent")
    res = client.post("/api/auth/login", data={"username": user.email, "password": "nope-nope"})
    assert res.status_code == 401


def test_inactive_user_is_rejected(client, db, make_user):
    user = make_user("agent")
    user.is_active = False
    db.commit()
    assert client.get("/api/auth/me", headers=auth(user)).status_code == 401


def test_requires_token(client):
    assert client.get("/api/contacts").status_code == 401
    assert (
        client.get("/api/auth/me", headers={"Authorization": "Bearer garbage"}).status_code == 401
    )


def test_manager_can_list_users_but_not_create(client, make_user):
    manager = make_user("manager")
    assert client.get("/api/users", headers=auth(manager)).status_code == 200
    res = client.post(
        "/api/users",
        headers=auth(manager),
        json={"email": "x@example.com", "full_name": "X", "password": "password123"},
    )
    assert res.status_code == 403


def test_admin_creates_user_with_role_and_custom_role(client, make_user):
    admin = make_user("admin")
    roles = {r["name"]: r for r in client.get("/api/roles", headers=auth(admin)).json()}
    assert {"admin", "manager", "agent"} <= set(roles)

    res = client.post(
        "/api/roles",
        headers=auth(admin),
        json={"name": "assistant", "permissions": ["contacts.read"]},
    )
    assert res.status_code == 201
    assistant_id = res.json()["id"]

    res = client.post(
        "/api/users",
        headers=auth(admin),
        json={
            "email": "new@example.com",
            "full_name": "New",
            "password": "password123",
            "role_ids": [assistant_id],
        },
    )
    assert res.status_code == 201
    assert [r["name"] for r in res.json()["roles"]] == ["assistant"]

    # duplicate email (case-insensitive)
    res = client.post(
        "/api/users",
        headers=auth(admin),
        json={"email": "NEW@example.com", "full_name": "Dup", "password": "password123"},
    )
    assert res.status_code == 400


def test_unknown_permission_is_rejected(client, make_user):
    admin = make_user("admin")
    res = client.post(
        "/api/roles", headers=auth(admin), json={"name": "bad", "permissions": ["contacts.fly"]}
    )
    assert res.status_code == 400


def test_every_required_permission_is_declared(app):
    """Catches typos like require("contact.read") in any router."""
    declared = set(all_permissions(app.state.modules))
    assert REQUIRED_PERMISSIONS - declared == set()
