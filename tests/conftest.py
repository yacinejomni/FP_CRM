"""Tests run against a real PostgreSQL database (TEST_DATABASE_URL), never SQLite:
we use Postgres features (JSONB, UUID) and want tests to catch real behaviour.

Each test runs inside a transaction that is rolled back, so tests are isolated and fast.
"""

import os
from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from crm_core.config import Settings
from crm_core.db import Base, get_db
from crm_core.iam import service as iam_service
from crm_core.iam.models import Role, User
from crm_core.iam.security import create_access_token
from crm_core.main import create_app

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://crm:crm@localhost:5432/crm_test"
)


@pytest.fixture(scope="session")
def settings() -> Settings:
    return Settings(
        environment="test",
        database_url=TEST_DATABASE_URL,
        enabled_modules="real_estate",
    )


@pytest.fixture(scope="session")
def app(settings):
    return create_app(settings)  # also imports every model


@pytest.fixture(scope="session")
def engine(app):
    eng = create_engine(TEST_DATABASE_URL)
    Base.metadata.drop_all(eng)
    Base.metadata.create_all(eng)
    yield eng
    Base.metadata.drop_all(eng)
    eng.dispose()


@pytest.fixture
def db(engine, app) -> Iterator[Session]:
    connection = engine.connect()
    transaction = connection.begin()
    # Service code calls commit(): with savepoints, that never commits the outer transaction.
    session = Session(
        bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
    )
    iam_service.seed(session, app.state.modules)
    yield session
    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture
def client(app, db) -> Iterator[TestClient]:
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def make_user(db) -> Callable[..., User]:
    counter = iter(range(1, 10_000))

    def _make(*role_names: str, superuser: bool = False, password: str = "password123") -> User:
        roles = list(db.scalars(select(Role).where(Role.name.in_(role_names))))
        n = next(counter)
        return iam_service.create_user(
            db,
            email=f"user{n}@example.com",
            full_name=f"User {n}",
            password=password,
            roles=roles,
            is_superuser=superuser,
        )

    return _make


def auth(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(str(user.id))}"}
