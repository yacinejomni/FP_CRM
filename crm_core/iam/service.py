import fnmatch
import logging
import uuid
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from crm_core.iam.models import Permission, Role, User
from crm_core.iam.security import hash_password, verify_password
from crm_core.modules import CRMModule, all_permissions, sort_by_dependencies

logger = logging.getLogger(__name__)

ADMIN_ROLE = "admin"


class IamError(ValueError):
    pass


# --- users ---------------------------------------------------------------------------


def normalize_email(email: str) -> str:
    return email.strip().lower()


def get_user_by_email(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(User.email == normalize_email(email)))


def authenticate(db: Session, email: str, password: str) -> User | None:
    user = get_user_by_email(db, email)
    ok = verify_password(password, user.hashed_password if user else None)
    if not ok or user is None or not user.is_active:
        return None
    return user


def _roles_by_ids(db: Session, role_ids: Iterable[uuid.UUID]) -> list[Role]:
    ids = set(role_ids)
    roles = list(db.scalars(select(Role).where(Role.id.in_(ids)))) if ids else []
    if len(roles) != len(ids):
        raise IamError("Unknown role id")
    return roles


def create_user(
    db: Session,
    *,
    email: str,
    full_name: str,
    password: str,
    role_ids: Iterable[uuid.UUID] = (),
    roles: Iterable[Role] = (),
    is_superuser: bool = False,
) -> User:
    if get_user_by_email(db, email):
        raise IamError("A user with this email already exists")
    user = User(
        email=normalize_email(email),
        full_name=full_name,
        hashed_password=hash_password(password),
        is_superuser=is_superuser,
        roles=[*_roles_by_ids(db, role_ids), *roles],
    )
    db.add(user)
    db.commit()
    return user


def update_user(
    db: Session,
    user: User,
    *,
    full_name: str | None = None,
    password: str | None = None,
    is_active: bool | None = None,
    role_ids: list[uuid.UUID] | None = None,
) -> User:
    if full_name is not None:
        user.full_name = full_name
    if password is not None:
        user.hashed_password = hash_password(password)
    if is_active is not None:
        user.is_active = is_active
    if role_ids is not None:
        user.roles = _roles_by_ids(db, role_ids)
    db.commit()
    return user


# --- roles & permissions ---------------------------------------------------------------


def _permissions_by_codes(db: Session, codes: Iterable[str]) -> list[Permission]:
    wanted = set(codes)
    found = list(db.scalars(select(Permission).where(Permission.code.in_(wanted))))
    unknown = wanted - {p.code for p in found}
    if unknown:
        raise IamError(f"Unknown permission(s): {', '.join(sorted(unknown))}")
    return found


def create_role(db: Session, *, name: str, description: str, permissions: list[str]) -> Role:
    if db.scalar(select(Role).where(Role.name == name)):
        raise IamError("A role with this name already exists")
    role = Role(
        name=name, description=description, permissions=_permissions_by_codes(db, permissions)
    )
    db.add(role)
    db.commit()
    return role


def set_role_permissions(db: Session, role: Role, codes: list[str]) -> Role:
    if role.name == ADMIN_ROLE:
        raise IamError("The admin role always has every permission")
    role.permissions = _permissions_by_codes(db, codes)
    db.commit()
    return role


def sync_permissions(db: Session, modules: Iterable[CRMModule]) -> None:
    """Insert/update permission rows from what the loaded modules declare.
    Stale permissions (module removed) are kept and only logged: delete them on purpose."""
    declared = all_permissions(modules)
    existing = {p.code: p for p in db.scalars(select(Permission))}
    for code, (description, module_name) in declared.items():
        if code in existing:
            existing[code].description = description
            existing[code].module = module_name
        else:
            db.add(Permission(code=code, description=description, module=module_name))
    stale = set(existing) - set(declared)
    if stale:
        logger.warning("Permissions no longer declared by any module: %s", sorted(stale))
    db.commit()


def ensure_default_roles(db: Session, modules: Iterable[CRMModule]) -> None:
    """Create system roles and *add* the default grants declared by modules.
    Never removes a permission an admin granted by hand."""
    modules = list(modules)
    all_codes = list(db.scalars(select(Permission.code)))

    grants: dict[str, set[str]] = {ADMIN_ROLE: set(all_codes)}
    for module in modules:
        for role_name, patterns in module.default_roles.items():
            matched = {c for c in all_codes for p in patterns if fnmatch.fnmatchcase(c, p)}
            grants.setdefault(role_name, set()).update(matched)

    for role_name, codes in grants.items():
        role = db.scalar(select(Role).where(Role.name == role_name))
        if role is None:
            role = Role(name=role_name, description=f"Default {role_name} role", is_system=True)
            db.add(role)
        current = {p.code for p in role.permissions}
        missing = codes - current
        if missing:
            role.permissions = [*role.permissions, *_permissions_by_codes(db, missing)]
    db.commit()


def seed(db: Session, modules: Iterable[CRMModule]) -> None:
    modules = list(modules)
    sync_permissions(db, modules)
    ensure_default_roles(db, modules)
    for module in sort_by_dependencies(modules):
        if module.on_seed:
            module.on_seed(db)
