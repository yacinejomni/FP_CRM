import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends
from sqlalchemy import MetaData, create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from crm_core.config import get_settings

# Predictable constraint names make Alembic migrations stable and readable.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    """Created lazily so importing the app never opens a DB connection."""
    global _engine
    if _engine is None:
        _engine = create_engine(get_settings().database_url, pool_pre_ping=True)
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False)
    return _session_factory


def get_db() -> Iterator[Session]:
    with get_session_factory()() as session:
        yield session


DbSession = Annotated[Session, Depends(get_db)]


# --- who is changing data through this session (read by the audit log) -------------------


@dataclass(frozen=True)
class Actor:
    user_id: uuid.UUID | None
    source: str  # "api", "cli:seed", "cli:demo", "system", ...


SYSTEM_ACTOR = Actor(user_id=None, source="system")
_ACTOR_KEY = "crm_actor"


def set_actor(session: Session, user_id: uuid.UUID | None, source: str) -> None:
    """Record who acts through this session. Stored on the session, not in a ContextVar:
    FastAPI runs sync dependencies and endpoints in separate threadpool calls with copied
    contexts, but both receive the same request session."""
    session.info[_ACTOR_KEY] = Actor(user_id=user_id, source=source)


def get_actor(session: Session) -> Actor:
    return session.info.get(_ACTOR_KEY, SYSTEM_ACTOR)
