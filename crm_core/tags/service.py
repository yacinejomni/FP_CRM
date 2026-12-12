"""Tags and taggings. Features owning taggable records call `filter_by_tags()` and declare
`tags = tagged_relationship(...)` on their model; this package never imports them (it only
knows record types, through crm_core.records)."""

import uuid
from collections.abc import Sequence

from sqlalchemy import Select, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from crm_core.events import bus
from crm_core.iam.deps import Principal
from crm_core.records import ensure_visible
from crm_core.tags.models import Tag, Tagging
from crm_core.tags.schemas import TagCreate, TagUpdate


class TagNotFound(LookupError):
    pass


class TagNameTaken(ValueError):
    pass


# --- tags --------------------------------------------------------------------------------


def list_tags(db: Session, q: str | None = None) -> list[Tag]:
    stmt = select(Tag).order_by(func.lower(Tag.name))
    if q:
        stmt = stmt.where(Tag.name.ilike(f"%{q.strip()}%"))
    return list(db.scalars(stmt))


def get_tag(db: Session, tag_id: uuid.UUID) -> Tag:
    tag = db.get(Tag, tag_id)
    if tag is None:
        raise TagNotFound(tag_id)
    return tag


def _check_name_free(db: Session, name: str, tag_id: uuid.UUID | None = None) -> None:
    stmt = select(Tag.id).where(func.lower(Tag.name) == name.lower())
    if tag_id is not None:
        stmt = stmt.where(Tag.id != tag_id)
    if db.scalar(stmt) is not None:
        raise TagNameTaken(f"A tag named '{name}' already exists")


def create_tag(db: Session, principal: Principal, data: TagCreate) -> Tag:
    _check_name_free(db, data.name)
    tag = Tag(name=data.name, color=data.color)
    db.add(tag)
    db.commit()
    bus.emit("tag.created", id=tag.id, by=principal.id)
    return tag


def update_tag(db: Session, principal: Principal, tag_id: uuid.UUID, data: TagUpdate) -> Tag:
    tag = get_tag(db, tag_id)
    changes = data.model_dump(exclude_unset=True, exclude_none=True)
    if "name" in changes:
        _check_name_free(db, changes["name"], tag.id)
    for field, value in changes.items():
        setattr(tag, field, value)
    db.commit()
    _expire_tag_collections(db)
    bus.emit("tag.updated", id=tag.id, by=principal.id)
    return tag


def delete_tag(db: Session, principal: Principal, tag_id: uuid.UUID) -> None:
    """Removes the tag from every record too (ON DELETE CASCADE on taggings)."""
    tag = get_tag(db, tag_id)
    untagged = db.scalar(select(func.count()).where(Tagging.tag_id == tag.id)) or 0
    db.delete(tag)
    db.commit()
    _expire_tag_collections(db)
    bus.emit("tag.deleted", id=tag_id, by=principal.id, untagged=untagged)


# --- taggings ----------------------------------------------------------------------------


def _expire_tag_collections(db: Session) -> None:
    """`tags` collections already loaded in this session are now stale."""
    for obj in list(db.identity_map.values()):
        if "tags" in type(obj).__mapper__.relationships:
            db.expire(obj, ["tags"])


def _taggings(record_type: str, record_id: uuid.UUID):
    return (Tagging.record_type == record_type, Tagging.record_id == record_id)


def record_tags(
    db: Session, principal: Principal, record_type: str, record_id: uuid.UUID
) -> list[Tag]:
    ensure_visible(db, principal, record_type, record_id)
    stmt = (
        select(Tag)
        .join(Tagging, Tagging.tag_id == Tag.id)
        .where(*_taggings(record_type, record_id))
        .order_by(func.lower(Tag.name))
    )
    return list(db.scalars(stmt))


def _existing_tags(db: Session, tag_ids: Sequence[uuid.UUID]) -> list[Tag]:
    tags = list(db.scalars(select(Tag).where(Tag.id.in_(tag_ids))))
    missing = set(tag_ids) - {t.id for t in tags}
    if missing:
        raise TagNotFound(sorted(missing)[0])
    return tags


def _add(db: Session, principal: Principal, record_type: str, record_id: uuid.UUID, tag_id):
    # ON CONFLICT: adding a tag twice (or concurrently) is harmless.
    db.execute(
        insert(Tagging)
        .values(
            id=uuid.uuid4(),
            tag_id=tag_id,
            record_type=record_type,
            record_id=record_id,
            created_by_id=principal.id,
        )
        .on_conflict_do_nothing(constraint="uq_taggings_tag_record")
    )


def _emit(name: str, principal: Principal, record_type: str, record_id, tag_ids) -> None:
    for tag_id in tag_ids:
        bus.emit(name, record_type=record_type, record_id=record_id, tag_id=tag_id, by=principal.id)


def _current_tag_ids(db: Session, record_type: str, record_id: uuid.UUID) -> set[uuid.UUID]:
    return set(db.scalars(select(Tagging.tag_id).where(*_taggings(record_type, record_id))))


def add_tag(
    db: Session, principal: Principal, record_type: str, record_id: uuid.UUID, tag_id: uuid.UUID
) -> list[Tag]:
    ensure_visible(db, principal, record_type, record_id)
    get_tag(db, tag_id)
    added = tag_id not in _current_tag_ids(db, record_type, record_id)
    _add(db, principal, record_type, record_id, tag_id)
    db.commit()
    _expire_tag_collections(db)
    if added:
        _emit("record.tagged", principal, record_type, record_id, [tag_id])
    return record_tags(db, principal, record_type, record_id)


def remove_tag(
    db: Session, principal: Principal, record_type: str, record_id: uuid.UUID, tag_id: uuid.UUID
) -> None:
    ensure_visible(db, principal, record_type, record_id)
    removed = db.execute(
        delete(Tagging).where(*_taggings(record_type, record_id), Tagging.tag_id == tag_id)
    ).rowcount
    db.commit()
    _expire_tag_collections(db)
    if removed:
        _emit("record.untagged", principal, record_type, record_id, [tag_id])


def set_tags(
    db: Session,
    principal: Principal,
    record_type: str,
    record_id: uuid.UUID,
    tag_ids: Sequence[uuid.UUID],
) -> list[Tag]:
    """Replace the record's tags with exactly these."""
    ensure_visible(db, principal, record_type, record_id)
    wanted = {t.id for t in _existing_tags(db, list(set(tag_ids)))}
    current = _current_tag_ids(db, record_type, record_id)
    for tag_id in wanted - current:
        _add(db, principal, record_type, record_id, tag_id)
    removed = current - wanted
    if removed:
        db.execute(
            delete(Tagging).where(*_taggings(record_type, record_id), Tagging.tag_id.in_(removed))
        )
    db.commit()
    _expire_tag_collections(db)
    _emit("record.tagged", principal, record_type, record_id, sorted(wanted - current))
    _emit("record.untagged", principal, record_type, record_id, sorted(removed))
    return record_tags(db, principal, record_type, record_id)


# --- for features owning taggable records ------------------------------------------------


def filter_by_tags(
    stmt: Select, record_type: str, id_column, tag_ids: Sequence[uuid.UUID]
) -> Select:
    """Keep records having ALL the given tags (no tags given: unchanged)."""
    wanted = set(tag_ids)
    if not wanted:
        return stmt
    tagged = (
        select(Tagging.record_id)
        .where(Tagging.record_type == record_type, Tagging.tag_id.in_(wanted))
        .group_by(Tagging.record_id)
        .having(func.count(func.distinct(Tagging.tag_id)) == len(wanted))
    )
    return stmt.where(id_column.in_(tagged))
