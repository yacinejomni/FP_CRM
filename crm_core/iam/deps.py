"""Auth & permission dependencies used by every router (core and modules).

@router.get("/properties")
def list_properties(principal: Annotated[Principal, Depends(require("properties.read"))]):
    ...
"""

import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import Select

from crm_core.db import DbSession, set_actor
from crm_core.iam.models import User
from crm_core.iam.security import decode_access_token

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")

# Every permission passed to require() is recorded here, so a test can check that
# routers never use a permission code that no module declares (typos!).
REQUIRED_PERMISSIONS: set[str] = set()


def get_current_user(db: DbSession, token: Annotated[str, Depends(oauth2_scheme)]) -> User:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    subject = decode_access_token(token)
    if subject is None:
        raise unauthorized
    try:
        user_id = uuid.UUID(subject)
    except ValueError:
        raise unauthorized from None
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise unauthorized
    set_actor(db, user.id, "api")  # the audit log records this user for the request's changes
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


@dataclass(frozen=True)
class Principal:
    """The authenticated user + their effective permissions for this request."""

    user: User
    permissions: frozenset[str]

    @property
    def id(self) -> uuid.UUID:
        return self.user.id

    def has(self, permission: str) -> bool:
        return self.user.is_superuser or permission in self.permissions


def get_principal(user: CurrentUser) -> Principal:
    codes = {perm.code for role in user.roles for perm in role.permissions}
    return Principal(user=user, permissions=frozenset(codes))


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


def require(*permissions: str):
    """Dependency factory: 403 unless the user has *all* the given permissions."""
    REQUIRED_PERMISSIONS.update(permissions)

    def dependency(principal: CurrentPrincipal) -> Principal:
        missing = [p for p in permissions if not principal.has(p)]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing permission: {', '.join(missing)}",
            )
        return principal

    return dependency


def scope_to_owner(stmt: Select, model, principal: Principal, view_all_permission: str) -> Select:
    """Record rule: users without `<resource>.view_all` only see records they own."""
    if principal.has(view_all_permission):
        return stmt
    return stmt.where(model.owner_id == principal.id)
